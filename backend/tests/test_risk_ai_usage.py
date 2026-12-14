"""AI usage as connector data (risk_posture/ai_usage.py + telemetry "ai_usage"): the per-PC readings from the AI keys,
AI observability and AI gateway tables, the PC's connector score, and option A (owner 2026-12-14): while AI usage
counts, AI-made vulnerability findings (source "*:ai") leave the vuln dimension. sqlite, no network."""
from datetime import date
from types import SimpleNamespace

from grc.modules.ai_observability.models import AiObsNetUsage, AiObsRuleHit
from grc.modules.risk_posture import ai_usage, telemetry as tel
from tests.test_ai_obs_pcs import AGO, db  # noqa: F401 - the AI evidence fixture (PC-ALICE 10, PC-BOB 11, PC-IDLE 12)


def _more(db):
    db.add_all([
        # hits that must not count: on a suggested host, retired; one counted through its source's host only
        AiObsRuleHit(tenant_id=1, rule="risky_tool", severity="high", source_id=1, host_asset_id=10, host_unconfirmed=True, created_at=AGO),
        AiObsRuleHit(tenant_id=1, rule="unscanned", severity="low", source_id=2, host_asset_id=10, retired=True, created_at=AGO),
        AiObsRuleHit(tenant_id=1, rule="ai_service", severity="medium", source_id=2, subject="DeepSeek", created_at=AGO),
        # a script on PC-IDLE calling OpenAI directly (the tenant has an OpenAI connection): around the gateway
        AiObsNetUsage(tenant_id=1, host_asset_id=12, day=date.today(), service="openai", user_name="", process="python.exe",
                      match="dns", origin="agent", first_seen=AGO, last_seen=AGO, minutes=3, connections=4),
    ])
    db.commit()


def test_reads_each_pcs_ai_evidence(db):
    _more(db)
    got = ai_usage.read(db, 1)
    alice = got[10]
    assert alice["keys"][0] == 1.0                      # the bank's own key sits on the PC (the gone one does not count)
    assert alice["data_leak"][0] == 1.0                 # a secret sent in a prompt (the superseded hit is skipped)
    assert alice["gateway_blocks"][0] == 0.5
    assert alice["unapproved_service"][:2] == (0.6, "DeepSeek")   # host found through the hit's source
    assert "risky_tool" not in alice and "unscanned" not in alice # unconfirmed host / retired: not counted
    assert 11 not in got                                # browser traffic is not "around the gateway"
    assert got[12] == {"gateway_bypass": got[12]["gateway_bypass"]} and got[12]["gateway_bypass"][0] == 0.7
    assert 20 not in got                                # the other bank's PC
    assert ai_usage.has_data(db, 1, got) and not ai_usage.has_data(db, 1, {})


def test_a_pc_gets_its_ai_usage_score_and_a_website_never_does():
    cat = tel.catalog()
    cfg = tel.default_config(cat)
    pc = SimpleNamespace(id=10, name="pc", platform_properties={"ai_rollup": {"factor_scores": {"approval": 1.0, "exposure": 0.0}}})
    index = {"now": tel.datetime.utcnow(), "by_asset": {}, "ai": {10: {"keys": (0.8, "openai key not registered in CAIVA", None)}}}
    t = tel.asset_telemetry(pc, index, cfg, cat=cat)
    rows = {f["factor"]: f for f in t["factors"] if f["category"] == "ai_usage"}
    assert {k for k, r in rows.items() if r["state"] == "measured"} == {"approval", "exposure", "keys"}
    items = cfg["categories"]["ai_usage"]["sources"]["caiva_ai"]["items"]
    assert t["score"] == round((items["approval"]["share"] * 1.0 + items["keys"]["share"] * 0.8) / 100, 4)
    site = tel.asset_telemetry(pc, index, cfg, is_external=True, cat=cat)
    assert site["score"] == 0 and site["by_category"]["ai_usage"] == "not_measured"


def test_ai_findings_leave_the_vuln_measure_only_while_ai_usage_counts():
    cfg = tel.default_config()
    assert tel.ai_counts(cfg)
    # AI governance has its own bar: switching connector data off or to 0 does not touch it
    assert tel.ai_counts({**cfg, "enabled": False}) and tel.ai_counts({**cfg, "weight": 0}) and not tel.ai_counts({**cfg, "ai_weight": 0})
    src = cfg["categories"]["ai_usage"]["sources"]["caiva_ai"]
    off = {**cfg, "categories": {**cfg["categories"], "ai_usage": {"fresh_days": 30, "sources": {"caiva_ai": {
        **src, "items": {k: {**e, "enabled": False} for k, e in src["items"].items()}}}}}}
    assert not tel.ai_counts(off)
    assert tel.ai_counts({**cfg, "categories": {}})     # never saved: the default counts


def test_vuln_measure_skips_ai_findings_only_while_ai_usage_counts(monkeypatch):
    from grc.modules.risk_posture import service
    ai, gw, scan = SimpleNamespace(source="agent:ai"), SimpleNamespace(source="gateway:ai"), SimpleNamespace(source="nessus")
    kept = [SimpleNamespace(source=s) for s in ("identity:ai", "repo:ai", "cloud:ai", "eval:ai")]   # no AI usage check covers them
    cfg = tel.default_config()
    monkeypatch.setattr(tel, "resolve_config", lambda db, tid: cfg)
    assert service._counted_links(None, 1, [ai, gw, scan, *kept]) == [scan, *kept]
    cfg = {**cfg, "ai_weight": 0}
    assert service._counted_links(None, 1, [ai, scan]) == [ai, scan]


def test_ai_governance_and_connector_data_each_count_by_their_own_bar():
    """final = main + (100 - main) x (C x connector + A x AI) / (M + C + A), only blocks with data on the asset."""
    cat = tel.catalog()
    cfg = tel.validate_config({"version": 2, "internal_weight": 60, "weight": 20, "ai_weight": 20}, cat, check_sums=False)
    from tests.test_risk_telemetry import _idx, _rec
    pc = SimpleNamespace(id=10, name="pc", platform_properties={"ai_rollup": {"factor_scores": {"approval": 1.0}}})
    index = _idx({10: [_rec("siem", id="E1", severity="critical"), _rec("siem", id="E2", severity="critical")]}, ai={})
    t = tel.asset_telemetry(pc, index, cfg, cat=cat)
    ai = cfg["categories"]["ai_usage"]["sources"]["caiva_ai"]["items"]["approval"]["share"] / 100
    assert (t["connector_score"], t["ai_score"]) == (1.0, round(ai, 4))
    assert t["rate"] == round((20 * 1.0 + 20 * ai) / 100, 4)
    assert abs(sum(f["telemetry_points"] for f in t["factors"]) - t["rate"] * 100) < 0.05
    out = tel.apply_uplift({"score": 50.0, "contributions": {}}, t, cfg)
    assert out["score"] == round(50 + 50 * t["rate"], 1)
    # AI only (no connector data on the asset): the connector bar leaves the divisor, AI gets 20 / (60 + 20)
    only_ai = tel.asset_telemetry(pc, {**index, "by_asset": {}}, cfg, cat=cat)
    assert only_ai["rate"] == round(20 * ai / 80, 4)
    # AI bar 0: AI governance adds nothing
    assert tel.asset_telemetry(pc, {**index, "by_asset": {}}, {**cfg, "ai_weight": 0}, cat=cat)["rate"] == 0
