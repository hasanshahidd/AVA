"""AI approval (F7): lookup order, retroactive refresh of hosts and tracked children, audit, validation."""
import pytest

from grc.models import AuditLog, ITAsset
from grc.modules.ai_inventory.approval import approval_for, set_approval
from grc.modules.ai_inventory.models import AiApproval
from tests.ai_inventory_db import collect, host, make_db, stub_pentest


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def _item(a, key="cursor"):
    return next(i for i in a.platform_properties["ai_items"] if i["key"] == key)


def test_lookup_order_asset_then_estate_then_unreviewed(db):
    assert approval_for(db, 1, "cursor", 5)["status"] == "unreviewed"
    db.add_all([AiApproval(tenant_id=1, catalogue_key="cursor", asset_id=None, status="approved"),
                AiApproval(tenant_id=1, catalogue_key="cursor", asset_id=5, status="rejected"),
                AiApproval(tenant_id=1, catalogue_key="ollama", asset_id=5, status="unreviewed"),
                AiApproval(tenant_id=1, catalogue_key="ollama", asset_id=None, status="approved"),
                AiApproval(tenant_id=2, catalogue_key="chatgpt", asset_id=None, status="approved")])
    db.commit()
    assert approval_for(db, 1, "cursor", 5)["status"] == "rejected"
    est = approval_for(db, 1, "cursor", 6)
    assert (est["status"], est["scope"]) == ("approved", "estate")
    assert approval_for(db, 1, "ollama", 5)["status"] == "approved"     # an explicit "unreviewed" falls through
    assert approval_for(db, 1, "chatgpt", None)["status"] == "unreviewed"   # other tenant's decision


def test_estate_decision_applies_retroactively_and_is_audited(db):
    a, b = host(db, name="ws01"), host(db, name="ws02", host_name="ws02")
    for h in (a, b):
        collect(db, h, [{"key": "cursor", "user": "alice"}], "agent")
    assert _item(a)["approval"] == {"status": "unreviewed", "conditions": None}
    assert _item(a)["factor_scores"]["approval"] == 0.6
    out = set_approval(db, 1, 7, "cursor", "approved_with_conditions", "Business plan only, no client code")
    assert out["hosts_refreshed"] == 2 and out["scope"] == "estate"
    for h in (a, b):
        db.refresh(h)
        assert _item(h)["approval"] == {"status": "approved_with_conditions", "conditions": "Business plan only, no client code"}
        assert _item(h)["factor_scores"]["approval"] == 0.0    # approved with conditions adds nothing to the risk
    log = db.query(AuditLog).filter(AuditLog.action == "ai_inventory.approval_set").one()
    assert log.user_id == 7 and log.resource_type == "ai_approval"
    # a host override wins and only touches that host
    set_approval(db, 1, 7, "cursor", "rejected", "not allowed", asset_id=b.id)
    db.refresh(a), db.refresh(b)
    assert _item(a)["approval"]["status"] == "approved_with_conditions" and _item(b)["approval"]["status"] == "rejected"
    assert _item(b)["factor_scores"]["approval"] == 1.0


def test_one_row_per_key_and_scope(db):
    set_approval(db, 1, 1, "ollama", "approved")
    set_approval(db, 1, 1, "ollama", "rejected", "not allowed")
    assert db.query(AiApproval).filter(AiApproval.catalogue_key == "ollama").count() == 1


def test_tracked_child_id_resolves_to_its_host_and_child_is_refreshed(db):
    a = host(db)
    child = ITAsset(tenant_id=1, name="Ollama @ ws01", asset_type="application", parent_asset_id=a.id, os_normalized="ollama")
    db.add(child)
    db.commit()
    collect(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent")
    out = set_approval(db, 1, 3, "ollama", "rejected", "not allowed", asset_id=child.id)
    assert out["asset_id"] == a.id
    db.refresh(child)
    assert child.platform_properties["ai"]["approval"]["status"] == "rejected"


@pytest.mark.parametrize("key,status,cond", [("nope", "approved", None), ("ollama", "maybe", None),
                                             ("ollama", "approved_with_conditions", "  "),
                                             ("ollama", "rejected", None), ("ollama", "rejected", "  ")])
def test_validation(db, key, status, cond):
    with pytest.raises(ValueError):
        set_approval(db, 1, 1, key, status, cond)


def test_unknown_asset_is_refused(db):
    with pytest.raises(ValueError):
        set_approval(db, 1, 1, "ollama", "approved", asset_id=999)


def test_rejection_reason_reaches_the_finding_the_item_and_risk_posture(db):
    from grc.models import Vulnerability
    from grc.modules.risk_posture.telemetry import _attr_factor
    a = host(db)
    collect(db, a, [{"key": "cursor", "user": "alice"}, {"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent")
    set_approval(db, 1, 7, "ollama", "approved_with_conditions", "Loopback only")
    set_approval(db, 1, 7, "cursor", "rejected", "sends code to an unvetted cloud", asset_id=a.id)
    db.refresh(a)
    assert _item(a)["approval"] == {"status": "rejected", "conditions": "sends code to an unvetted cloud"}
    assert _item(a, "ollama")["factor_scores"]["approval"] == 0.0 and _item(a, "ollama")["factor_notes"] == {}
    roll = a.platform_properties["ai_rollup"]
    assert roll["factor_scores"]["approval"] == 1.0          # a rejected tool still in use always counts
    note = "AI tool rejected: Cursor — reason: sends code to an unvetted cloud"
    assert roll["factor_notes"]["approval"] == note
    score, value, _at, provs = _attr_factor("ai", "approval", a, {}, False)
    assert (score, value, provs) == (1.0, note, ["AI discovery"])
    v = db.query(Vulnerability).filter(Vulnerability.title == "Rejected AI tool: Cursor").one()
    assert v.severity == "medium" and "reason: sends code to an unvetted cloud" in v.description
    assert "Remove Cursor from ws01" in v.recommendation
    # approved (here: with conditions) adds nothing; the factor note goes with the rejection
    set_approval(db, 1, 7, "cursor", "approved_with_conditions", "Business plan only", asset_id=a.id)
    db.refresh(a)
    assert a.platform_properties["ai_rollup"]["factor_scores"]["approval"] == 0.0
    assert a.platform_properties["ai_rollup"]["factor_notes"] == {}


def test_unreviewed_stays_a_partial_score_named_on_risk_posture(db):
    a = host(db)
    collect(db, a, [{"key": "cursor", "user": "alice"}], "agent")
    db.refresh(a)
    roll = a.platform_properties["ai_rollup"]
    assert roll["factor_scores"]["approval"] == 0.6 and roll["factor_notes"]["approval"] == "AI tool not reviewed: Cursor"
