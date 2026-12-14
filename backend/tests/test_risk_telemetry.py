"""Connector telemetry -> risk factors (grc/modules/risk_posture/telemetry.py).

Covers: matching a record to an asset, each factor's points, shares and on/off, freshness / stale,
"no telemetry = score unchanged", tenant isolation, config validation (shares add up to 100), converting a config
saved in the old shape, the formula (max per type, no dilution), and the "why this score" rows."""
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
    """A row by its full key "<type>.<source>.<item>", or the first row of "<type>.<item>"."""
    return next(f for f in t["factors"] if key in (f["key"], f"{f['category']}.{f['factor']}"))


def vc(**kw):
    return {"version": tel.CONFIG_VERSION, **kw}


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
    assert not any(f["category"] == "cmdb" for f in tel.asset_telemetry(ASSET, _idx(), CFG, cat=CAT)["factors"])   # no CMDB: no rows at all
    idx = _idx(cmdb_synced_at=NOW, cmdb_providers=["broadcom_cmdb"])
    assert _factor(tel.asset_telemetry(ASSET, idx, CFG, cat=CAT), "cmdb.unregistered")["score"] == 1.0
    reg = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"cmdb": {"broadcom_cmdb": {"ci_id": "CI-9", "status": "Retired"}}}})
    t = tel.asset_telemetry(reg, idx, CFG, cat=CAT)
    assert _factor(t, "cmdb.unregistered")["score"] == 0.0 and _factor(t, "cmdb.lifecycle")["score"] == 1.0
    assert not any(f["factor"] == "unregistered" for f in tel.asset_telemetry(ASSET, idx, CFG, is_external=True, cat=CAT)["factors"])


# ── missing = not measured, old = stale, off = off ───────────────────────────────────

def test_no_telemetry_is_not_measured_not_safe():
    t = tel.asset_telemetry(ASSET, _idx(), CFG, cat=CAT)
    assert (t["known"], t["state"], t["score"]) == (False, "not_measured", 0.0)
    assert all(f["state"] == "not_measured" and f["score"] is None for f in t["factors"])


def test_old_telemetry_is_stale_shown_and_not_counted():
    t = tel.asset_telemetry(ASSET, _idx({1: [_rec("siem", days_old=8, severity="critical")]}), CFG, cat=CAT)
    f = _factor(t, "siem.alerts")
    assert (f["state"], f["score"], f["value"], f["telemetry_points"]) == ("stale", 0.5, "1 critical", 0.0)
    assert (t["known"], t["state"], t["by_category"]["siem"]) == (False, "stale", "stale")
    wider = tel.validate_config({"categories": {"siem": {"fresh_days": 30}}}, CAT)
    assert _factor(tel.asset_telemetry(ASSET, _idx({1: [_rec("siem", days_old=8, severity="critical")]}), wider, cat=CAT), "siem.alerts")["state"] == "measured"


def test_connector_shares_and_on_off():
    cat = {k: {**v, "providers": ["p1"]} for k, v in CAT.items()}          # one connector "p1" of every type
    recs = [_rec("siem", id="a", severity="critical"), _rec("pentest", id="x", kind="exploits")]   # siem 0.5, pentest 1.0
    score = lambda cfg: tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=cat)["score"]          # noqa: E731
    bar = lambda **w: vc(categories={ck: {"sources": {"p1": {"share": v}}} for ck, v in w.items()})  # noqa: E731
    # default bars are the type weights: siem 20 x 0.5 + pentest 25 x 1.0, over 20 + 25
    assert score(tel.default_config(cat)) == round((20 * 0.5 + 25 * 1.0) / 45, 4)
    assert score(tel.validate_config(bar(siem=75, pentest=25), cat)) == round((75 * 0.5 + 25) / 100, 4)
    off = tel.validate_config(bar(pentest=0), cat)
    assert score(off) == 0.5                      # bar 0 = off; SIEM alone is not watered down by it
    assert _factor(tel.asset_telemetry(ASSET, _idx({1: recs}), off, cat=cat), "pentest.confirmed_exploits")["enabled"] is False
    assert off["categories"]["siem"]["sources"]["p1"]["items"] == tel.default_config(cat)["categories"]["siem"]["sources"]["p1"]["items"]   # a bar alone keeps the items


def test_a_connector_counts_on_whichever_asset_it_reports_with_that_groups_bar():
    cat = {k: {**v, "providers": ["p1"]} for k, v in CAT.items()}          # one connector "p1" of every type
    recs = _idx({1: [_rec("siem", id="a", severity="critical"), _rec("pentest", id="x", kind="exploits")]})   # siem 0.5, pentest 1.0
    score = lambda cfg, ext: tel.asset_telemetry(ASSET, recs, cfg, is_external=ext, cat=cat)["score"]   # noqa: E731
    bars = tel.validate_config(vc(categories={"siem": {"sources": {"p1": {"share": 75, "external_share": 25}}},
                                              "pentest": {"sources": {"p1": {"share": 25, "external_share": 75}}}}), cat)
    assert score(bars, False) == round((75 * 0.5 + 25) / 100, 4)    # internal asset: the internal bars
    assert score(bars, True) == round((25 * 0.5 + 75) / 100, 4)     # website: the websites bars
    assert tel.groups_of("ai_usage") == ("internal",) and tel.groups_of("easm_source") == ("internal", "external")
    assert all(sv["external_share"] == 0 for sv in CFG["categories"]["ai_usage"]["sources"].values())   # AI usage reads PCs only


def test_a_version_2_config_keeps_scoring_the_same_assets_and_pentests_also_count_on_websites():
    cat = {k: {**v, "providers": ["p1"]} for k, v in CAT.items()}
    cfg = tel.validate_config({"version": 2, "categories": {"siem": {"sources": {"p1": {"share": 60}}},
                                                            "easm_source": {"sources": {"p1": {"share": 100}}}}}, cat)
    c = cfg["categories"]
    assert (cfg["version"], c["siem"]["sources"]["p1"]["external_share"], c["easm_source"]["sources"]["p1"]["share"],
            c["easm_source"]["sources"]["p1"]["external_share"]) == (tel.CONFIG_VERSION, 0.0, 0.0, 100.0)
    assert c["pentest"]["sources"]["p1"]["external_share"] == c["pentest"]["sources"]["p1"]["share"] == 25
    siem = _idx({1: [_rec("siem", severity="critical")]})
    assert tel.asset_telemetry(ASSET, siem, cfg, is_external=True, cat=cat)["known"] is False   # as before: SIEM never scored a website


def test_caiva_own_readings_are_not_connector_data():
    """The external probe is the outside-in model's, the agent's antivirus read and AI discovery are CAIVA's own:
    none is a connector, so none scores here (EASM is only its connectors' fields)."""
    pp = {"external_probe": {"probed_at": NOW.isoformat(), "tls_expired": True, "live": True},
          "defender": {"status": "discovered", "data": {"antivirus_enabled": False}}, "ai": {"factor_scores": {"exposure": 1.0}}}
    t = tel.asset_telemetry(SimpleNamespace(**{**vars(ASSET), "platform_properties": pp}), _idx(), CFG, is_external=True, cat=CAT)
    assert (t["factors"], t["known"], t["score"]) == ([], False, 0.0)
    assert "endpoint" not in CAT and "ai" not in CAT and CAT["easm_source"]["factors"] == {}


def test_a_null_field_is_not_measured_never_safe_or_bad():
    """A vendor that does not expose a field sends null: the factor stays not measured."""
    recs = tel.normalise_records("edr", "p", 1, "c", {"devices": [{"hostname": "srv", "agent_status": None, "isolated": None}],
                                                      "events": [{"id": "S", "host": "srv", "severity": None, "mfa": None, "privileged": None}]}, NOW)
    t = tel.asset_telemetry(ASSET, _idx({1: recs + [dict(r, category="identity") for r in recs]}), CFG, cat=CAT)
    assert {f"{f['category']}.{f['factor']}": f["state"] for f in t["factors"] if f["category"] in ("edr", "identity")} == {
        "edr.detections": "not_measured", "edr.agent_health": "not_measured", "edr.isolation": "not_measured", "edr.no_edr": "not_measured",
        "identity.risky_signins": "not_measured", "identity.privileged_logons": "not_measured", "identity.mfa_gap": "not_measured"}
    assert (t["known"], t["score"]) == (False, 0.0)
    idx = _idx(cmdb_synced_at=NOW, cmdb_providers=["x"])
    null_ci = SimpleNamespace(**{**vars(ASSET), "platform_properties": {"cmdb": {"x": {"ci_id": "CI-1", "status": None, "owner": None}}}})
    assert _factor(tel.asset_telemetry(null_ci, idx, CFG, cat=CAT), "cmdb.lifecycle")["state"] == "not_measured"


@pytest.mark.parametrize("bad", [
    vc(nope=1), vc(weight=101), vc(weight=-1), vc(weight="15"), vc(enabled="yes"), {"version": 4},
    vc(categories={"quantum": {}}), vc(categories={"siem": {"share": 500}}), vc(categories={"siem": {"fresh_days": 0}}),
    vc(categories={"siem": {"fresh_days": 400}}), vc(categories={"siem": {"colour": "red"}}), vc(categories={"siem": {"weight": 20}}),
    vc(categories={"edr": {"sources": {"ghost": {}}}}), vc(categories={"edr": {"sources": {"defender": {"items": {"ghost": {}}}}}}),
    vc(categories={"edr": {"sources": {"defender": {"items": {"detections": {"share": 101}}}}}}),
    vc(categories={"edr": {"sources": {"defender": {"items": {"detections": {"boost": 2}}}}}}),
    vc(categories={"edr": {"sources": {"defender": {"items": {"detections": {"share": 100, "rule": {"empty": True}}}}}}}),
    vc(categories={"edr": {"sources": {"defender": {"extra": {}}}}}), vc(categories={"endpoint": {}}), [],
])
def test_config_rejects_unknown_keys_and_out_of_range(bad):
    with pytest.raises(ValueError):
        tel.validate_config(bad, FULL)


def test_config_merges_a_partial_over_the_defaults():
    cfg = tel.validate_config(vc(weight=40, categories={"edr": {"sources": {"defender": {"share": 50, "items": {"detections": {"share": 100}}}}}}), FULL)
    assert cfg["weight"] == 40 and cfg["categories"]["edr"]["sources"]["defender"]["share"] == 50
    # items given replace the default items: what they do not list is off
    assert cfg["categories"]["edr"]["sources"]["defender"]["items"] == {"detections": {"enabled": True, "share": 100.0}}
    # a type share saved before connector bars becomes the bar of each of its connectors
    old = tel.validate_config(vc(categories={"edr": {"share": 35}}), FULL)
    assert {sv["share"] for sv in old["categories"]["edr"]["sources"].values()} == {35.0} and "share" not in old["categories"]["edr"]
    assert cfg["categories"]["siem"] == FULL_CFG["categories"]["siem"] and tel.validate_config(None, FULL) == FULL_CFG


def test_default_shares_add_up_to_100_inside_every_source():
    full = tel.default_config(FULL)
    for ck, c in full["categories"].items():
        for src, sv in c["sources"].items():
            on = [e["share"] for e in sv["items"].values() if e["enabled"]]
            assert sum(on) in (0, 100), (ck, src)
    assert full["categories"]["edr"]["sources"]["defender"]["items"]["no_edr"] == {"enabled": False, "share": 0.0}   # optional, off


@pytest.mark.parametrize("raw,visible", [
    (vc(categories={"edr": {"sources": {"defender": {"items": {"detections": {"share": 60}}}}}}), None),          # a connector at 60%
    (vc(categories={"edr": {"sources": {"defender": {"items": {"detections": {"share": 60}, "isolation": {"share": 41}}}}}}), None),
    (vc(categories={"siem": {"sources": {"splunk": {"share": 30}}}, "edr": {"sources": {"defender": {"share": 30}}}}),
     [("siem", "splunk"), ("edr", "defender")]),                                                                      # connected bars at 60%
    (vc(categories={"siem": {"sources": {"splunk": {"share": 60}}}, "edr": {"sources": {"defender": {"share": 30}}}}),
     [("siem", "splunk"), ("edr", "defender"), ("identity", "okta")]),                                               # 90 + Okta's 15
])
def test_shares_must_add_up_to_100(raw, visible):
    with pytest.raises(ValueError, match="add up to"):
        tel.validate_config(raw, FULL, visible=visible)
    tel.validate_config(raw, FULL, visible=visible, check_sums=False)    # a stored copy / a preview still loads


def test_shares_that_add_up_to_100_or_count_nothing_are_accepted():
    ok = vc(categories={"siem": {"sources": {"splunk": {"share": 60, "external_share": 0}}}, "edr": {"sources": {"defender": {"share": 40, "external_share": 0, "items": {
        "detections": {"share": 70}, "isolation": {"share": 30}, "agent_health": {"enabled": False, "share": 90}}}}},
        "easm_source": {"sources": {"shodan": {"share": 0, "external_share": 100}}}})
    # internal assets and websites are separate groups: each adds up to 100 on its own
    cfg = tel.validate_config(ok, FULL, visible=[("siem", "splunk"), ("edr", "defender"), ("easm_source", "shodan")])
    assert cfg["categories"]["siem"]["sources"]["splunk"]["share"] == 60
    nothing = vc(categories={"edr": {"sources": {"defender": {"items": {"detections": {"enabled": False, "share": 100}}}}}})
    tel.validate_config(nothing, FULL)                                   # nothing ticked = nothing counted, allowed


def test_a_category_added_to_the_registry_later_is_picked_up(monkeypatch):
    from grc.modules.connectors import registry
    monkeypatch.setitem(registry.PROVIDER_REGISTRY, "newndr", registry.ProviderMeta(provider="newndr", label="New NDR", category="ndr", description="", auth_method="api_key"))
    cat = tel.catalog()
    assert "alerts" in cat["ndr"]["factors"] and "vuln_scanner" not in cat and "newndr" in cat["ndr"]["providers"]
    assert "alerts" not in cat["ticketing"]["factors"]   # ticketing scores only the fields it writes on the asset
    cfg = tel.validate_config(vc(categories={"ndr": {"sources": {"newndr": {"share": 12}}}}), cat)
    assert {k: v for k, v in cfg["categories"]["ndr"]["sources"]["newndr"].items() if k != "external_share"} == {"share": 12.0, "items": {"alerts": {"enabled": True, "share": 100.0}}}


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
    # only SIEM measures it: connector score = Splunk's alerts (share 100) x 1.0 = 1.0; uplift = (100 - 50) x 1.0 x 20% = 10
    assert (out["score"], out["band"]["label"], out["telemetry"]["uplift"], out["telemetry"]["base_score"]) == (60.0, "elevated", 10.0, 50.0)
    assert out["contributions"] == {**BASE["contributions"], "telemetry": 10.0}
    assert abs(sum(out["contributions"].values()) - out["score"]) < 0.05                       # the rows add up to the total
    for k in ("components", "weights", "known_dimensions", "data_quality"):                     # the base model is untouched
        assert out[k] == BASE[k]
    f = _factor(out["telemetry"], "siem.alerts")
    assert (f["key"], f["providers"], f["provider_labels"], f["connections"], f["value"], f["count"], f["points"], f["share"], f["last_seen"]) == \
        ("siem.splunk.alerts", ["splunk"], ["Splunk"], ["splunk-1-0"], "2 critical", 2, 10.0, 100.0, NOW.isoformat())
    assert BASE["score"] == 50.0 and "telemetry" not in BASE["contributions"]                  # the base result is not mutated
    for cfg in (tel.validate_config(vc(weight=0)), tel.validate_config(vc(enabled=False))):  # X = 0 / off: unchanged
        assert {k: v for k, v in tel.with_telemetry(db, 1, asset, BASE, cfg).items() if k != "telemetry"} == BASE
    assert tel.with_telemetry(db, 1, asset, BASE, tel.validate_config(vc(weight=60)))["score"] == 80.0


def test_factor_points_sum_to_the_uplift(db):
    _sync(db, 1, "siem", "splunk", {"events": [{"id": "E1", "severity": "critical", "host": "SRV01"}]})          # 0.5
    _sync(db, 1, "pentest", "metasploit", {"exploits": [{"id": "X1", "host": "SRV01", "exploit": "x"}]})          # 1.0
    _sync(db, 1, "edr", "crowdstrike", {"events": [{"id": "D1", "severity": "medium", "host": "SRV01"}]})
    tel.load_index(db, 1, NOW)
    out = tel.with_telemetry(db, 1, db.get(ITAsset, 1), BASE)
    pts = {f["key"]: f["points"] for f in out["telemetry"]["factors"] if f["points"]}
    assert set(pts) == {"siem.splunk.alerts", "pentest.metasploit.confirmed_exploits", "edr.crowdstrike.detections"}
    assert round(sum(pts.values()), 1) == out["telemetry"]["uplift"] == out["contributions"]["telemetry"]
    assert round(out["score"] - BASE["score"], 1) == out["telemetry"]["uplift"]
    assert pts["pentest.metasploit.confirmed_exploits"] > pts["siem.splunk.alerts"] > pts["edr.crowdstrike.detections"]
    # connector score = (edr 30 x detections' share x 0.1 + siem 20 x alerts' share x 0.5 + pentest 25 x exploits' share x 1.0) / 75,
    # each check's share being its default share in that connector (built-in-rule fields take the rest); uplift = 50 x that x 20%
    sh = {f["key"]: f["share"] / 100 for f in out["telemetry"]["factors"]}
    tel_score = (30 * sh["edr.crowdstrike.detections"] * 0.1 + 20 * sh["siem.splunk.alerts"] * 0.5 + 25 * sh["pentest.metasploit.confirmed_exploits"]) / 75
    assert out["telemetry"]["score"] == round(tel_score, 4) and out["telemetry"]["uplift"] == round(50 * tel_score * 0.20, 1)


def test_outside_in_result_gets_the_uplift_too(db):
    _sync(db, 1, "pentest", "metasploit", {"exploits": [{"id": "X1", "host": "web.bank.example", "exploit": "sqli"}]})
    tel.load_index(db, 1, NOW)
    easm = {"mode": "easm", "score": 20.0, "band": {"label": "contained"}, "data_quality": 100.0,
            "components": {"hygiene": {"score": 0.2, "weight": 1.0, "known": True, "weight_pct": 100}},
            "weights": {"hygiene": 1.0}, "known_dimensions": ["hygiene"], "contributions": {"hygiene": 20.0}}
    out = tel.with_telemetry(db, 1, db.get(ITAsset, 2), easm)
    share = _factor(out["telemetry"], "pentest.metasploit.confirmed_exploits")["share"] / 100
    uplift = round(80 * share * 0.20, 1)                                  # only pentest measures it: 80 x the exploit check's share x 20%
    assert out["score"] == 20 + uplift and out["band"]["label"] == "watch"
    assert out["components"] == easm["components"] and out["contributions"] == {"hygiene": 20.0, "telemetry": uplift}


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
    """Property, 400 random assets: the score with connector data is never below the score without it and never
    above 100, and one more adverse record from a connector that already measures the asset never lowers it.
    (A record from a type that did not measure the asset can: that type now takes its share, as in the main score.)"""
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
        cfg = tel.validate_config(vc(weight=rng.choice([1, 15, 30, 60, 100]),
                                     categories={c: {"share": rng.choice([0, 10, 25, 50])} for c in ("edr", "siem", "identity", "pentest")}), CAT)
        recs = _random_recs(rng, rng.randint(0, 8))
        score = lambda rs: tel.apply_uplift(base, tel.asset_telemetry(ASSET, _idx({1: rs}), cfg, cat=CAT), cfg)["score"]  # noqa: E731
        before_t = tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=CAT)
        new = {**rng.choice(adverse)(), "id": "new"}
        before, after = score(recs), score(recs + [new])
        floor = base["score"]
        if before is None:                      # unscored and nothing adverse counted: stays unscored
            assert floor is None and (after is None or 0.0 <= after <= 100.0), case
            continue
        assert (floor or 0.0) <= before <= 100.0, (case, floor, before)
        assert after is not None and (floor or 0.0) <= after <= 100.0, (case, before, after)
        if any(f["category"] == new["category"] and f["state"] == "measured" and f["enabled"] for f in before_t["factors"]):
            assert after >= before, (case, before, after)
            raised += after > before
    assert raised > 30                           # the property is not vacuous


def test_full_telemetry_at_full_weight_reaches_exactly_100():
    recs = [_rec("siem", id=str(i), severity="critical") for i in range(3)]
    cfg = tel.validate_config(vc(weight=100), CAT)
    out = tel.apply_uplift(BASE, tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=CAT), cfg)
    assert (out["score"], out["band"]["label"], out["telemetry"]["uplift"]) == (100.0, "severe", 50.0)


@pytest.mark.parametrize("base,conn,x,want", [(50.0, 1.0, 20, 60.0), (50.0, 0.5, 20, 55.0), (80.0, 0.5, 40, 84.0), (0.0, 0.25, 100, 25.0), (100.0, 1.0, 100, 100.0)])
def test_the_uplift_is_the_gap_times_the_connector_score_times_x(base, conn, x, want):
    """final = main + (100 - main) x connector score x X%."""
    recs = [_rec("siem", id="a", severity="critical")] * int(conn * 2)   # each critical = 0.5 of the SIEM alerts check
    if conn == 0.25:
        recs = [_rec("siem", id="a", severity="high")]
    cfg = tel.validate_config(vc(weight=x), CAT)
    t = tel.asset_telemetry(ASSET, _idx({1: recs}), cfg, cat=CAT)
    assert t["score"] == conn
    assert tel.apply_uplift({**BASE, "score": base}, t, cfg)["score"] == want


def test_tenant_summary_numbers_equal_their_rows(db, monkeypatch):
    monkeypatch.setattr(tel, "inventory_assets", lambda d, t, owner_id=None: d.query(ITAsset).filter(ITAsset.tenant_id == t).all())

    class _Frozen(datetime):   # the records are dated from NOW: read them on that day, not today
        @classmethod
        def utcnow(cls):
            return NOW
    monkeypatch.setattr(tel, "datetime", _Frozen)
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
    assert [(d["key"], d["assets"]) for d in s["drivers"]] == [("edr.crowdstrike.detections", 1)]
    recs = {r["title"]: r for r in s["records"]}
    assert recs["Mimikatz"]["factors"] == ["edr.crowdstrike.detections"] and recs["Mimikatz"]["fresh"] and recs["Mimikatz"]["asset_id"] == 1
    assert recs["Mimikatz"]["scored"] and edr["records_matched"] == sum(1 for r in s["records"] if r["category"] == "edr" and r["scored"])
    assert not next(r for r in s["records"] if r["category"] == "identity")["fresh"]
    # the factor's count on an asset row == the records its drill lists
    f = next(x for x in rows[0]["factors"] if x["key"] == "edr.crowdstrike.detections") if rows[0]["id"] == 1 else None
    assert f and f["count"] == sum(1 for r in s["records"] if r["asset_id"] == 1 and "edr.crowdstrike.detections" in r["factors"] and r["fresh"])


def test_an_asset_measured_by_one_type_is_not_diluted_by_the_others():
    """Only the types that measure the asset count, their shares rescaled to 100: an exploit-only host scores the
    pentest connector's full reading whatever the EDR / SIEM / identity shares are."""
    exploit_only = _idx({1: [_rec("pentest", id="x", kind="exploits")]})
    score = lambda raw: tel.asset_telemetry(ASSET, exploit_only, tel.validate_config(raw, CAT), cat=CAT)["score"]  # noqa: E731
    assert score(None) == 1.0
    for w in (0, 20, 80, 100):
        assert score(vc(categories={"siem": {"share": w}, "edr": {"share": w}, "identity": {"share": w}})) == 1.0
    assert score(vc(categories={"pentest": {"share": 60}})) == 1.0
    # a second type that measures the host does take its share: EDR covers it and saw nothing (a measured 0)
    both = _idx({1: [_rec("pentest", id="x", kind="exploits"), _rec("edr", id="d", kind="devices", agent_status="online", isolated=False)]})
    t = tel.asset_telemetry(ASSET, both, CFG, cat=CAT)
    assert t["score"] == round(25 / (25 + 30), 4)


def test_every_connector_that_reports_the_asset_counts_by_its_bar():
    recs = [_rec("edr", id="c", provider="crowdstrike", severity="critical"), _rec("edr", id="c2", provider="crowdstrike", severity="critical"),
            _rec("edr", id="d", provider="defender", severity="medium"), _rec("siem", id="s", provider="splunk", severity="critical")]
    t = tel.asset_telemetry(ASSET, _idx({1: recs}), CFG, cat=CAT)
    cs, de = _factor(t, "edr.crowdstrike.detections"), _factor(t, "edr.defender.detections")
    assert (cs["score"], de["score"]) == (1.0, 0.1)
    # CrowdStrike 0.6 x 1.0, Defender 0.6 x 0.1, Splunk 0.5, each by its bar (default: the type weight 30 / 30 / 20)
    assert t["score"] == round((30 * 0.6 + 30 * 0.06 + 20 * 0.5) / 80, 4)
    assert cs["telemetry_points"] > 0 and de["telemetry_points"] > 0 and cs["connector_share"] == 30
    assert round(sum(f["telemetry_points"] for f in t["factors"]), 1) == round(t["score"] * 100, 1)
    worse = recs + [_rec("edr", id="d2", provider="defender", severity="high")]
    assert tel.asset_telemetry(ASSET, _idx({1: worse}), CFG, cat=CAT)["score"] > t["score"]


# ── the save endpoint: Administrator only, validated, audited ────────────────────────

def _admin_db():
    from grc.models import GRCUser, Role, UserRole
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[t.__table__ for t in (Tenant, GRCUser, Role, UserRole, AuditLog, IntegrationConnection, ITAsset)])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add(Tenant(id=1, name="A", slug="a"))
    s.add_all([GRCUser(id=1, username="admin", email="a@x.test", is_active=True), GRCUser(id=2, username="viewer", email="v@x.test", is_active=True)])
    s.add_all([Role(id=1, name="Administrator"), Role(id=2, name="Viewer"), UserRole(user_id=1, role_id=1, tenant_id=1), UserRole(user_id=2, role_id=2, tenant_id=1)])
    s.commit()
    return s


def test_put_config_is_admin_only_validated_and_audited(monkeypatch):
    from fastapi import HTTPException
    from grc.models import GRCUser
    from grc.modules.risk_posture import telemetry_router as tr
    monkeypatch.setattr(tr, "get_user_primary_tenant", lambda u, d: 1)
    s = _admin_db()
    req = SimpleNamespace(state=SimpleNamespace(), client=None)
    body = tr.ConfigBody(config=vc(categories={"siem": {"share": 80}}))
    with pytest.raises(HTTPException) as denied:
        tr.put_config(body, req, s, s.get(GRCUser, 2))
    assert denied.value.status_code == 403 and "risk_telemetry" not in (s.get(Tenant, 1).settings or {})
    with pytest.raises(HTTPException) as invalid:
        tr.put_config(tr.ConfigBody(config=vc(weight=101)), req, s, s.get(GRCUser, 1))
    assert invalid.value.status_code == 422 and "risk_telemetry" not in (s.get(Tenant, 1).settings or {})
    # the tenant connects Splunk and CrowdStrike: their bars must add up to 100
    s.add_all([IntegrationConnection(tenant_id=1, integration_type="splunk", category="siem", connection_name="spl", console_url="https://fixture.invalid",
                                     is_active=True, status="connected"),
               IntegrationConnection(tenant_id=1, integration_type="crowdstrike", category="edr", connection_name="cs", console_url="https://fixture.invalid",
                                     is_active=True, status="connected")])
    s.commit()
    with pytest.raises(HTTPException) as off100:
        tr.put_config(body, req, s, s.get(GRCUser, 1))   # Splunk 80 + CrowdStrike's default 30
    assert off100.value.status_code == 422 and "110%" in off100.value.detail
    ok = vc(categories={"siem": {"sources": {"splunk": {"share": 80, "external_share": 50}}}, "edr": {"sources": {"crowdstrike": {"share": 20, "external_share": 50}}}})
    out = tr.put_config(tr.ConfigBody(config=ok), req, s, s.get(GRCUser, 1))
    assert out["config"]["categories"]["siem"]["sources"]["splunk"]["share"] == 80
    assert s.get(Tenant, 1).settings["risk_telemetry"]["categories"]["siem"]["sources"]["splunk"]["share"] == 80
    rows = s.query(AuditLog).all()
    assert len(rows) == 1 and rows[0].user_id == 1 and "risk_telemetry_weights" in str({c.name: getattr(rows[0], c.name) for c in AuditLog.__table__.columns})
    s.close()


def test_get_config_lists_every_connector_and_only_connected_ones_count(monkeypatch):
    from grc.models import GRCUser
    from grc.modules.risk_posture import telemetry_router as tr
    monkeypatch.setattr(tr, "get_user_primary_tenant", lambda u, d: 1)
    s = _admin_db()
    out = tr.get_config(s, s.get(GRCUser, 1))
    assert out["is_custom"] is False and out["config"] == out["defaults"]
    assert {t["key"] for t in out["types"]} >= {"edr", "siem", "identity", "cmdb", "easm_source"} and not {"endpoint", "ai"} & {t["key"] for t in out["types"]}
    assert not any(b["connected"] or b["added"] for t in out["types"] for b in t["sources"])   # nothing added: every box grey
    assert {t["key"]: t["groups"] for t in out["types"]}["easm_source"] == ["internal", "external"]
    # every connector of the registry is listed (91), also those that put nothing on an asset: no bar for them
    from grc.modules.connectors.registry import list_providers
    boxes = {b["key"]: b for t in out["types"] for b in t["sources"]}
    assert set(boxes) == {p.provider for p in list_providers() if not p.internal and p.category} | {"caiva_ai"}
    assert boxes["caiva_ai"]["builtin"] and [t["groups"] for t in out["types"] if t["key"] == "ai_usage"] == [["internal"]]
    assert boxes["zendesk"].get("scores") is False and boxes["fireflies"].get("scores") is False and "scores" not in boxes["defender"]
    s.add_all([IntegrationConnection(tenant_id=1, integration_type="defender", category="edr", connection_name="mde", console_url="https://fixture.invalid",
                                     is_active=True, status="connected"),
               IntegrationConnection(tenant_id=1, integration_type="crowdstrike", category="edr", connection_name="cs", console_url="https://fixture.invalid",
                                     is_active=False, status="error"),
               ITAsset(id=1, tenant_id=1, name="pc", asset_type="workstation", platform_properties={"defender": {"status": "discovered", "data": {}}})])
    s.commit()
    out = tr.get_config(s, s.get(GRCUser, 1))
    edr = next(t for t in out["types"] if t["key"] == "edr")
    # connected first, then added, then the rest; no CAIVA agent box although the PC has its antivirus read
    assert [(b["key"], b["added"], b["connected"]) for b in edr["sources"][:2]] == [("defender", True, True), ("crowdstrike", True, False)]
    assert not any(b["added"] for b in edr["sources"][2:])
    assert [c["key"] for c in edr["sources"][0]["checks"]] == ["detections", "agent_health", "isolation", "no_edr"]
    assert out["config"]["categories"]["edr"]["sources"]["defender"]["share"] == 100   # the only connected one, rescaled for the page
    s.close()


# ── configs saved in the old shape (independent strengths) ─────────────────────────────

FULL = tel.catalog()                 # with the registry's connectors and their fields
FULL_CFG = tel.default_config(FULL)
DEF_SEC = lambda **data: {"status": "discovered", "provider": "defender", "label": "Microsoft Defender for Endpoint",  # noqa: E731
                          "category": "edr", "last_seen": NOW.isoformat(), "data": data}
DEF_ON = [{"id": 1, "provider": "defender", "category": "edr", "is_active": True, "status": "connected"}]


def _old_defaults(cat):
    """The default config exactly as the old (pre-shares) code built it."""
    return {"enabled": True, "weight": 30.0, "categories": {
        ck: {"enabled": bool(c.get("enabled", True)), "weight": float(c["weight"]), "fresh_days": int(c["fresh_days"]),
             "factors": {fk: {"enabled": bool(f.get("enabled", True)), "weight": float(f["weight"])} for fk, f in c["factors"].items()},
             "custom_factors": {}, "connectors": {}} for ck, c in cat.items()}}


def test_the_old_default_config_converts_to_exactly_the_version_2_defaults():
    assert tel.validate_config(_old_defaults(FULL), FULL) == tel.validate_config({"version": 2}, FULL)


def test_an_old_saved_config_converts_its_weights_into_shares():
    old = {"enabled": True, "weight": 45, "categories": {
        "siem": {"weight": 40, "fresh_days": 3},
        "identity": {"enabled": False, "weight": 15},
        "edr": {"weight": 30, "factors": {"detections": {"weight": 50}, "agent_health": {"weight": 50}, "isolation": {"enabled": False, "weight": 15},
                                          "defender__risk_score": {"enabled": False, "weight": 30}},
                "connectors": {"crowdstrike": {"weight": 50}},
                "custom_factors": {"defender__aad_joined": {"enabled": True, "weight": 25, "rule": {"when": False}}}}}}
    cfg = tel.validate_config(old, FULL)                           # converted, and the result is a valid new-shape config
    assert cfg["version"] == tel.CONFIG_VERSION and cfg["weight"] == 30.0           # X scaled: 45 x 20 / 30
    assert (cfg["categories"]["siem"]["sources"]["splunk"]["share"], cfg["categories"]["siem"]["fresh_days"],
            cfg["categories"]["identity"]["sources"]["okta"]["share"]) == (40.0, 3, 0.0)
    cs = cfg["categories"]["edr"]["sources"]["crowdstrike"]["items"]
    assert {k: e["share"] for k, e in cs.items() if k in ("detections", "agent_health", "isolation") and e["enabled"]} == {"detections": 24.0, "agent_health": 25.0}   # 50 / 205 each; the tie goes to the first key
    assert cs["isolation"] == {"enabled": False, "share": 0.0}
    assert sum(e["share"] for e in cs.values() if e["enabled"]) == 100   # the old connector weight scaled all of it alike: gone
    de = cfg["categories"]["edr"]["sources"]["defender"]["items"]
    assert de["defender__risk_score"]["enabled"] is False and de["defender__aad_joined"]["rule"] == {"when": False}
    assert sum(e["share"] for e in de.values() if e["enabled"]) == 100
    assert tel.validate_config(cfg, FULL) == cfg                   # saved again unchanged


@pytest.mark.parametrize("junk", [
    {"weight": "lots", "categories": {"siem": {"weight": None, "fresh_days": -4, "factors": [], "connectors": {"x": 5}}}},
    {"categories": {"gone_category": {"weight": 1}, "edr": {"factors": {"gone__field": {"weight": 9}}, "custom_factors": {"gone__x": {"weight": 5}, "defender__tags": "on"}}}},
    {"categories": []}, {"enabled": "maybe"},
])
def test_an_old_config_never_crashes_the_conversion(junk):
    cfg = tel.validate_config(junk, FULL)
    assert cfg["version"] == tel.CONFIG_VERSION and set(cfg["categories"]) == set(FULL)


def test_resolve_config_loads_an_old_shape_saved_config(db):
    db.get(Tenant, 1).settings = {"risk_telemetry": {"weight": 60, "categories": {"siem": {"weight": 70, "fresh_days": 2}}}}
    db.commit()
    cfg = tel.resolve_config(db, 1)
    assert (cfg["version"], cfg["weight"], cfg["categories"]["siem"]["sources"]["splunk"]["share"], cfg["categories"]["siem"]["fresh_days"]) == (tel.CONFIG_VERSION, 40.0, 70.0, 2)


# ── "No EDR reports this host" ───────────────────────────────────────────────────────

EDR_ON = DEF_ON
NO_EDR_ON = tel.validate_config(vc(categories={"edr": {"sources": {"defender": {"items": {
    "detections": {"share": 40}, "agent_health": {"share": 20}, "isolation": {"share": 10}, "no_edr": {"share": 30}}}}}}), FULL)


def _no_edr(asset, conns=EDR_ON, cfg=NO_EDR_ON, ext=False):
    t = tel.asset_telemetry(asset, _idx(connections=conns), cfg, is_external=ext, cat=FULL)
    return t, _factor(t, "edr.defender.no_edr")


def test_no_edr_is_off_by_default_and_changes_nothing():
    assert CAT["edr"]["factors"]["no_edr"]["enabled"] is False and FULL_CFG["categories"]["edr"]["sources"]["defender"]["items"]["no_edr"] == {"enabled": False, "share": 0.0}
    t, f = _no_edr(ASSET, cfg=FULL_CFG)
    assert (f["enabled"], f["state"], f["score"]) == (False, "measured", 1.0)
    assert (t["score"], t["known"], t["state"], t["by_category"]["edr"]) == (0.0, False, "not_measured", "not_measured")


def test_no_edr_scores_an_uncovered_internal_host_and_not_a_covered_one():
    t, f = _no_edr(ASSET)
    assert (f["state"], f["score"], f["providers"]) == ("measured", 1.0, ["defender"])
    assert t["score"] == 0.30                     # its 30% share of Defender, the only source measuring the host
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
    t = tel.asset_telemetry(a, _idx(connections=conns), NO_EDR_ON, is_external=ext, cat=FULL)
    rows = [f for f in t["factors"] if f["factor"] == "no_edr"]
    assert all((f["state"], f["score"]) == ("not_measured", None) for f in rows) and t["score"] == 0.0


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


def test_a_stale_saved_key_drops_itself_and_keeps_every_other_share():
    """A connector or template field removed after the admin saved must not reset all their shares."""
    raw = vc(weight=55, categories={
        "edr": {"share": 42, "sources": {
            "defender": {"items": {"detections": {"share": 100}, "defender__gone_field": {"share": 9}}},
            "gone_provider": {"items": {"detections": {"share": 100}}}}},
        "gone_category": {"share": 1}})
    with pytest.raises(ValueError):
        tel.validate_config(raw)                       # the API still rejects it on save
    cfg = tel.validate_config(tel._known_only(raw))   # a stored copy keeps everything else
    assert cfg["weight"] == 55 and cfg["categories"]["edr"]["sources"]["defender"]["share"] == 42
    assert cfg["categories"]["edr"]["sources"]["defender"]["items"] == {"detections": {"enabled": True, "share": 100.0}}


def test_websites_have_their_own_connector_percent():
    """X for websites (external_weight) is separate from X for internal assets; a config saved before it existed keeps
    using its one X for both."""
    rec = {1: [_rec("siem", severity="critical")]}
    t_int = tel.asset_telemetry(ASSET, _idx(rec), CFG, cat=CAT)
    t_ext = {**t_int, "external": True}
    cfg = tel.validate_config(vc(weight=20, external_weight=50), CAT)
    base = {"score": 40.0, "band": {"label": "watch"}, "contributions": {}}
    assert tel.apply_uplift(base, t_int, cfg)["score"] == round(40 + 60 * t_int["score"] * 0.2, 1)
    assert tel.apply_uplift(base, t_ext, cfg)["score"] == round(40 + 60 * t_int["score"] * 0.5, 1)
    assert tel.validate_config(vc(weight=35), CAT)["external_weight"] == 35.0
    assert tel.default_config(CAT)["external_weight"] == tel.default_config(CAT)["weight"]
    with pytest.raises(ValueError):
        tel.validate_config(vc(external_weight=101), CAT)
