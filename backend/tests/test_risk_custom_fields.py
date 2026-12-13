"""Admin-ticked connector fields as Risk Posture factors (risk_posture/custom_fields.py + the telemetry config's
`custom_factors`): validation at the PUT boundary, each rule type's score, "only while connected", the defaults
leave every score as it was, and GET /risk-posture/telemetry/fields."""
import os

os.environ.setdefault("SESSION_SECRET", "test-risk-custom-fields")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.connectors.providers  # noqa: F401 - registers every provider
from grc.models import IntegrationConnection, ITAsset, Tenant
from grc.modules.risk_posture import telemetry as tel
from grc.modules.risk_posture.custom_fields import MAX_CUSTOM_FACTORS, rule_score

NOW = datetime(2026, 12, 1, 12, 0, 0)


def _cfg(fk, rule, weight=50, enabled=True, cat="edr"):
    return tel.validate_config({"categories": {cat: {"custom_factors": {fk: {"enabled": enabled, "weight": weight, "rule": rule}}}}})


# ── validation (PUT /config is admin input: a trust boundary) ───────────────────────

@pytest.mark.parametrize("fk,rule", [
    ("defender__aad_joined", {"when": False}),
    ("sentinelone__operational_state", {"values": ["Disk Encrypted", "auto_fully_disabled"]}),
    ("sentinelone__operational_state", {"values": ["na"], "mode": "not_in"}),
    ("sentinelone__agent_version", {"empty": True}),
    ("sentinelone__cpu_count", {"above": 64}),
    ("sentinelone__cpu_count", {"below": 2}),
    ("sentinelone__last_scan", {"older_than_days": 30}),
    ("sentinelone__last_scan", {"past": True}),
    ("defender__tags", {"empty": True}),
    ("defender__risk_score", {"values": ["high"]}),   # a field with a built-in rule may carry the admin's own one too
    ("defender__os_version", None),                   # ticked, no rule yet
])
def test_each_rule_type_is_accepted(fk, rule):
    e = _cfg(fk, rule)["categories"]["edr"]["custom_factors"][fk]
    assert e["weight"] == 50 and e["enabled"] is True and e["provider"] == fk.split("__")[0]
    assert (e["rule"] is None) == (rule is None)


@pytest.mark.parametrize("fk,entry", [
    ("ghost__x", {"rule": None}),                                       # unknown provider
    ("defender__ghost", {"rule": None}),                                # unknown field
    ("defender__aad_joined", {"rule": {"above": 3}}),                   # wrong rule for a bool
    ("defender__aad_joined", {"rule": {"when": "yes"}}),
    ("sentinelone__cpu_count", {"rule": {"values": ["1"]}}),            # wrong rule for a number
    ("sentinelone__cpu_count", {"rule": {"above": "9"}}),
    ("sentinelone__cpu_count", {"rule": {"above": 1, "below": 9}}),     # one rule only
    ("sentinelone__last_scan", {"rule": {"older_than_days": 0}}),
    ("sentinelone__last_scan", {"rule": {"past": False}}),
    ("defender__tags", {"rule": {"values": ["a"]}}),
    ("sentinelone__operational_state", {"rule": {"values": "a"}}),
    ("sentinelone__operational_state", {"rule": {"values": ["a"], "mode": "maybe"}}),
    ("sentinelone__operational_state", {"rule": {"values": ["x"] * 51}}),
    ("defender__aad_joined", {"weight": 101}),
    ("defender__aad_joined", {"weight": -1}),
    ("defender__aad_joined", {"enabled": "yes"}),
    ("defender__aad_joined", {"colour": "red"}),
    ("defender__aad_joined", {"provider": "crowdstrike"}),
    ("defender__aad_joined", "on"),
])
def test_bad_custom_factors_are_rejected(fk, entry):
    with pytest.raises(ValueError):
        tel.validate_config({"categories": {"edr": {"custom_factors": {fk: entry}}}})


def test_a_field_must_sit_in_its_own_category_and_the_count_is_capped(monkeypatch):
    with pytest.raises(ValueError):
        tel.validate_config({"categories": {"siem": {"custom_factors": {"defender__aad_joined": {}}}}})
    with pytest.raises(ValueError):
        tel.validate_config({"categories": {"edr": {"custom_factors": []}}})
    import grc.modules.risk_posture.telemetry as t
    monkeypatch.setattr(t, "MAX_CUSTOM_FACTORS", 1)
    with pytest.raises(ValueError):
        t.validate_config({"categories": {"edr": {"custom_factors": {"defender__aad_joined": {}, "defender__tags": {}}}}})
    assert MAX_CUSTOM_FACTORS >= 100


def test_a_validated_config_validates_again_unchanged():
    cfg = _cfg("sentinelone__cpu_count", {"above": 8})
    assert tel.validate_config(cfg) == cfg


# ── rule scores ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rule,value,risk", [
    ({"when": False}, False, 1.0), ({"when": False}, "true", 0.0), ({"when": True}, "maybe", None), ({"when": True}, None, None),
    ({"values": ["High", "x"], "mode": "in"}, "high", 1.0), ({"values": ["High"], "mode": "in"}, "low", 0.0),
    ({"values": ["approved"], "mode": "not_in"}, "pending", 1.0), ({"values": ["approved"], "mode": "not_in"}, "APPROVED", 0.0),
    ({"values": ["a"], "mode": "in"}, None, None),
    ({"empty": True}, None, 1.0), ({"empty": True}, [], 1.0), ({"empty": True}, "", 1.0), ({"empty": True}, ["x"], 0.0),
    ({"above": 5}, 6, 1.0), ({"above": 5}, "5", 0.0), ({"below": 2}, "1%", 1.0), ({"below": 2}, "n/a", None),
    ({"older_than_days": 30}, (NOW - timedelta(days=31)).isoformat(), 1.0), ({"older_than_days": 30}, (NOW - timedelta(days=2)).isoformat() + "Z", 0.0),
    ({"past": True}, "2026-11-30", 1.0), ({"past": True}, "2027-01-01T00:00:00+00:00", 0.0), ({"past": True}, "soon", None),
    (None, "anything", None),
])
def test_rule_scores(rule, value, risk):
    assert rule_score(rule, value, NOW) == risk


# ── scoring on an asset ──────────────────────────────────────────────────────────

def _asset(data, provider="sentinelone", seen=NOW):
    return SimpleNamespace(id=7, name="ws", platform_properties={f"connector_{provider}": {
        "provider": provider, "last_seen": seen.isoformat(), "data": data}})


def _idx(connected=("sentinelone",)):
    return {"now": NOW, "records": [], "by_asset": {}, "cmdb_synced_at": None, "cmdb_providers": [],
            "connections": [{"provider": p, "is_active": True, "status": "connected"} for p in connected]}


def _row(t, fk):
    return next((f for f in t["factors"] if f["factor"] == "custom:" + fk), None)


def test_a_ticked_field_scores_like_a_field_factor():
    cfg = _cfg("sentinelone__cpu_count", {"above": 8}, weight=50)
    t = tel.asset_telemetry(_asset({"cpu_count": 16}), _idx(), cfg)
    r = _row(t, "sentinelone__cpu_count")
    assert (r["state"], r["score"], r["value"], r["factor_weight"], r["providers"]) == ("measured", 1.0, "16", 50.0, ["sentinelone"])
    assert r["label"] == "SentinelOne: CPUs — risky above 8" and r["rule"] == "risky above 8"
    # edr category weight 30 x factor 50% -> 0.15
    assert t["score"] == 0.15 and t["known"]
    assert tel.asset_telemetry(_asset({"cpu_count": 4}), _idx(), cfg)["score"] == 0.0


def test_switched_off_no_rule_stale_and_disconnected():
    off = tel.asset_telemetry(_asset({"cpu_count": 16}), _idx(), _cfg("sentinelone__cpu_count", {"above": 8}, enabled=False))
    assert off["score"] == 0.0 and _row(off, "sentinelone__cpu_count")["enabled"] is False
    norule = tel.asset_telemetry(_asset({"cpu_count": 16}), _idx(), _cfg("sentinelone__cpu_count", None))
    r = _row(norule, "sentinelone__cpu_count")
    assert norule["score"] == 0.0 and r["state"] == "not_measured" and r["rule"] == "set a rule"
    stale = tel.asset_telemetry(_asset({"cpu_count": 16}, seen=NOW - timedelta(days=60)), _idx(), _cfg("sentinelone__cpu_count", {"above": 8}))
    assert stale["score"] == 0.0 and _row(stale, "sentinelone__cpu_count")["state"] == "stale"
    gone = tel.asset_telemetry(_asset({"cpu_count": 16}), _idx(connected=()), _cfg("sentinelone__cpu_count", {"above": 8}))
    assert gone["score"] == 0.0 and _row(gone, "sentinelone__cpu_count") is None
    elsewhere = tel.asset_telemetry(_asset({"cpu_count": 16}, provider="defender"), _idx(), _cfg("sentinelone__cpu_count", {"above": 8}))
    assert _row(elsewhere, "sentinelone__cpu_count") is None   # the connector does not report this asset


def test_the_defaults_score_every_asset_exactly_as_before():
    cat = tel.catalog()
    before_cfg = tel.default_config(cat)
    for c in before_cfg["categories"].values():
        assert c["custom_factors"] == {}
    assets = [_asset({"cpu_count": 16, "active_threats": 3, "mitigation_mode": "detect"}),
              _asset({"risk_score": "High", "aad_joined": False}, provider="defender"), _asset({})]
    legacy = {**before_cfg, "categories": {k: {kk: vv for kk, vv in v.items() if kk != "custom_factors"}
                                           for k, v in before_cfg["categories"].items()}}
    for a in assets:
        idx = _idx(("sentinelone", "defender"))
        assert tel.asset_telemetry(a, idx, before_cfg, cat=cat) == tel.asset_telemetry(a, idx, legacy, cat=cat)
        assert not any(f["factor"].startswith("custom:") for f in tel.asset_telemetry(a, idx, before_cfg, cat=cat)["factors"])
    # a config stored before custom factors existed still validates, to the same scores
    assert tel.validate_config(legacy) == before_cfg


# ── GET /risk-posture/telemetry/fields ───────────────────────────────────────────

@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[Tenant.__table__, ITAsset.__table__, IntegrationConnection.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add_all([Tenant(id=1, name="A", slug="a"), Tenant(id=2, name="B", slug="b")])
    for tid, state, prov in ((1, "Disk Encrypted", "sentinelone"), (1, "na", "sentinelone"), (2, "SECRET-B", "sentinelone")):
        s.add(ITAsset(tenant_id=tid, name=f"a{tid}{state}", asset_type="infrastructure", platform_properties={
            f"connector_{prov}": {"provider": prov, "data": {"operational_state": state, "cpu_count": 4}}}))
    s.add_all([IntegrationConnection(tenant_id=1, integration_type="sentinelone", category="edr", connection_name="s1",
                                     console_url="https://x", status="connected", is_active=True),
               IntegrationConnection(tenant_id=2, integration_type="defender", category="edr", connection_name="d",
                                     console_url="https://x", status="connected", is_active=True)])
    s.commit()
    yield s
    s.close()


def test_fields_endpoint_shape_and_tenant_scoping(db, monkeypatch):
    from grc.modules.risk_posture import telemetry_router as tr
    monkeypatch.setattr(tr, "get_user_primary_tenant", lambda user, db: user.tenant)
    monkeypatch.setattr(tr, "_owner_scope", lambda db, user, tenant_id: None)
    out = tr.get_fields(db, SimpleNamespace(id=1, tenant=1))
    [p] = out["providers"]
    assert (p["provider"], p["label"], p["category"], p["connected"]) == ("sentinelone", "SentinelOne", "edr", True)
    by_key = {f["key"]: f for f in p["fields"]}
    assert by_key["operational_state"]["seen_values"] == ["Disk Encrypted", "na"]    # tenant 2's value never shows
    assert by_key["operational_state"]["builtin_rule"] is False and by_key["active_threats"]["builtin_rule"] is True
    assert by_key["active_threats"]["factor"] == "sentinelone__active_threats" and by_key["active_threats"]["rule_words"]
    assert by_key["cpu_count"]["seen_values"] == [] and by_key["cpu_count"]["type"] == "number"
    assert set(by_key["cpu_count"]) == {"key", "label", "type", "builtin_rule", "factor", "rule_words", "weight", "seen_values", "assets_with_value"}
    other = tr.get_fields(db, SimpleNamespace(id=2, tenant=2))
    assert [x["provider"] for x in other["providers"]] == ["defender"]
    assert all(not f["seen_values"] for f in other["providers"][0]["fields"])       # tenant 2 has no defender assets
