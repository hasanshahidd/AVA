"""F16 AI governance on live modules: the seeded AI request/use-case/incident setup, the 'aitool' answer type,
incident fields scoped to a category, AI criticality assessments written onto the AI item, use cases linked
from approved tickets, provider contracts, and AI tools in global search. sqlite, no app."""
import json
import os
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "throwaway-test-secret")

import pytest
from fastapi import HTTPException

import grc.modules.workflows  # noqa: F401  (registers actions)
from grc.models import (CriticalityAssessmentActivity, CriticalityAssessmentComment, CriticalityAssessmentEvidence,
                        GRCUser, HDApprovalChain, HDCustomField, HDIncidentCategory, HDRequestItem, HDRoleMap,
                        HDServiceCategory, HDTicket, ITAsset, ReportDefinition)
from grc.modules.ai_inventory import catalogue as cat
from grc.modules.ai_inventory import criticality as crit
from grc.modules.ai_inventory import service as svc
from grc.modules.ai_inventory.models import AiCriticalityItem
from grc.modules.ai_inventory.seed import (INCIDENT_FIELDS, ITEM_CODE, TOOL_QUESTION, USECASE_CODE,
                                           WF_USECASE_SYSTEM_KEY, seed_ai_request)
from grc.modules.contracts.models import Contract
from grc.modules.helpdesk_native import custom_fields as cf
from grc.modules.workflows import actions as A
from grc.modules.workflows.models import WfWorkflow
from grc.routers import criticality_assessments_router as cr

from tests.ai_inventory_db import collect, host, make_db, stub_pentest

OLLAMA = {"key": "ollama", "name": "Ollama", "running": True, "listen": [{"port": 11434, "bind": "127.0.0.1"}],
          "source": "agent"}
CURSOR = {"key": "cursor", "name": "Cursor", "source": "agent"}


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    from grc.routers import reporting_router
    # it opens its own connection, whose ROLLBACK would end the shared in-memory sqlite transaction
    monkeypatch.setattr(reporting_router, "_ensure_report_table", lambda db: None)
    s = make_db()
    ITAsset.__table__.metadata.create_all(s.get_bind(), tables=[m.__table__ for m in (
        GRCUser, HDServiceCategory, HDRequestItem, HDCustomField, HDApprovalChain, HDTicket, HDIncidentCategory,
        HDRoleMap, WfWorkflow, ReportDefinition, AiCriticalityItem, CriticalityAssessmentActivity, CriticalityAssessmentComment,
        CriticalityAssessmentEvidence)])
    yield s
    s.close()


def _host2(db, name="t2-ws"):
    a = ITAsset(tenant_id=2, name=name, host_name=name, asset_type="server", ip_address="10.9.0.5")
    db.add(a)
    db.commit()
    return a


def _item(h, key):
    return next(i for i in h.platform_properties["ai_items"] if i["key"] == key)


# ── seed ──────────────────────────────────────────────────────────────────

def test_seed_creates_usecase_incident_tree_and_is_idempotent(db):
    first = seed_ai_request(db, 1)
    assert first["usecase_created"] and first["usecase_workflow_created"] and first["incident_tree_created"]
    uc = db.query(HDRequestItem).filter_by(tenant_id=1, code=USECASE_CODE).one()
    qs = db.query(HDCustomField).filter_by(request_item_id=uc.id).order_by(HDCustomField.sort_order).all()
    assert [q.field_type for q in qs] == ["textarea", "user", "multiselect", "select", "aitool", "yesno", "textarea"]
    assert qs[-1].show_if == {"field_id": qs[5].id, "equals": "Yes"}
    tool_q = db.query(HDCustomField).filter_by(label=TOOL_QUESTION).one()
    assert tool_q.field_type == "aitool"
    keys = {c.key for c in db.query(HDIncidentCategory).filter_by(tenant_id=1)}
    assert keys == {"ai", "ai/harmful_output", "ai/data_leak", "ai/unapproved_tool", "ai/model_misuse"}
    inc = db.query(HDCustomField).filter_by(tenant_id=1, process="incident").all()
    assert sorted(f.label for f in inc) == sorted(f[0] for f in INCIDENT_FIELDS)
    assert {f.category_key for f in inc} == {"ai"}
    wf = db.query(WfWorkflow).filter_by(tenant_id=1, system_key=WF_USECASE_SYSTEM_KEY).one()
    assert wf.trigger_event == "ticket.approval_decided"

    again = seed_ai_request(db, 1)
    assert not any(again[k] for k in ("usecase_created", "usecase_workflow_created", "incident_tree_created",
                                      "tool_question_upgraded"))
    assert db.query(HDIncidentCategory).filter_by(tenant_id=1).count() == 5
    assert db.query(HDCustomField).filter_by(tenant_id=1, process="incident").count() == len(INCIDENT_FIELDS)


def test_seed_upgrades_an_old_free_text_tool_question_once(db):
    seed_ai_request(db, 1)
    q = db.query(HDCustomField).filter_by(label=TOOL_QUESTION).one()
    q.field_type = "text"
    db.commit()
    assert seed_ai_request(db, 1)["tool_question_upgraded"]
    assert db.query(HDCustomField).filter_by(label=TOOL_QUESTION).one().field_type == "aitool"
    q.field_type = "select"  # an admin's own choice is kept
    db.commit()
    assert not seed_ai_request(db, 1)["tool_question_upgraded"]


def test_seed_reuses_an_imported_ai_category_and_scopes_the_fields_to_it(db):
    db.add(HDIncidentCategory(tenant_id=1, key="AI-IMPORT", name="ai", level="category", enabled=True))
    db.commit()
    assert not seed_ai_request(db, 1)["incident_tree_created"]
    assert db.query(HDIncidentCategory).filter_by(tenant_id=1, key="AI-IMPORT/data_leak").count() == 1
    inc = db.query(HDCustomField).filter_by(tenant_id=1, process="incident").all()
    assert sorted(f.label for f in inc) == sorted(f[0] for f in INCIDENT_FIELDS)
    assert {f.category_key for f in inc} == {"AI-IMPORT"}
    inc[1].enabled = False                 # an admin's edit is kept; a missing field comes back
    db.delete(inc[0])
    db.commit()
    for _ in range(2):
        seed_ai_request(db, 1)
        assert db.query(HDCustomField).filter_by(tenant_id=1, process="incident").count() == len(INCIDENT_FIELDS)
    assert db.query(HDCustomField).filter_by(label=inc[1].label).one().enabled is False


# ── aitool answers ────────────────────────────────────────────────────────

def _aitool(label="AI tools"):
    return HDCustomField(id=1, label=label, field_type="aitool", options=None)


def test_aitool_keeps_catalogue_tools_deduped():
    assert cf._coerce(_aitool(), ["ollama", "cursor", "ollama"]) == ["ollama", "cursor"]
    assert cf._coerce(_aitool(), []) is None


@pytest.mark.parametrize("v", [["not-a-tool"], ["gpu"], ["model-files"], ["Ollama"], "ollama", [1]])
def test_aitool_rejects_anything_but_catalogue_tool_keys(v):
    with pytest.raises(HTTPException) as e:
        cf._coerce(_aitool(), v)
    assert e.value.status_code == 400


def test_aitool_caps_the_list():
    keys = [c["key"] for c in cat.tool_choices()][:cf.AITOOL_MAX + 1]
    with pytest.raises(HTTPException, match="at most"):
        cf._coerce(_aitool(), keys)


def test_tool_choices_exclude_hardware_and_weights_and_shown_value_uses_names():
    keys = {c["key"] for c in cat.tool_choices()}
    assert "ollama" in keys and "gpu" not in keys and "model-files" not in keys
    assert cf._shown_value(_aitool(), ["ollama", "gone"], {}, {}) == {"text": "Ollama, gone"}


# ── incident fields scoped to a category ──────────────────────────────────

def test_incident_fields_apply_only_under_their_category(db, monkeypatch):
    seed_ai_request(db, 1)
    other = HDIncidentCategory(tenant_id=1, key="network", name="Network", level="category", enabled=True)
    db.add(other)
    db.add(HDCustomField(tenant_id=1, label="Global", field_type="text", process=None, enabled=True, sort_order=1))
    db.commit()
    leak = db.query(HDIncidentCategory).filter_by(tenant_id=1, key="ai/data_leak").one()
    labels = lambda cat_key: [d.label for d in cf._defs(db, 1, "incident", cat_key)]  # noqa: E731
    assert labels(None) == ["Global"] and labels("network") == ["Global"]
    assert labels("ai/data_leak") == ["Global"] + [f[0] for f in INCIDENT_FIELDS]
    assert labels("aix") == ["Global"]                                    # a prefix that is not a parent
    ai_sys = db.query(HDCustomField).filter_by(label="AI system").one()
    out = cf.clean_values(db, 1, "incident", {str(ai_sys.id): ["ollama"]}, category_id=leak.id)
    assert out == {str(ai_sys.id): ["ollama"]}
    with pytest.raises(HTTPException, match="Unknown custom field"):
        cf.clean_values(db, 1, "incident", {str(ai_sys.id): ["ollama"]}, category_id=other.id)
    with pytest.raises(HTTPException, match="Unknown custom field"):  # another tenant's category id
        cf.clean_values(db, 2, "incident", {str(ai_sys.id): ["ollama"]}, category_id=leak.id)
    assert cf.category_key(db, 2, leak.id) is None
    monkeypatch.setattr(cf, "tenant_id", lambda db: 1)  # the tenant DB's only tenant
    rows = cf.list_fields(process="incident", incident_category_id=leak.id, db=db, _=True)
    assert [r["label"] for r in rows["fields"]][1:] == [f[0] for f in INCIDENT_FIELDS]


# ── AI criticality assessments ────────────────────────────────────────────

@pytest.mark.parametrize("total, band", [(5, "low"), (8, "low"), (9, "moderate"), (12, "moderate"), (13, "high"),
                                         (16, "high"), (17, "mission_critical"), (20, "mission_critical")])
def test_ai_criticality_bands(total, band):
    assert crit.level(total) == band


def test_total_needs_every_criterion_and_scores_are_clamped():
    it = AiCriticalityItem()
    crit.apply_scores(it, {"data_sensitivity": 4, "autonomy": 9})
    assert it.autonomy is None and it.total_score is None and it.criticality_level is None
    crit.apply_scores(it, {"autonomy": 4, "human_oversight": 4, "external_exposure": 3, "model_source": 2})
    assert it.total_score == 17 and it.criticality_level == "mission_critical"


@pytest.fixture()
def flow(db, monkeypatch):
    monkeypatch.setattr(cr, "_tenant_id_or_403", lambda u, d: 1)
    monkeypatch.setattr(crit, "_tenant_id_or_403", lambda u, d: 1)
    h = host(db)
    collect(db, h, [OLLAMA, CURSOR])
    return h, SimpleNamespace(id=None)


def test_ciso_approval_writes_the_assessment_onto_the_ai_item(db, flow):
    h, user = flow
    a = crit.create_ai(crit.AICreate(ai_item_id=f"{h.id}:ollama", name="Ollama on ws01", data_sensitivity=4),
                       db=db, current_user=user)
    assert a.catalogue_key == "ollama" and a.total_score is None
    with pytest.raises(HTTPException, match="Score every criterion"):
        cr.submit_for_review("ai", a.id, db=db, current_user=user)
    crit.update_ai(a.id, crit.AIBase(name="Ollama on ws01", autonomy=4, human_oversight=4, external_exposure=4,
                                     model_source=4), db=db, current_user=user)
    cr.submit_for_review("ai", a.id, db=db, current_user=user)
    cr.approve_business_owner("ai", a.id, cr.ApprovalAction(), db=db, current_user=user)
    out = cr.approve_ciso("ai", a.id, cr.ApprovalAction(), db=db, current_user=user)
    assert out.approval_status == "approved" and out.criticality_level == "mission_critical"

    db.refresh(h)
    it = _item(h, "ollama")
    assert it["assessment"]["level"] == "mission_critical" and it["assessment"]["total"] == 20
    assert it["assessment"]["assessment_id"] == a.id and it["assessment"]["assessed_at"]
    assert it["factor_scores"]["assessment"] == 1.0
    assert "assessment" not in _item(h, "cursor")
    assert [r.id for r in crit.list_for_host(db, 1, h.id)] == [a.id]

    crit.delete_ai(a.id, db=db, current_user=user)
    db.refresh(h)
    assert "assessment" not in _item(h, "ollama") and "assessment" not in _item(h, "ollama")["factor_scores"]


def test_ai_assessment_only_for_this_tenants_present_items(db, flow):
    h, user = flow
    other = _host2(db)
    collect(db, other, [OLLAMA])
    for bad in (f"{other.id}:ollama", f"{h.id}:chatgpt", "ollama", f"{h.id}:"):
        with pytest.raises(HTTPException):
            crit.create_ai(crit.AICreate(ai_item_id=bad, name="x"), db=db, current_user=user)
    with pytest.raises(HTTPException) as e:
        cr.promote_to_risk("ai", 1, db=db, current_user=user)
    assert e.value.status_code == 400


# ── use cases from approved tickets ───────────────────────────────────────

def _usecase_ticket(db, answers_by_label, code=USECASE_CODE):
    seed_ai_request(db, 1)
    ri = db.query(HDRequestItem).filter_by(tenant_id=1, code=code).one()
    qs = {q.label: q.id for q in db.query(HDCustomField).filter_by(request_item_id=ri.id)}
    t = HDTicket(tenant_id=1, subject="Use case", request_item_id=ri.id,
                 custom_fields=json.dumps({str(qs[k]): v for k, v in answers_by_label.items()}))
    db.add(t)
    db.commit()
    return t.id


def _link(db, ticket_id):
    return A.ACTIONS["ai_inventory.link_usecase"]["fn"](
        A.ActionContext(db=db, tenant_id=1, run_id=1, workflow_name="wf"), {"ticket_id": ticket_id})


def test_link_usecase_records_on_hosts_ignoring_unknown_keys(db, flow):
    h, _ = flow
    other = _host2(db)
    collect(db, other, [OLLAMA])
    tid = _usecase_ticket(db, {"Purpose": "Summarise tickets", "AI tools": ["ollama", "chatgpt"]})
    out = _link(db, tid)
    assert out == {"ok": True, "linked": True, "keys": ["ollama"], "hosts": 1}   # chatgpt: on no host
    db.refresh(h)
    (uc,) = _item(h, "ollama")["use_cases"]
    assert uc["ticket"] == tid and uc["purpose"] == "Summarise tickets" and uc["approved_at"]
    assert "use_cases" not in _item(h, "cursor")
    db.refresh(other)
    assert "use_cases" not in _item(other, "ollama")                               # another tenant's host
    assert _link(db, tid)["hosts"] == 1                                            # again: replaced, not added
    db.refresh(h)
    assert len(_item(h, "ollama")["use_cases"]) == 1


def test_link_usecase_ignores_other_tickets_and_bad_keys(db, flow):
    assert svc.link_usecase(db, 1, ["nope", None, 7], {"ticket": 1}) == {"keys": [], "hosts": 0}
    tid = _usecase_ticket(db, {TOOL_QUESTION: ["ollama"]}, code=ITEM_CODE)
    assert _link(db, tid) == {"ok": True, "linked": False, "keys": [], "hosts": 0}


# ── provider contracts ────────────────────────────────────────────────────

def test_every_catalogue_entry_has_provider_details():
    for e in cat.ENTRIES:
        assert e["provider"] and e["data_handling"] and isinstance(e["supplier_aliases"], list), e["key"]


def test_contracts_match_provider_or_alias_within_the_tenant(db):
    for tid, ref, supplier in [(1, "C-1", "OpenAI, Inc."), (1, "C-2", "openai ireland ltd"), (1, "C-3", "Microsoft"),
                               (2, "C-4", "OpenAI LLC"), (1, "C-5", None)]:
        db.add(Contract(tenant_id=tid, reference=ref, title=ref, supplier_name=supplier, kind="supplier"))
    db.commit()
    rows = svc.contracts_for_provider(db, 1, "chatgpt")
    assert [r["reference"] for r in rows] == ["C-1", "C-2"]
    assert rows[1]["matched_name"] == "openai ireland ltd" and rows[0]["status"]
    assert [r["reference"] for r in svc.contracts_for_provider(db, 2, "chatgpt")] == ["C-4"]
    assert svc.contracts_for_provider(db, 1, "model-files") == []                 # provider "various"
    assert svc.contracts_for_provider(db, 1, "no-such-key") == []


# ── global search ─────────────────────────────────────────────────────────

def test_ai_tools_are_searchable_per_tenant(db, flow):
    from grc.modules.global_search import data
    from grc.modules.global_search.permissions import Grants
    h, _ = flow
    other = _host2(db)
    collect(db, other, [OLLAMA])
    c = data.Ctx(db, [1], Grants(True, set()))
    rows = {r["id"]: r for r in data.LOADERS["ai_items"](c)}
    assert set(rows) == {f"{h.id}:ollama", f"{h.id}:cursor"}
    r = rows[f"{h.id}:ollama"]
    assert r["asset_ids"] == {h.id} and r["provider"] == "Ollama" and "tab=ai" in r["href"]
    assert data.EDGES[("assets", "ai_items")](c)[h.id] == {f"{h.id}:ollama", f"{h.id}:cursor"}
    assert {x["id"] for x in data.LOADERS["ai_items"](data.Ctx(db, [2], Grants(True, set())))} == {f"{other.id}:ollama"}


def test_boot_heal_gives_an_already_seeded_tenant_the_ai_items(db):
    """seed_itsm adds the AI items only to an empty tenant; the boot heal brings them to tenants seeded earlier."""
    from grc.modules.helpdesk_native.itsm_seed import _heal_ai_request
    db.add(HDServiceCategory(tenant_id=1, code="CAT-EMAIL-COLLABORATION", name="Email & Collaboration"))
    db.commit()
    _heal_ai_request(db, 1)
    _heal_ai_request(db, 1)  # every boot: no duplicates
    assert db.query(HDServiceCategory).filter_by(tenant_id=1, name="AI & Data").count() == 1
    assert {i.code for i in db.query(HDRequestItem).filter_by(tenant_id=1)} >= {ITEM_CODE, USECASE_CODE}


def test_boot_heal_names_the_security_role_and_survives_a_renamed_category(db):
    from grc.modules.helpdesk_native.itsm_seed import _heal_ai_request
    _heal_ai_request(db, 1)
    db.query(HDServiceCategory).filter_by(tenant_id=1, name="AI & Data").one().name = "AI requests"
    db.commit()
    _heal_ai_request(db, 1)  # renamed by an admin: found by its code, no second category
    assert db.query(HDServiceCategory).filter_by(tenant_id=1).count() == 1
    assert [(r.code, r.name) for r in db.query(HDRoleMap).filter_by(tenant_id=1)] == [("ROLE-SEC", "Security")]


def test_boot_heal_skips_a_tenant_with_ai_governance_off(db, monkeypatch):
    from grc.modules.ai_inventory import service as ai_service
    from grc.modules.helpdesk_native.itsm_seed import _heal_ai_request
    monkeypatch.setattr(ai_service, "ai_discovery_enabled", lambda db, tid: False)
    _heal_ai_request(db, 1)
    assert db.query(HDServiceCategory).filter_by(tenant_id=1).count() == 0
