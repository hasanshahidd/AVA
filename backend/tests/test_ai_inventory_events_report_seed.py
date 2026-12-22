"""AI Discovery F11/F12 (build B3): workflow events + ai_inventory.set_status action, the ai_inventory
report dataset, and the Help Desk "Request an AI tool" seed. On sqlite; the ai_inventory service (B1) is faked."""
import os
import sys
import types
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "test-ai-inventory-b3")

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.workflows  # noqa: F401  (registers triggers/actions/templates)
from grc.models import (HDApprovalChain, HDCustomField, HDIncidentCategory, HDRequestItem, HDRoleMap, HDServiceCategory, HDTicket,
                        ITAsset, ReportDefinition)
from grc.modules.workflows import actions as A
from grc.modules.workflows import engine as E
from grc.modules.workflows.models import WfWorkflow
from grc.modules.workflows.triggers import EVENT_NAMES, TRIGGERS
from grc.routers import reporting_router as rr

T = 1


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[m.__table__ for m in (
        ITAsset, HDServiceCategory, HDRequestItem, HDCustomField, HDApprovalChain, HDTicket, HDRoleMap, WfWorkflow,
        ReportDefinition, HDIncidentCategory)])
    s = sessionmaker(bind=eng, autoflush=False)()
    yield s
    s.close()


# ── events ────────────────────────────────────────────────────────────────

def test_ai_events_are_triggers_and_carry_no_contents():
    by = {t["event"]: t for t in TRIGGERS}
    for ev in ("ai.tool_detected", "ai.runtime_exposed", "ai.model_added"):
        assert ev in EVENT_NAMES and by[ev]["module"] == "AI Inventory"
        assert {"host_name", "user", "key", "name", "category", "version", "exposed", "port"} <= set(by[ev]["fields"])
        assert not {"models", "mcp_servers", "config", "env", "prompt"} & set(by[ev]["fields"])


# ── action ────────────────────────────────────────────────────────────────

@pytest.fixture()
def approvals(monkeypatch):
    """A stand-in for B1's grc.modules.ai_inventory.approval.set_approval."""
    calls = []
    mod = types.ModuleType("grc.modules.ai_inventory.approval")

    def set_approval(db, tenant_id, user_id, catalogue_key, status, conditions=None, asset_id=None):
        if catalogue_key == "nope":
            raise ValueError("Unknown AI catalogue key 'nope'")
        calls.append((tenant_id, user_id, catalogue_key, status, conditions, asset_id))

    mod.set_approval = set_approval
    monkeypatch.setitem(sys.modules, "grc.modules.ai_inventory.approval", mod)
    return calls


def _ctx():
    return A.ActionContext(db=None, tenant_id=T, run_id=1, workflow_name="wf")


def test_set_status_calls_set_approval(approvals):
    fn = A.ACTIONS["ai_inventory.set_status"]["fn"]
    out = fn(_ctx(), {"catalogue_key": " Ollama ", "status": "approved_with_conditions", "conditions": "loopback only"})
    assert out == {"ok": True, "catalogue_key": "ollama", "status": "approved_with_conditions", "matched": True}
    assert approvals == [(T, None, "ollama", "approved_with_conditions", "loopback only", None)]
    fn(_ctx(), {"catalogue_key": "cursor", "status": "rejected", "conditions": "ignored"})
    assert approvals[-1] == (T, None, "cursor", "rejected", "ignored", None)


@pytest.mark.parametrize("params, msg", [
    ({"catalogue_key": "ollama", "status": "maybe"}, "Unknown AI approval status"),
    ({"catalogue_key": "ollama", "status": "approved_with_conditions"}, "Give the conditions"),
    ({"catalogue_key": "cursor", "status": "rejected"}, "Give the reason"),
    ({"status": "approved"}, "catalogue key or the request ticket"),
    ({"catalogue_key": "ollama"}, "Missing required"),
    ({"catalogue_key": "nope", "status": "approved"}, "Unknown AI catalogue key"),
])
def test_set_status_rejects_bad_input(approvals, params, msg):
    with pytest.raises(A.ActionError, match=msg):
        A.ACTIONS["ai_inventory.set_status"]["fn"](_ctx(), params)
    assert approvals == []


# ── action from a "Request an AI tool" ticket ─────────────────────────────

@pytest.fixture()
def catalogue(monkeypatch):
    """A stand-in for B1's grc.modules.ai_inventory.catalogue."""
    import grc.modules.ai_inventory as pkg
    mod = types.ModuleType("grc.modules.ai_inventory.catalogue")
    mod.entry = lambda key: {"key": key} if str(key).lower() in ("ollama", "cursor") else None
    mod.match_software = lambda name, publisher=None: "ollama" if "ollama" in name.lower() else None
    monkeypatch.setitem(sys.modules, "grc.modules.ai_inventory.catalogue", mod)
    monkeypatch.setattr(pkg, "catalogue", mod, raising=False)


@pytest.fixture()
def notes(monkeypatch):
    calls = []

    def reply(db, tenant_id, ticket_id, body, sender=None):
        calls.append((tenant_id, ticket_id, body))
        return {"ok": True}

    monkeypatch.setattr(A, "_hd", lambda: SimpleNamespace(reply=reply))
    return calls


def _ticket(db, answer, code=None):
    from grc.modules.ai_inventory.seed import ITEM_CODE, TOOL_QUESTION, seed_ai_request
    seed_ai_request(db, T)
    ri = db.query(HDRequestItem).filter_by(tenant_id=T, code=code or ITEM_CODE).first()
    if ri is None:  # some other catalogue item
        ri = HDRequestItem(tenant_id=T, code=code, name="Laptop", category_id=None, enabled=True)
        db.add(ri)
        db.flush()
    q = db.query(HDCustomField).filter_by(request_item_id=ri.id, label=TOOL_QUESTION).first()
    t = HDTicket(tenant_id=T, subject="Request", request_item_id=ri.id,
                 custom_fields=json.dumps({str(q.id): answer}) if q else None)
    db.add(t)
    db.commit()
    return t.id


def _run(db, params):
    return A.ACTIONS["ai_inventory.set_status"]["fn"](
        A.ActionContext(db=db, tenant_id=T, run_id=1, workflow_name="wf"), params)


@pytest.mark.parametrize("answer, decision", [("Ollama for Windows", "approved"), ("ollama", "rejected"),
                                              ("Cursor", "approved")])
def test_ticket_answer_is_matched_and_recorded(db, approvals, catalogue, notes, answer, decision):
    tid = _ticket(db, answer)
    out = _run(db, {"ticket_id": str(tid), "status": decision})
    key = "cursor" if answer == "Cursor" else "ollama"  # a catalogue key is used as is, free text is matched
    assert out == {"ok": True, "catalogue_key": key, "status": decision, "matched": True}
    reason = f"Turned down on Help Desk request #{tid}" if decision == "rejected" else None   # the ticket is the reason
    assert approvals == [(T, None, key, decision, reason, None)] and notes == []


@pytest.mark.parametrize("answer", ["Some Unknown AI", ""])
def test_unmatched_ticket_answer_changes_nothing_and_notes_the_ticket(db, approvals, catalogue, notes, answer):
    tid = _ticket(db, answer)
    out = _run(db, {"ticket_id": tid, "status": "approved"})
    assert out == {"ok": True, "catalogue_key": None, "status": "approved", "matched": False}
    assert approvals == []
    (tenant, ticket, body), = notes
    assert tenant == T and ticket == str(tid) and body["internal"] is True and "could not be matched" in body["content"]


def test_other_tickets_are_left_alone(db, approvals, catalogue, notes):
    tid = _ticket(db, "Ollama", code="REQ-00-00")
    assert _run(db, {"ticket_id": tid, "status": "approved"})["matched"] is False
    assert approvals == [] and notes == []
    with pytest.raises(A.ActionError, match="not found"):
        _run(db, {"ticket_id": 999, "status": "approved"})


# ── report dataset ────────────────────────────────────────────────────────

def test_ai_dataset_registered_on_real_host_columns():
    spec = rr.SERVER_DATASETS["ai_inventory"]
    cols = set(ITAsset.__table__.columns.keys())
    assert "ai_inventory" in rr.AVA_DATASET_ALLOWLIST and rr.DATASET_LABELS["ai_inventory"]
    assert set(spec.sortable) <= cols and set(spec.filterable) <= cols and set(spec.search) <= cols
    assert spec.default_order[0] in cols
    assert not set(spec.fields) & cols  # derived keys never shadow a host column in a grouped breakdown
    assert set(spec.labels) == set(spec.fields)


def _host(id_, name, items):
    return SimpleNamespace(id=id_, host_name=name, name=name, platform_properties={"ai_items": items})


def test_ai_rows_one_per_item_names_only():
    hosts = [
        _host(2, "web01", [{"key": "ollama", "name": "Ollama", "category": "local_model_server", "version": "0.5.7",
                            "running": True, "exposed": True, "listen": [{"port": 11434, "bind": "0.0.0.0"}],
                            "models": [{"name": "llama3:8b", "size_bytes": 1}], "approval": {"status": "rejected"},
                            "sources": {"agent": {"first_seen": "2026-12-01T00:00:00", "last_seen": "2026-12-06T00:00:00"},
                                        "probe": {"first_seen": "2026-12-03T00:00:00", "last_seen": "2026-12-07T00:00:00"}},
                            "status": "present", "tracked_asset_id": 9}]),
        _host(1, "alice-pc", [{"key": "cursor", "name": "Cursor", "users": ["alice", "bob"], "status": "removed"},
                              "junk"]),
    ]
    rows = rr._ai_rows(None, hosts)
    assert [r["tool"] for r in rows] == ["Cursor", "Ollama"]  # by host, then tool
    cur, oll = rows
    assert cur["id"] == "1:cursor" and cur["users"] == "alice, bob" and oll["users"] is None and cur["approval"] == "Unreviewed" and cur["ai_status"] == "No longer seen"
    assert oll["ports"] == "0.0.0.0:11434" and oll["exposed"] == "Yes" and oll["models"] == 1
    assert oll["approval"] == "Rejected" and oll["tracked_asset_id"] == 9 and oll["sources"] == "agent, probe"
    assert oll["first_seen"] == "2026-12-01T00:00:00" and oll["last_seen"] == "2026-12-07T00:00:00"
    assert set(oll) >= set(rr.SERVER_DATASETS["ai_inventory"].fields)


def test_ai_usage_exposure_lists_exposed_or_unreviewed_last_seen_first():
    spec = rr.SERVER_DATASETS["ai_usage_exposure"]
    assert "ai_usage_exposure" in rr.AVA_DATASET_ALLOWLIST and rr.DATASET_LABELS["ai_usage_exposure"]
    assert spec.fields == rr.SERVER_DATASETS["ai_inventory"].fields
    hosts = [_host(1, "pc", [
        {"key": "a", "name": "A", "exposed": True, "approval": "approved", "last_seen": "2026-12-01T00:00:00"},
        {"key": "b", "name": "B", "approval": {"status": "approved"}, "last_seen": "2026-12-07T00:00:00"},
        {"key": "c", "name": "C", "last_seen": "2026-12-05T00:00:00"},  # never reviewed
        {"key": "d", "name": "D", "approval": "unreviewed"},
    ])]
    assert [r["tool"] for r in spec.summary_builder(None, hosts)] == ["C", "A", "D"]


@pytest.mark.parametrize("ds", ["ai_inventory", "ai_usage_exposure"])
def test_ai_default_scope_keeps_only_hosts_with_ai_items(db, ds):
    db.add_all([ITAsset(tenant_id=T, name="web01", asset_type="server", platform_properties={"ai_items": [{"key": "ollama"}]}),
                ITAsset(tenant_id=T, name="db01", asset_type="server", platform_properties={"os": {}}),
                ITAsset(tenant_id=T, name="pc01", asset_type="workstation")])
    db.commit()
    q = rr._default_scope(db.query(ITAsset), ITAsset, SimpleNamespace(dataset=ds, filters=[]))
    assert [a.name for a in q.all()] == ["web01"]


# ── Help Desk seed ────────────────────────────────────────────────────────

def test_seed_is_idempotent_and_keeps_admin_edits(db):
    from grc.modules.ai_inventory.seed import CATEGORY, ITEM_CODE, SECURITY_ROLE, seed_ai_request
    first = seed_ai_request(db, T)
    assert first["item_created"] and first["chain_created"] and first["workflow_created"] and first["report_created"]
    from grc.modules.ai_inventory.seed import REPORT_SLUG, WF_SYSTEM_KEY
    wf = db.query(WfWorkflow).filter_by(tenant_id=T, system_key=WF_SYSTEM_KEY).one()
    fields = {c: getattr(wf, c) for c in ("trigger_type", "trigger_event", "trigger_filter", "graph", "timezone",
                                          "business_hours", "schedule_cron")}
    assert wf.enabled and wf.trigger_event == "ticket.approval_decided" and E.validate(fields) == []
    rep = db.query(ReportDefinition).filter_by(slug=REPORT_SLUG).one()
    assert rep.is_shared and rep.dataset == "ai_usage_exposure" and rep.created_by is None
    assert rep.spec["columns"] == rr.SERVER_DATASETS["ai_usage_exposure"].fields
    ri = db.query(HDRequestItem).filter_by(tenant_id=T, code=ITEM_CODE).one()
    assert ri.approval_required and ri.approver_role == SECURITY_ROLE and ri.category.name == CATEGORY
    labels = [f.label for f in db.query(HDCustomField).filter_by(request_item_id=ri.id).order_by(HDCustomField.sort_order)]
    assert labels == ["Tool name", "Vendor", "Purpose", "Data classes it will handle", "Users or team"]
    chain = db.query(HDApprovalChain).filter_by(tenant_id=T).one()
    assert chain.process == "service_request" and chain.request_category == CATEGORY
    assert chain.stages == [{"role_codes": [SECURITY_ROLE], "users": [], "quorum": 1}]

    db.query(HDCustomField).filter_by(label="Vendor").delete()  # an admin removed a question
    db.commit()
    again = seed_ai_request(db, T)
    assert not any(again[k] for k in ("item_created", "chain_created", "workflow_created", "report_created"))
    assert db.query(WfWorkflow).count() == 2 and db.query(ReportDefinition).count() == 1  # tool + use-case
    assert db.query(HDServiceCategory).filter_by(tenant_id=T, name=CATEGORY).count() == 1
    assert db.query(HDRequestItem).filter_by(tenant_id=T, code=ITEM_CODE).count() == 1
    assert db.query(HDCustomField).filter_by(request_item_id=ri.id).count() == 4
    assert seed_ai_request(db, 2)["item_created"]  # per tenant
