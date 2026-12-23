"""Admin-ticked connector fields as Risk Posture factors (risk_posture/custom_fields.py + the telemetry config's
per-connector `items`): validation at the PUT boundary, each rule type's score, "only while connected", the
defaults tick no admin field, and GET /risk-posture/telemetry/fields."""
import os

os.environ.setdefault("SESSION_SECRET", "test-risk-custom-fields")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.connectors.providers  # noqa: F401 - registers every provider
from grc.models import IntegrationConnection, ITAsset, Tenant
from grc.modules.connectors.registry import AssetField, get_provider_meta
from grc.modules.risk_posture import telemetry as tel
from grc.modules.risk_posture.custom_fields import MAX_CUSTOM_FACTORS, rule_score

NOW = datetime(2026, 12, 1, 12, 0, 0)

# The trimmed catalogue (owner rule 2026-12-22) keeps almost no show-only fields, so the rule types are tested on a
# small fake set of unscored fields added to the real SentinelOne / Defender metas.
_FAKE_SHOW_ONLY = {
    "sentinelone": [AssetField("agent_version", "Agent version", "agentVersion"),
                    AssetField("last_scan", "Last full scan", "lastSuccessfulScanDate", "date"),
                    AssetField("cpu_count", "CPUs", "cpuCount", "number")],
    "defender": [AssetField("os_version", "OS version", "osVersion"),
                 AssetField("tags", "Tags", "machineTags", "list"),
                 AssetField("aad_joined", "Entra ID joined", "isAadJoined", "bool")],
}


@pytest.fixture(autouse=True)
def _show_only_fields(monkeypatch):
    for prov, extra in _FAKE_SHOW_ONLY.items():
        meta = get_provider_meta(prov)
        monkeypatch.setattr(meta, "asset_fields", list(meta.asset_fields) + extra)


def _cfg(fk, rule, share=100, enabled=True, cat="edr"):
    """A config where this one field is the only ticked item of its connector."""
    item = {"enabled": enabled, "share": share, "rule": rule}
    return tel.validate_config({"version": 2, "categories": {cat: {"sources": {fk.split("__")[0]: {"items": {fk: item}}}}}})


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
    e = _cfg(fk, rule)["categories"]["edr"]["sources"][fk.split("__")[0]]["items"][fk]
    assert e["share"] == 100 and e["enabled"] is True
    assert (e["rule"] is None) == (rule is None)


@pytest.mark.parametrize("fk,entry", [
    ("defender__ghost", {"rule": None}),                                # unknown field
    ("crowdstrike__rfm", {"rule": None}),                               # another connector's field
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
    ("defender__aad_joined", {"share": 101}),
    ("defender__aad_joined", {"share": -1}),
    ("defender__aad_joined", {"enabled": "yes"}),
    ("defender__aad_joined", {"colour": "red"}),
    ("defender__aad_joined", {"weight": 20}),                           # the old per-field weight is gone
    ("defender__aad_joined", "on"),
])
def test_bad_custom_factors_are_rejected(fk, entry):
    with pytest.raises(ValueError):
        tel.validate_config({"version": 2, "categories": {"edr": {"sources": {"defender": {"items": {fk: entry}}}}}})


def test_a_field_must_sit_in_its_own_category_and_the_count_is_capped(monkeypatch):
    with pytest.raises(ValueError):
        tel.validate_config({"version": 2, "categories": {"siem": {"sources": {"defender": {"items": {"defender__aad_joined": {}}}}}}})
    with pytest.raises(ValueError):
        tel.validate_config({"version": 2, "categories": {"edr": {"sources": {"defender": {"items": []}}}}})
    with pytest.raises(ValueError):
        tel.validate_config({"version": 2, "categories": {"edr": {"sources": {"ghost": {"items": {}}}}}})
    import grc.modules.risk_posture.telemetry as t
    monkeypatch.setattr(t, "MAX_CUSTOM_FACTORS", 1)
    with pytest.raises(ValueError):
        t.validate_config({"version": 2, "categories": {"edr": {"sources": {"defender": {"items": {
            "defender__aad_joined": {"share": 50}, "defender__tags": {"share": 50}}}}}}})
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
    return next((f for f in t["factors"] if f["factor"] == fk), None)


def test_a_ticked_field_scores_like_a_field_factor():
    cfg = _cfg("sentinelone__cpu_count", {"above": 8})
    t = tel.asset_telemetry(_asset({"cpu_count": 16}), _idx(), cfg)
    r = _row(t, "sentinelone__cpu_count")
    assert (r["state"], r["score"], r["value"], r["share"], r["providers"], r["provider_labels"]) == ("measured", 1.0, "16", 100.0, ["sentinelone"], ["SentinelOne"])
    assert r["label"] == "SentinelOne: CPUs — risky above 8" and r["rule"] == "risky above 8"
    # the only ticked item of SentinelOne, the only type measuring the host: connector score 1.0
    assert t["score"] == 1.0 and t["known"]
    assert tel.asset_telemetry(_asset({"cpu_count": 4}), _idx(), cfg)["score"] == 0.0
    half = tel.validate_config({"version": 2, "categories": {"edr": {"sources": {"sentinelone": {"items": {
        "sentinelone__cpu_count": {"share": 40, "rule": {"above": 8}}, "sentinelone__infected": {"share": 60}}}}}}})
    assert tel.asset_telemetry(_asset({"cpu_count": 16, "infected": False}), _idx(), half)["score"] == 0.4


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


def test_the_defaults_tick_no_admin_field():
    cat = tel.catalog()
    cfg = tel.default_config(cat)
    assert not any("rule" in e for c in cfg["categories"].values() for sv in c["sources"].values() for e in sv["items"].values())
    for a in [_asset({"cpu_count": 16, "active_threats": 3, "mitigation_mode": "detect"}),
              _asset({"risk_score": "High", "aad_joined": False}, provider="defender"), _asset({})]:
        rows = tel.asset_telemetry(a, _idx(("sentinelone", "defender")), cfg, cat=cat)["factors"]
        assert not any(f["factor"] in ("sentinelone__cpu_count", "defender__aad_joined") for f in rows)


def test_an_old_ticked_field_keeps_its_rule_after_conversion():
    old = {"categories": {"edr": {"custom_factors": {"sentinelone__cpu_count": {"enabled": True, "weight": 50, "rule": {"above": 8}}}}}}
    cfg = tel.validate_config(old)
    e = cfg["categories"]["edr"]["sources"]["sentinelone"]["items"]["sentinelone__cpu_count"]
    assert e["enabled"] and e["rule"] == {"above": 8} and 0 < e["share"] < 100
    assert _row(tel.asset_telemetry(_asset({"cpu_count": 16}), _idx(), cfg), "sentinelone__cpu_count")["score"] == 1.0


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
    assert by_key["cpu_count"]["builtin_rule"] is False and by_key["active_threats"]["builtin_rule"] is True
    assert by_key["active_threats"]["factor"] == "sentinelone__active_threats" and by_key["active_threats"]["rule_words"]
    assert by_key["cpu_count"]["seen_values"] == [] and by_key["cpu_count"]["type"] == "number"
    assert set(by_key["cpu_count"]) == {"key", "label", "type", "builtin_rule", "factor", "rule_words", "weight", "seen_values", "assets_with_value", "example_asset"}
    assert by_key["operational_state"]["example_asset"]["id"] and p["example_assets"] and {"id", "name"} == set(p["example_assets"][0])
    other = tr.get_fields(db, SimpleNamespace(id=2, tenant=2))
    assert [x["provider"] for x in other["providers"]] == ["defender"]
    assert all(not f["seen_values"] for f in other["providers"][0]["fields"])       # tenant 2 has no defender assets
