"""Connector telemetry -> risk factors (grc/modules/risk_posture/telemetry.py).

Covers: matching a record to an asset, each factor's points, weights and on/off, freshness / stale,
"no telemetry = score unchanged", tenant isolation, config validation, and the "why this score" rows."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, IntegrationConnection, ITAsset, SyncHistory, Tenant
from grc.modules.connectors.base import ExploitConfirmation, PenTestAdapter, SecurityEvent, SiemAdapter
from grc.modules.risk_posture import telemetry as tel

NOW = datetime(2026, 11, 28, 12, 0, 0)
CAT = dict(tel.CATALOG)          # the static catalog: independent of which providers are registered
CFG = tel.default_config(CAT)


def _idx(by_asset=None, **kw):
    return {"now": NOW, "records": [], "by_asset": by_asset or {}, "connections": [], "cmdb_synced_at": None, "cmdb_providers": [], **kw}


def _rec(category, days_old=0, **kw):
    base = {"category": category, "provider": "p1", "connection_id": 1, "connection": "c1", "kind": "events", "id": "e",
            "title": "t", "severity": None, "host": "h", "ip": None, "agent_status": None, "isolated": None, "mfa": None,
            "privileged": None, "user": None, "observed_at": NOW - timedelta(days=days_old)}
    return {**base, **kw}


ASSET = SimpleNamespace(id=1, name="srv", host_name="srv", ip_address="10.0.0.5", primary_mac=None, serial_number=None, fqdn=None, platform_properties=None)


def _factor(t, key):
    return next(f for f in t["factors"] if f["key"] == key)


# ── records: the adapters' own run_sync payload is what gets normalised ──────────────

class _Siem(SiemAdapter):
    provider = "mock"

    def test_connection(self):
        raise NotImplementedError

    def fetch_events(self, *, since=None, limit=500):
        return [SecurityEvent(source_event_id="E1", timestamp=NOW, severity="high", rule_name="Ransomware behaviour", affected_host="SRV01")]


class _Pentest(PenTestAdapter):
    provider = "mock"

    def test_connection(self):
        raise NotImplementedError

    def fetch_exploits(self, *, since=None, limit=500):
        return [ExploitConfirmation(source_id="X1", timestamp=NOW, cve_ids=["CVE-2024-1"], target_host="10.0.0.5", exploit_name="ms17_010")]


def test_normalises_the_stored_siem_and_pentest_payloads():
    ev = tel.normalise_records("siem", "mock", 7, "Mock SIEM", _Siem(console_url="", credentials={}).run_sync().details, NOW)
    assert [(r["id"], r["severity"], r["host"], r["title"], r["observed_at"]) for r in ev] == [("E1", "high", "SRV01", "Ransomware behaviour", NOW)]
    ex = tel.normalise_records("pentest", "mock", 8, "Mock PT", _Pentest(console_url="", credentials={}).run_sync().details, NOW)
    assert (ex[0]["kind"], ex[0]["host"], ex[0]["title"], ex[0]["cves"]) == ("exploits", "10.0.0.5", "ms17_010", ["CVE-2024-1"])


def test_record_timestamp_wins_over_the_sync_time():
    r = tel.normalise_records("edr", "p", 1, "c", {"devices": [{"hostname": "h", "agent_status": "Offline", "last_seen": "2026-11-01T00:00:00Z"}]}, NOW)[0]
    assert r["observed_at"] == datetime(2026, 11, 1) and r["agent_status"] == "offline"


# ── each factor's points ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sevs,score", [(["critical"], 0.5), (["high", "medium", "low"], 0.4), (["critical"] * 3, 1.0), (["info"], 0.0)])
def test_severity_factor_points(sevs, score):
    t = tel.asset_telemetry(ASSET, _idx({1: [_rec("siem", id=str(i), severity=s) for i, s in enumerate(sevs)]}), CFG, cat=CAT)
    f = _factor(t, "siem.alerts")
    assert (f["state"], f["score"], f["count"]) == ("measured", score, len(sevs))


def test_edr_agent_isolation_identity_and_pentest_factors():
    recs = [
        _rec("edr", id="d", kind="devices", agent_status="offline", isolated=True),
        _rec("identity", id="s1", mfa=False, privileged=True, user="adm"),
        _rec("identity", id="s2", mfa=True, privileged=False, user="bob"),
        _rec("pentest", id="x", kind="exploits"),
    ]
    t = tel.asset_telemetry(ASSET, _idx({1: recs}), CFG, cat=CAT)
    assert _factor(t, "edr.agent_health")["score"] == 1.0
    assert _factor(t, "edr.isolation")["score"] == 1.0
    assert (_factor(t, "edr.detections")["state"], _factor(t, "edr.detections")["score"]) == ("measured", 0.0)   # covered host, no detections
    assert (_factor(t, "identity.mfa_gap")["score"], _factor(t, "identity.mfa_gap")["value"]) == (1.0, "1 of 2 sign-ins without MFA")
    assert _factor(t, "identity.privileged_logons")["score"] == 0.5
    assert _factor(t, "identity.risky_signins")["state"] == "not_measured"   # no severity on those sign-ins
    assert _factor(t, "pentest.confirmed_exploits")["score"] == 1.0


def test_cmdb_unregistered_needs_a_synced_cmdb_and_a_hardware_identity():
    assert _factor(tel.asset_telemetry(ASSET, _idx(), CFG, cat=CAT), "cmdb.unregistered")["state"] == "not_measured"
    idx = _idx(cmdb_synced_at=NOW, cmdb_providers=["broadcom_cmdb"])
    assert _factor(tel.asset_telemetry(ASSET, idx, CFG, cat=CAT), "cmdb.unregistered")["score"] == 1.0
    reg = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"cmdb": {"broadcom_cmdb": {"ci_id": "CI-9", "status": "Retired"}}}})
    t = tel.asset_telemetry(reg, idx, CFG, cat=CAT)
    assert _factor(t, "cmdb.unregistered")["score"] == 0.0 and _factor(t, "cmdb.lifecycle")["score"] == 1.0
    assert _factor(tel.asset_telemetry(ASSET, idx, CFG, is_external=True, cat=CAT), "cmdb.unregistered")["state"] == "not_measured"


# ── missing = not measured, old = stale, off = off ───────────────────────────────────

def test_no_telemetry_is_not_measured_not_safe():
    t = tel.asset_telemetry(ASSET, _idx(), CFG, cat=CAT)
    assert (t["known"], t["state"], t["score"]) == (False, "not_measured", 0.0)
    assert {f["state"] for f in t["factors"]} == {"not_measured"} and all(f["score"] is None for f in t["factors"])


def test_old_telemetry_is_stale_shown_and_not_counted():
    t = tel.asset_telemetry(ASSET, _idx({1: [_rec("siem", days_old=8, severity="critical")]}), CFG, cat=CAT)
    f = _factor(t, "siem.alerts")
    assert (f["state"], f["score"], f["value"], f["telemetry_points"]) == ("stale", 0.5, "1 critical", 0.0)
    assert (t["known"], t["state"], t["by_category"]["siem"]) == (False, "stale", "stale")
    wider = tel.validate_config({"categories": {"siem": {"fresh_days": 30}}}, CAT)
    assert _factor(tel.asset_telemetry(ASSET, _idx({1: [_rec("siem", days_old=8, severity="critical")]}), wider, cat=CAT), "siem.alerts")["state"] == "measured"


def test_weights_and_on_off():
    recs = [_rec("siem", id="a", severity="critical"), _rec("pentest", id="x", kind="exploits")]   # siem 0.5, pentest 1.0
    score = lambda cfg: tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=CAT)["score"]          # noqa: E731
    # independent strengths: 1 - (1 - siem 0.20 x 0.5) x (1 - pentest 0.25 x 1.0)
    assert score(CFG) == round(1 - (1 - 0.10) * (1 - 0.25), 4)
    assert score(tel.validate_config({"categories": {"siem": {"weight": 75}}}, CAT)) == round(1 - (1 - 0.375) * (1 - 0.25), 4)
    off = tel.validate_config({"categories": {"pentest": {"enabled": False}}}, CAT)
    assert score(off) == 0.1
    assert _factor(tel.asset_telemetry(ASSET, _idx({1: recs}), off, cat=CAT), "pentest.confirmed_exploits")["enabled"] is False
    assert score(tel.validate_config({"categories": {"siem": {"factors": {"alerts": {"enabled": False}}}}}, CAT)) == 0.25


def test_easm_is_off_by_default_so_the_outside_in_model_is_not_double_counted():
    ext = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"external_probe": {"probed_at": NOW.isoformat(), "tls_expired": True, "live": True}}})
    t = tel.asset_telemetry(ext, _idx(), CFG, is_external=True, cat=CAT)
    assert _factor(t, "easm_source.tls_expired")["score"] == 1.0 and t["known"] is False and t["score"] == 0.0
    assert (t["state"], t["by_category"]["easm_source"]) == ("not_measured", "not_measured")   # an off source is not coverage
    on = tel.validate_config({"categories": {"easm_source": {"enabled": True}}}, CAT)
    assert tel.asset_telemetry(ext, _idx(), on, is_external=True, cat=CAT)["score"] == round(0.10 * (1 - (1 - 0.6) * (1 - 0.4)), 4)


def test_a_null_field_is_not_measured_never_safe_or_bad():
    """A vendor that does not expose a field sends null: the factor stays not measured."""
    recs = tel.normalise_records("edr", "p", 1, "c", {"devices": [{"hostname": "srv", "agent_status": None, "isolated": None}],
                                                      "events": [{"id": "S", "host": "srv", "severity": None, "mfa": None, "privileged": None}]}, NOW)
    t = tel.asset_telemetry(ASSET, _idx({1: recs + [dict(r, category="identity") for r in recs]}), CFG, cat=CAT)
    assert {f["key"]: f["state"] for f in t["factors"] if f["category"] in ("edr", "identity")} == {
        "edr.detections": "not_measured", "edr.agent_health": "not_measured", "edr.isolation": "not_measured", "edr.no_edr": "not_measured",
        "identity.risky_signins": "not_measured", "identity.privileged_logons": "not_measured", "identity.mfa_gap": "not_measured"}
    assert (t["known"], t["score"]) == (False, 0.0)
    idx = _idx(cmdb_synced_at=NOW, cmdb_providers=["x"])
    null_ci = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"cmdb": {"x": {"ci_id": "CI-1", "status": None, "owner": None}}}})
    assert _factor(tel.asset_telemetry(null_ci, idx, CFG, cat=CAT), "cmdb.lifecycle")["state"] == "not_measured"


@pytest.mark.parametrize("bad", [
    {"nope": 1}, {"weight": 101}, {"weight": -1}, {"weight": "15"}, {"enabled": "yes"},
    {"categories": {"quantum": {}}}, {"categories": {"siem": {"weight": 500}}}, {"categories": {"siem": {"fresh_days": 0}}},
    {"categories": {"siem": {"fresh_days": 400}}}, {"categories": {"siem": {"colour": "red"}}},
    {"categories": {"siem": {"factors": {"ghost": {}}}}}, {"categories": {"siem": {"factors": {"alerts": {"weight": 101}}}}},
    {"categories": {"siem": {"factors": {"alerts": {"boost": 2}}}}}, [],
])
def test_config_rejects_unknown_keys_and_out_of_range(bad):
    with pytest.raises(ValueError):
        tel.validate_config(bad, CAT)


def test_config_merges_a_partial_over_the_defaults():
    cfg = tel.validate_config({"weight": 40, "categories": {"edr": {"factors": {"isolation": {"weight": 5}}}}}, CAT)
    assert cfg["weight"] == 40 and cfg["categories"]["edr"]["factors"]["isolation"] == {"enabled": True, "weight": 5.0}
    assert cfg["categories"]["siem"] == CFG["categories"]["siem"] and tel.validate_config(None, CAT) == CFG


def test_a_category_added_to_the_registry_later_is_picked_up(monkeypatch):
    from grc.modules.connectors import registry
    monkeypatch.setitem(registry.PROVIDER_REGISTRY, "newndr", registry.ProviderMeta(provider="newndr", label="New NDR", category="ndr", description="", auth_method="api_key"))
    cat = tel.catalog()
    assert "alerts" in cat["ndr"]["factors"] and "vuln_scanner" not in cat
    assert "alerts" not in cat["ticketing"]["factors"]   # ticketing scores only the fields it writes on the asset
    assert tel.validate_config({"categories": {"ndr": {"weight": 12}}}, cat)["categories"]["ndr"]["weight"] == 12


# ── database: matching, tenant isolation, the score hook, the tenant roll-up ─────────

@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[t.__table__ for t in (Tenant, ITAsset, AuditLog, IntegrationConnection, SyncHistory)])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add_all([Tenant(id=1, name="A", slug="a"), Tenant(id=2, name="B", slug="b")])
    s.add_all([
        ITAsset(id=1, tenant_id=1, name="SRV01", host_name="SRV01", ip_address="10.0.0.5", asset_type="server"),
        ITAsset(id=2, tenant_id=1, name="web", host_name="web", fqdn="web.bank.example", serial_number="SN-1", primary_mac="AA:BB:CC:00:11:22", asset_type="server"),
        ITAsset(id=3, tenant_id=1, name="quiet", host_name="quiet", ip_address="10.0.0.9", asset_type="server"),
        ITAsset(id=4, tenant_id=2, name="SRV01", host_name="SRV01", ip_address="10.0.0.5", asset_type="server"),
    ])
    s.commit()
    yield s
    s.close()


def _sync(db, tenant_id, category, provider, payload, days_old=0, status="success"):
    c = IntegrationConnection(tenant_id=tenant_id, integration_type=provider, category=category, connection_name=f"{provider}-{tenant_id}-{days_old}",
                              console_url="https://fixture.invalid", is_active=False, last_sync_at=NOW)
    db.add(c)
    db.flush()
    db.add(SyncHistory(tenant_id=tenant_id, connection_id=c.id, sync_type="manual", status=status,
                       completed_at=NOW - timedelta(days=days_old), sync_metadata=payload))
    db.commit()
    return c


@pytest.mark.parametrize("rec,asset_id", [
    ({"host": "srv01"}, 1), ({"host": "10.0.0.5"}, 1), ({"ip": "10.0.0.5"}, 1), ({"host": "web.bank.example"}, 2),
    ({"serial": "SN-1"}, 2), ({"mac": "aa:bb:cc:00:11:22"}, 2), ({"mac": "AABBCC001122"}, 2),
    ({"host": "srv01.corp.local"}, 1),      # EDRs report the full DNS name of a host stored by its short name
    ({"host": "web.corp.local"}, None),     # ...but never across domains: "web" is web.bank.example
    ({"host": "127.0.0.1"}, None), ({"host": "unknown-host"}, None), ({}, None),
])
def test_match_uses_the_connector_matcher_and_never_guesses(db, rec, asset_id):
    a = tel.match_asset(db, 1, rec)
    assert (a.id if a else None) == asset_id


def test_index_reads_runs_once_dedups_and_skips_failed(db):
    ev = {"events": [{"id": "E1", "severity": "high", "host": "SRV01", "rule": "r"}]}
    _sync(db, 1, "edr", "crowdstrike", ev)
    c = _sync(db, 1, "siem", "splunk", ev, days_old=2)
    db.add(SyncHistory(tenant_id=1, connection_id=c.id, sync_type="manual", status="success", completed_at=NOW, sync_metadata=ev))   # same event re-pulled
    _sync(db, 1, "siem", "qradar", ev, status="failed")
    _sync(db, 1, "ticketing", "servicenow", {"created": [{"external_id": "INC1", "host": "SRV01"}]})                               # not telemetry
    db.commit()
    idx = tel.load_index(db, 1, NOW)
    assert sorted((r["category"], r["provider"], r["observed_at"]) for r in idx["records"]) == [("edr", "crowdstrike", NOW), ("siem", "splunk", NOW)]
    assert set(idx["by_asset"]) == {1} and tel.load_index(db, 1) is idx


def test_tenant_isolation(db):
    _sync(db, 2, "siem", "splunk", {"events": [{"id": "E9", "severity": "critical", "host": "SRV01"}]})
    assert tel.load_index(db, 1, NOW)["records"] == []
    idx2 = tel.load_index(db, 2, NOW)
    assert set(idx2["by_asset"]) == {4}   # tenant 2's own SRV01, not tenant 1's


BASE = {
    "score": 50.0, "band": {"label": "elevated", "description": "Remediate soon"}, "data_quality": 75.0,
    "weights": {"cis": 0.25, "vuln": 0.30, "cia": 0.15, "ctrl": 0.15, "risk": 0.15},
    "known_dimensions": ["vuln", "cia", "ctrl", "risk"],
    "components": {"cis": {"score": 0.0, "known": False}, "vuln": {"score": 0.5, "known": True}, "cia": {"score": 0.5, "known": True},
                   "ctrl": {"score": 1.0, "known": True}, "risk": {"score": 0.0, "known": True}},
    "contributions": {"cis": 0.0, "vuln": 20.0, "cia": 10.0, "ctrl": 20.0, "risk": 0.0},
}


def test_defaults_leave_the_score_unchanged_without_telemetry(db):
    asset = db.get(ITAsset, 3)
    out = tel.with_telemetry(db, 1, asset, BASE)
    assert {k: out[k] for k in BASE} == BASE                                     # every existing field identical
    assert out["telemetry"]["counted"] is False and out["telemetry"]["state"] == "not_measured"
    assert "telemetry" not in out["components"] and "telemetry" not in out["weights"]


def test_stale_only_telemetry_also_leaves_the_score_unchanged(db):
    _sync(db, 1, "siem", "splunk", {"events": [{"id": "E1", "severity": "critical", "host": "quiet"}]}, days_old=30)
    tel.load_index(db, 1, NOW)
    out = tel.with_telemetry(db, 1, db.get(ITAsset, 3), BASE)
    assert {k: out[k] for k in BASE} == BASE and out["telemetry"]["state"] == "stale"


def test_telemetry_adds_an_uplift_and_explains_it(db):
    _sync(db, 1, "siem", "splunk", {"events": [{"id": "E1", "severity": "critical", "host": "SRV01", "rule": "Lateral movement"},
                                               {"id": "E2", "severity": "critical", "host": "SRV01", "rule": "C2 beacon"}]})
    tel.load_index(db, 1, NOW)
    asset = db.get(ITAsset, 1)
    out = tel.with_telemetry(db, 1, asset, BASE)
    # telemetry score 20 x 1.0 / 100 = 0.2; uplift = (100 - 50) x 0.2 x 0.30 = 3.0
    assert (out["score"], out["band"]["label"], out["telemetry"]["uplift"], out["telemetry"]["base_score"]) == (53.0, "elevated", 3.0, 50.0)
    assert out["contributions"] == {**BASE["contributions"], "telemetry": 3.0}
    assert abs(sum(out["contributions"].values()) - out["score"]) < 0.05                       # the rows add up to the total
    for k in ("components", "weights", "known_dimensions", "data_quality"):                     # the base model is untouched
        assert out[k] == BASE[k]
    f = _factor(out["telemetry"], "siem.alerts")
    assert (f["providers"], f["connections"], f["value"], f["count"], f["points"], f["weight"], f["last_seen"]) == \
        (["splunk"], ["splunk-1-0"], "2 critical", 2, 3.0, 20.0, NOW.isoformat())
    assert BASE["score"] == 50.0 and "telemetry" not in BASE["contributions"]                  # the base result is not mutated
    for cfg in (tel.validate_config({"weight": 0}), tel.validate_config({"enabled": False})):  # weight 0 / off: unchanged
        assert {k: v for k, v in tel.with_telemetry(db, 1, asset, BASE, cfg).items() if k != "telemetry"} == BASE
    assert tel.with_telemetry(db, 1, asset, BASE, tel.validate_config({"weight": 60}))["score"] == 56.0


def test_factor_points_sum_to_the_uplift(db):
    _sync(db, 1, "siem", "splunk", {"events": [{"id": "E1", "severity": "critical", "host": "SRV01"}]})          # 0.5
    _sync(db, 1, "pentest", "metasploit", {"exploits": [{"id": "X1", "host": "SRV01", "exploit": "x"}]})          # 1.0
    _sync(db, 1, "edr", "crowdstrike", {"events": [{"id": "D1", "severity": "medium", "host": "SRV01"}]})
    tel.load_index(db, 1, NOW)
    out = tel.with_telemetry(db, 1, db.get(ITAsset, 1), BASE)
    pts = {f["key"]: f["points"] for f in out["telemetry"]["factors"] if f["points"]}
    assert set(pts) == {"siem.alerts", "pentest.confirmed_exploits", "edr.detections"}
    assert round(sum(pts.values()), 1) == out["telemetry"]["uplift"] == out["contributions"]["telemetry"]
    assert round(out["score"] - BASE["score"], 1) == out["telemetry"]["uplift"]
    assert pts["pentest.confirmed_exploits"] > pts["siem.alerts"] > pts["edr.detections"]


def test_outside_in_result_gets_the_uplift_too(db):
    _sync(db, 1, "pentest", "metasploit", {"exploits": [{"id": "X1", "host": "web.bank.example", "exploit": "sqli"}]})
    tel.load_index(db, 1, NOW)
    easm = {"mode": "easm", "score": 20.0, "band": {"label": "contained"}, "data_quality": 100.0,
            "components": {"hygiene": {"score": 0.2, "weight": 1.0, "known": True, "weight_pct": 100}},
            "weights": {"hygiene": 1.0}, "known_dimensions": ["hygiene"], "contributions": {"hygiene": 20.0}}
    out = tel.with_telemetry(db, 1, db.get(ITAsset, 2), easm)
    assert out["score"] == 26.0 and out["band"]["label"] == "watch"            # 20 + 80 x 0.25 x 0.30
    assert out["components"] == easm["components"] and out["contributions"] == {"hygiene": 20.0, "telemetry": 6.0}


def _random_recs(rng, n):
    out = []
    for i in range(n):
        cat = rng.choice(["edr", "siem", "identity", "pentest"])
        out.append(_rec(cat, id=f"r{i}", days_old=rng.choice([0, 0, 0, 3, 10, 40, 120]), kind="exploits" if cat == "pentest" else "events",
                        severity=rng.choice([None, "info", "low", "medium", "high", "critical"]) if cat != "pentest" else None,
                        agent_status=rng.choice([None, None, "online", "offline"]) if cat == "edr" else None,
                        isolated=rng.choice([None, None, False, True]) if cat == "edr" else None,
                        mfa=rng.choice([None, True, False]) if cat == "identity" else None,
                        privileged=rng.choice([None, False, True]) if cat == "identity" else None, user=f"u{rng.randint(0, 3)}"))
    return out


def test_adverse_telemetry_never_lowers_the_score_and_never_passes_100():
    """Property, 400 random assets: the score with telemetry is never below the score without it and never
    above 100, and adding one more adverse record never lowers it."""
    import random
    rng = random.Random(20261129)
    adverse = [
        lambda: _rec("siem", severity=rng.choice(["low", "medium", "high", "critical"])),
        lambda: _rec("edr", severity=rng.choice(["low", "medium", "high", "critical"])),
        lambda: _rec("edr", kind="devices", agent_status="offline"),
        lambda: _rec("edr", kind="devices", isolated=True),
        lambda: _rec("identity", severity=rng.choice(["medium", "high"]), mfa=False, privileged=True, user="root"),
        lambda: _rec("pentest", kind="exploits"),
    ]
    raised = 0
    for case in range(400):
        base = {**BASE, "score": rng.choice([None, 0.0, 100.0, round(rng.uniform(0, 100), 1)])}
        cfg = tel.validate_config({"weight": rng.choice([1, 15, 30, 60, 100]),
                                   "categories": {c: {"weight": rng.randint(0, 100), "enabled": rng.random() > 0.15} for c in ("edr", "siem", "identity", "pentest")}}, CAT)
        recs = _random_recs(rng, rng.randint(0, 8))
        score = lambda rs: tel.apply_uplift(base, tel.asset_telemetry(ASSET, _idx({1: rs}), cfg, cat=CAT), cfg)["score"]  # noqa: E731
        before, after = score(recs), score(recs + [{**rng.choice(adverse)(), "id": "new"}])
        floor = base["score"]
        if before is None:                      # unscored and nothing adverse counted: stays unscored
            assert floor is None and (after is None or 0.0 <= after <= 100.0), case
            continue
        assert (floor or 0.0) <= before <= 100.0, (case, floor, before)
        assert after is not None and before <= after <= 100.0, (case, before, after)
        raised += after > before
    assert raised > 50                           # the property is not vacuous


def test_full_telemetry_at_full_weight_reaches_exactly_100():
    recs = [_rec("siem", id=str(i), severity="critical") for i in range(3)]
    cfg = tel.validate_config({"weight": 100, "categories": {"siem": {"weight": 100}}}, CAT)
    out = tel.apply_uplift(BASE, tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=CAT), cfg)
    assert (out["score"], out["band"]["label"], out["telemetry"]["uplift"]) == (100.0, "severe", 50.0)


def test_tenant_summary_numbers_equal_their_rows(db, monkeypatch):
    monkeypatch.setattr(tel, "inventory_assets", lambda d, t, owner_id=None: d.query(ITAsset).filter(ITAsset.tenant_id == t).all())
    _sync(db, 1, "edr", "crowdstrike", {"events": [{"id": "D1", "severity": "high", "host": "SRV01", "rule": "Mimikatz"}]})
    _sync(db, 1, "identity", "okta", {"events": [{"id": "S1", "severity": "medium", "host": "web.bank.example"}]}, days_old=40)
    _sync(db, 1, "siem", "splunk", {"events": [{"id": "E1", "severity": "low", "host": "ghost-host"}]})
    s = tel.tenant_summary(db, 1)
    rows = s["assets"]
    assert s["totals"] == {"assets": 3, "measured": 1, "stale": 1, "not_measured": 1}
    for c in s["categories"]:
        for state in ("measured", "stale", "not_measured"):
            assert c[state] == sum(1 for r in rows if r["by_category"][c["key"]] == state)
    edr = next(c for c in s["categories"] if c["key"] == "edr")
    assert (edr["measured"], edr["records"], edr["records_matched"], [x["provider"] for x in edr["connections"]]) == (1, 1, 1, ["crowdstrike"])
    assert next(c for c in s["categories"] if c["key"] == "siem")["records_matched"] == 0      # the unmatched record is reported, not hidden
    assert [(d["key"], d["assets"]) for d in s["drivers"]] == [("edr.detections", 1)]
    recs = {r["title"]: r for r in s["records"]}
    assert recs["Mimikatz"]["factors"] == ["edr.detections"] and recs["Mimikatz"]["fresh"] and recs["Mimikatz"]["asset_id"] == 1
    assert recs["Mimikatz"]["scored"] and edr["records_matched"] == sum(1 for r in s["records"] if r["category"] == "edr" and r["scored"])
    assert not next(r for r in s["records"] if r["category"] == "identity")["fresh"]
    # the factor's count on an asset row == the records its drill lists
    f = next(x for x in rows[0]["factors"] if x["key"] == "edr.detections") if rows[0]["id"] == 1 else None
    assert f and f["count"] == sum(1 for r in s["records"] if r["asset_id"] == 1 and "edr.detections" in r["factors"] and r["fresh"])


def test_raising_any_one_weight_never_lowers_any_score():
    """Property, 400 random assets: raise ONE weight (the uplift, a category or a factor) and no score falls."""
    import random
    rng = random.Random(77)
    keys = [("top", None, None)] + [("cat", c, None) for c in ("edr", "siem", "identity", "pentest")] + \
        [("fac", c, f) for c in ("edr", "siem", "identity", "pentest") for f in CAT[c]["factors"]]
    moved = 0
    for case in range(400):
        raw = {"weight": rng.randint(0, 100), "categories": {c: {"weight": rng.randint(0, 100), "factors": {f: {"weight": rng.randint(0, 100)} for f in CAT[c]["factors"]}}
                                                            for c in ("edr", "siem", "identity", "pentest")}}
        kind, c, f = rng.choice(keys)
        up = {"weight": raw["weight"], "categories": {k: {"weight": v["weight"], "factors": {x: dict(y) for x, y in v["factors"].items()}} for k, v in raw["categories"].items()}}
        tgt = up if kind == "top" else up["categories"][c] if kind == "cat" else up["categories"][c]["factors"][f]
        tgt["weight"] = rng.randint(tgt["weight"], 100)
        base = {**BASE, "score": round(rng.uniform(0, 100), 1)}
        recs = _random_recs(rng, rng.randint(0, 8))
        score = lambda r: (lambda cfg: tel.apply_uplift(base, tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=CAT), cfg)["score"])(tel.validate_config(r, CAT))  # noqa: E731
        before, after = score(raw), score(up)
        assert after >= before, (case, kind, c, f, before, after)
        moved += after > before
    assert moved > 30


def test_a_source_weight_only_moves_assets_that_source_measures():
    exploit_only = _idx({1: [_rec("pentest", id="x", kind="exploits")]})
    score = lambda raw: tel.asset_telemetry(ASSET, exploit_only, tel.validate_config(raw, CAT), cat=CAT)["score"]  # noqa: E731
    assert score(None) == 0.25
    for w in (0, 20, 80, 100):                                        # SIEM, EDR, identity weights: no SIEM / EDR / identity telemetry here
        assert score({"categories": {"siem": {"weight": w}, "edr": {"weight": w}, "identity": {"weight": w}}}) == 0.25
    assert score({"categories": {"siem": {"enabled": False}}}) == 0.25
    assert score({"categories": {"pentest": {"weight": 60}}}) == 0.6  # its own source does move it


# ── the save endpoint: Administrator only, validated, audited ────────────────────────

def test_put_config_is_admin_only_validated_and_audited():
    from fastapi import HTTPException
    from grc.models import GRCUser, Role, UserRole
    from grc.modules.risk_posture import telemetry_router as tr
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[t.__table__ for t in (Tenant, GRCUser, Role, UserRole, AuditLog)])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add(Tenant(id=1, name="A", slug="a"))
    s.add_all([GRCUser(id=1, username="admin", email="a@x.test", is_active=True), GRCUser(id=2, username="viewer", email="v@x.test", is_active=True)])
    s.add_all([Role(id=1, name="Administrator"), Role(id=2, name="Viewer"), UserRole(user_id=1, role_id=1, tenant_id=1), UserRole(user_id=2, role_id=2, tenant_id=1)])
    s.commit()
    req = SimpleNamespace(state=SimpleNamespace(), client=None)
    body = tr.ConfigBody(config={"categories": {"siem": {"weight": 80}}})
    with pytest.raises(HTTPException) as denied:
        tr.put_config(body, req, s, s.get(GRCUser, 2))
    assert denied.value.status_code == 403 and "risk_telemetry" not in (s.get(Tenant, 1).settings or {})
    with pytest.raises(HTTPException) as invalid:
        tr.put_config(tr.ConfigBody(config={"weight": 101}), req, s, s.get(GRCUser, 1))
    assert invalid.value.status_code == 422 and "risk_telemetry" not in (s.get(Tenant, 1).settings or {})
    out = tr.put_config(body, req, s, s.get(GRCUser, 1))
    assert out["config"]["categories"]["siem"]["weight"] == 80
    assert s.get(Tenant, 1).settings["risk_telemetry"]["categories"]["siem"]["weight"] == 80
    rows = s.query(AuditLog).all()
    assert len(rows) == 1 and rows[0].user_id == 1 and "risk_telemetry_weights" in str({c.name: getattr(rows[0], c.name) for c in AuditLog.__table__.columns})
    s.close()


# ── per-connector weights ────────────────────────────────────────────────────────────

FULL = tel.catalog()                 # with the registry's connector-field factors
FULL_CFG = tel.default_config(FULL)
DEF_SEC = lambda **data: {"status": "discovered", "provider": "defender", "label": "Microsoft Defender for Endpoint",  # noqa: E731
                          "category": "edr", "last_seen": NOW.isoformat(), "data": data}
DEF_ON = [{"id": 1, "provider": "defender", "category": "edr", "is_active": True, "status": "connected"}]


@pytest.mark.parametrize("bad", [
    {"categories": {"edr": {"connectors": []}}}, {"categories": {"edr": {"connectors": {"nope": {"weight": 50}}}}},
    {"categories": {"edr": {"connectors": {"defender": {"weight": 101}}}}}, {"categories": {"edr": {"connectors": {"defender": {"weight": -1}}}}},
    {"categories": {"edr": {"connectors": {"defender": {"weight": "50"}}}}}, {"categories": {"edr": {"connectors": {"defender": {"boost": 1}}}}},
    {"categories": {"edr": {"connectors": {"defender": 50}}}},
])
def test_config_rejects_bad_connector_weights(bad):
    with pytest.raises(ValueError):
        tel.validate_config(bad, CAT)


def test_connector_weights_default_empty_and_merge():
    assert all(c["connectors"] == {} for c in CFG["categories"].values())
    cfg = tel.validate_config({"categories": {"edr": {"connectors": {"defender": {"weight": 40}}}}}, CAT)
    assert cfg["categories"]["edr"]["connectors"] == {"defender": {"weight": 40.0}} and cfg["categories"]["siem"]["connectors"] == {}


def _old_formula(t):
    """The scoring as it was before connector weights, re-derived from the factor rows."""
    miss = 1.0
    live = [f for f in t["factors"] if f["enabled"] and f["state"] == "measured" and f["weight"] > 0]
    for ck in {f["category"] for f in live}:
        mine = [f for f in live if f["category"] == ck]
        c_miss = 1.0
        for f in mine:
            c_miss *= 1.0 - f["factor_weight"] / 100.0 * f["score"]
        miss *= 1.0 - mine[0]["category_weight"] / 100.0 * (1.0 - c_miss)
    return round(1.0 - miss, 4)


def test_every_connector_at_100_scores_exactly_as_before():
    import random
    rng = random.Random(20261213)
    provs = {"edr": ["crowdstrike", "defender"], "siem": ["splunk"], "identity": ["okta"], "pentest": ["crowdstrike"]}
    all100 = tel.validate_config({"categories": {"edr": {"connectors": {"crowdstrike": {"weight": 100}, "defender": {"weight": 100}}},
                                                 "siem": {"connectors": {"splunk": {"weight": 100}}},
                                                 "identity": {"connectors": {"okta": {"weight": 100}}}}}, FULL)
    for case in range(120):
        recs = [{**r, "provider": rng.choice(provs[r["category"]])} for r in _random_recs(rng, rng.randint(0, 8))]
        a = SimpleNamespace(**{**vars(ASSET), "platform_properties": rng.choice([None, {"connector_defender": DEF_SEC(
            risk_score=rng.choice(["High", "Low", "Medium"]), av_status=rng.choice(["Disabled", "Updated"]))}])})
        t = tel.asset_telemetry(a, _idx({1: recs}, connections=DEF_ON), FULL_CFG, cat=FULL)
        assert t == tel.asset_telemetry(a, _idx({1: recs}, connections=DEF_ON), all100, cat=FULL), case
        assert t["score"] == _old_formula(t), case
        assert all(f["connector_weight"] == 100.0 for f in t["factors"])


def test_a_connector_weight_scales_only_that_connectors_contribution():
    recs = [_rec("edr", id="d1", provider="crowdstrike", severity="high"), _rec("edr", id="d2", provider="defender", severity="high"),
            _rec("edr", id="k", kind="devices", provider="crowdstrike", agent_status="offline"),
            _rec("siem", id="s", provider="splunk", severity="critical")]
    a = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"connector_defender": DEF_SEC(risk_score="High")}})
    run = lambda raw: tel.asset_telemetry(a, _idx({1: recs}, connections=DEF_ON), tel.validate_config(raw, FULL), cat=FULL)  # noqa: E731
    before = run(None)
    half_cs = run({"categories": {"edr": {"connectors": {"crowdstrike": {"weight": 50}}}}})
    # severity: crowdstrike's 5 points count 2.5, defender's 5 stay 5 -> 7.5 / 20
    assert (_factor(before, "edr.detections")["score"], _factor(half_cs, "edr.detections")["score"]) == (0.5, 0.375)
    assert _factor(half_cs, "edr.detections")["connector_weight"] == 100.0       # max of the providers that hit
    # flag: the reading stays 1.0, the factor's strength halves
    ah = _factor(half_cs, "edr.agent_health")
    assert (ah["score"], ah["connector_weight"]) == (1.0, 50.0)
    # defender's field factor and the SIEM factor are untouched
    for key in ("edr.defender__risk_score", "siem.alerts"):
        assert {k: v for k, v in _factor(half_cs, key).items() if k not in ("telemetry_points", "points")} == \
            {k: v for k, v in _factor(before, key).items() if k not in ("telemetry_points", "points")}
    assert half_cs["score"] < before["score"]
    # a field factor's strength scales with its connector
    half_def = run({"categories": {"edr": {"connectors": {"defender": {"weight": 50}}}}})
    rs = _factor(half_def, "edr.defender__risk_score")
    assert (rs["score"], rs["connector_weight"], rs["factor_weight"]) == (1.0, 50.0, _factor(before, "edr.defender__risk_score")["factor_weight"])
    assert half_def["score"] < before["score"]
    assert run({"categories": {"edr": {"connectors": {"defender": {"weight": 0}, "crowdstrike": {"weight": 0}}}}})["score"] == \
        run({"categories": {"edr": {"enabled": False}}})["score"]


# ── "No EDR reports this host" ───────────────────────────────────────────────────────

EDR_ON = DEF_ON
NO_EDR_ON = tel.validate_config({"categories": {"edr": {"factors": {"no_edr": {"enabled": True}}}}}, CAT)


def _no_edr(asset, conns=EDR_ON, cfg=NO_EDR_ON, ext=False):
    t = tel.asset_telemetry(asset, _idx(connections=conns), cfg, is_external=ext, cat=CAT)
    return t, _factor(t, "edr.no_edr")


def test_no_edr_is_off_by_default_and_changes_nothing():
    assert CAT["edr"]["factors"]["no_edr"]["enabled"] is False and CFG["categories"]["edr"]["factors"]["no_edr"] == {"enabled": False, "weight": 60.0}
    t, f = _no_edr(ASSET, cfg=CFG)
    assert (f["enabled"], f["state"], f["score"]) == (False, "measured", 1.0)
    assert (t["score"], t["known"], t["state"], t["by_category"]["edr"]) == (0.0, False, "not_measured", "not_measured")


def test_no_edr_scores_an_uncovered_internal_host_and_not_a_covered_one():
    t, f = _no_edr(ASSET)
    assert (f["state"], f["score"], f["providers"]) == ("measured", 1.0, ["defender"])
    assert t["score"] == round(0.30 * 0.60, 4)
    onboarded = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"connector_defender": DEF_SEC(onboarding="Onboarded")}})
    assert _no_edr(onboarded)[1]["score"] == 0.0
    discovered_only = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"connector_defender": DEF_SEC(onboarding="CanBeOnboarded")}})
    assert _no_edr(discovered_only)[1]["score"] == 1.0
    agent = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"security_products": {"status": "discovered", "data": {
        "edr_xdr": [{"product": "SentinelOne", "service": "SentinelAgent", "running": True}]}}}})
    assert _no_edr(agent)[1]["score"] == 0.0


@pytest.mark.parametrize("why", ["external", "no_connection", "disconnected", "inactive", "software", "network", "cloud", "retired"])
def test_no_edr_is_not_measured_where_it_does_not_apply(why):
    a, conns, ext = ASSET, EDR_ON, False
    if why == "external":
        ext = True
    elif why == "no_connection":
        conns = [{**EDR_ON[0], "category": "siem"}]
    elif why == "disconnected":
        conns = [{**EDR_ON[0], "status": "error"}]
    elif why == "inactive":
        conns = [{**EDR_ON[0], "is_active": False}]
    elif why == "software":
        a = SimpleNamespace(**{**vars(ASSET), "asset_type": "application", "parent_asset_id": 9})
    elif why == "network":
        a = SimpleNamespace(**{**vars(ASSET), "platform_kind": "network"})
    elif why == "cloud":
        a = SimpleNamespace(**{**vars(ASSET), "asset_type": "cloud"})
    else:
        a = SimpleNamespace(**{**vars(ASSET), "status": "decommissioned"})
    t, f = _no_edr(a, conns=conns, ext=ext)
    assert (f["state"], f["score"], t["score"]) == ("not_measured", None, 0.0)


# ── GET /telemetry/fields coverage counts ────────────────────────────────────────────

def test_fields_endpoint_counts_reporting_assets_and_filled_fields(db, monkeypatch):
    from grc.modules.risk_posture import telemetry_router as tr
    monkeypatch.setattr(tr, "get_user_primary_tenant", lambda u, d: 1)
    monkeypatch.setattr(tr, "_owner_scope", lambda d, u, t: None)
    db.add_all([IntegrationConnection(tenant_id=1, integration_type="defender", category="edr", connection_name="mde",
                                      console_url="https://fixture.invalid", is_active=True, status="connected"),
                IntegrationConnection(tenant_id=2, integration_type="crowdstrike", category="edr", connection_name="cs",
                                      console_url="https://fixture.invalid", is_active=True, status="connected")])
    db.get(ITAsset, 1).platform_properties = {"connector_defender": DEF_SEC(risk_score="High", av_status="")}
    db.get(ITAsset, 2).platform_properties = {"connector_defender": DEF_SEC(risk_score="Low", tags=[])}
    db.get(ITAsset, 4).platform_properties = {"connector_defender": DEF_SEC(risk_score="High")}   # tenant 2: not counted
    db.commit()
    out = tr.get_fields(db, SimpleNamespace(id=1))["providers"]
    assert [p["provider"] for p in out] == ["defender"]
    p = out[0]
    assert (p["assets_reported"], p["category_label"], p["connected"]) == (2, "Endpoint / EDR", True)
    by = {f["key"]: f["assets_with_value"] for f in p["fields"]}
    assert (by["risk_score"], by["av_status"], by["tags"], by["exposure_level"]) == (2, 0, 0, 0)


def test_a_stale_saved_key_drops_itself_and_keeps_every_other_weight():
    """A connector or template field removed after the admin saved must not reset all their weights."""
    raw = {"weight": 55, "categories": {
        "edr": {"weight": 42,
                "factors": {"gone_provider__gone_field": {"enabled": True, "weight": 9}},
                "connectors": {"defender": {"weight": 70}, "gone_provider": {"weight": 10}},
                "custom_factors": {"gone_provider__x": {"weight": 5}}},
        "gone_category": {"weight": 1}}}
    with pytest.raises(ValueError):
        tel.validate_config(raw)                       # the API still rejects it on save
    cfg = tel.validate_config(tel._known_only(raw))   # a stored copy keeps everything else
    assert cfg["weight"] == 55 and cfg["categories"]["edr"]["weight"] == 42
    assert cfg["categories"]["edr"]["connectors"] == {"defender": {"weight": 70.0}}
