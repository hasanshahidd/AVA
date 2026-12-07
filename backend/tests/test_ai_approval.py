"""AI approval (F7): lookup order, retroactive refresh of hosts and tracked children, audit, validation."""
import pytest

from grc.models import AuditLog, ITAsset
from grc.modules.ai_inventory.approval import approval_for, set_approval
from grc.modules.ai_inventory.models import AiApproval
from grc.modules.ai_inventory.service import ingest_ai_items
from tests.ai_inventory_db import host, make_db, stub_pentest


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
        ingest_ai_items(db, h, [{"key": "cursor", "user": "alice"}], "agent")
    assert _item(a)["approval"] == {"status": "unreviewed", "conditions": None}
    assert _item(a)["factor_scores"]["approval"] == 0.6
    out = set_approval(db, 1, 7, "cursor", "approved_with_conditions", "Business plan only, no client code")
    assert out["hosts_refreshed"] == 2 and out["scope"] == "estate"
    for h in (a, b):
        db.refresh(h)
        assert _item(h)["approval"] == {"status": "approved_with_conditions", "conditions": "Business plan only, no client code"}
        assert _item(h)["factor_scores"]["approval"] == 0.3
    log = db.query(AuditLog).filter(AuditLog.action == "ai_inventory.approval_set").one()
    assert log.user_id == 7 and log.resource_type == "ai_approval"
    # a host override wins and only touches that host
    set_approval(db, 1, 7, "cursor", "rejected", asset_id=b.id)
    db.refresh(a), db.refresh(b)
    assert _item(a)["approval"]["status"] == "approved_with_conditions" and _item(b)["approval"]["status"] == "rejected"
    assert _item(b)["factor_scores"]["approval"] == 1.0


def test_one_row_per_key_and_scope(db):
    set_approval(db, 1, 1, "ollama", "approved")
    set_approval(db, 1, 1, "ollama", "rejected")
    assert db.query(AiApproval).filter(AiApproval.catalogue_key == "ollama").count() == 1


def test_tracked_child_id_resolves_to_its_host_and_child_is_refreshed(db):
    a = host(db)
    child = ITAsset(tenant_id=1, name="Ollama @ ws01", asset_type="application", parent_asset_id=a.id, os_normalized="ollama")
    db.add(child)
    db.commit()
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent")
    out = set_approval(db, 1, 3, "ollama", "rejected", asset_id=child.id)
    assert out["asset_id"] == a.id
    db.refresh(child)
    assert child.platform_properties["ai"]["approval"]["status"] == "rejected"


@pytest.mark.parametrize("key,status,cond", [("nope", "approved", None), ("ollama", "maybe", None),
                                             ("ollama", "approved_with_conditions", "  ")])
def test_validation(db, key, status, cond):
    with pytest.raises(ValueError):
        set_approval(db, 1, 1, key, status, cond)


def test_unknown_asset_is_refused(db):
    with pytest.raises(ValueError):
        set_approval(db, 1, 1, "ollama", "approved", asset_id=999)
