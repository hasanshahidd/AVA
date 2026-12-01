"""Round 18: a catalogue item's own request form (typed questions, required, help text, show-if),
validated per type on the portal and the agent page, stored on the ticket, readable by approvers,
asked for again when an email raised the request, and seeded on a new tenant's laptop item only."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r18")

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDConfigurationItem, HDCustomField, HDRequestItem, HDServiceCategory, HDTicket,
    HDTicketActivity,
)
from grc.modules.helpdesk_native import (
    approvals, approver_resolve, common, custom_fields as cf, fulfilment, itsm_seed, mail, mail_rules, portal,
    router as hd_router, tickets,
)

T = 1
ADMIN = SimpleNamespace(email="admin@x")


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketActivity, AuditLog, HDRequestItem, HDCustomField, HDConfigurationItem, GRCUser,
              HDServiceCategory):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([GRCUser(id=1, username="sam", email="Sam@x", password_hash="x", display_name="Sam Lee", is_active=True),
               GRCUser(id=2, username="gone", email="gone@x", password_hash="x", is_active=False),
               HDConfigurationItem(id=10, tenant_id=T, code="CI-10", name="LT-0042"),
               HDConfigurationItem(id=11, tenant_id=T, code="CI-11", name="LT-old", status="Retired"),
               HDConfigurationItem(id=20, tenant_id=2, code="CI-20", name="their laptop"),
               HDRequestItem(id=1, tenant_id=T, code="REQ-1", name="New laptop"),
               HDRequestItem(id=2, tenant_id=2, code="REQ-2", name="Their item")])
    s.commit()
    for mod in (cf, portal, hd_router):
        monkeypatch.setattr(mod, "tenant_id", lambda _db: T)
    yield s
    s.close()


def Q(label, field_type, **kw):
    return cf.QuestionIn(label=label, field_type=field_type, **kw)


def _laptop_form(db):
    """user, select, yesno, ci shown only when replacing, multiselect, textarea, number, date."""
    out = cf.save_form(db, T, 1, cf.FormIn(questions=[
        Q("For", "user", required=True, help_text="Who will use it"),
        Q("Model", "select", options=["Std", "Pro"], required=True),
        Q("Replacing?", "yesno", required=True),
        Q("Old laptop", "ci", required=True, show_if=cf.ShowIfIn(index=2, equals="Yes")),
        Q("Extras", "multiselect", options=["Dock", "Headset"]),
        Q("Reason", "textarea"),
        Q("Quantity", "number"),
        Q("Needed by", "date"),
    ]), "admin@x")
    return {q["label"]: str(q["id"]) for q in out["questions"]}


GOOD = {"For": "sam@x", "Model": "Pro", "Replacing?": False}


def _answers(ids, **by_label):
    return {ids[k]: v for k, v in by_label.items()}


# ─── form CRUD ───────────────────────────────────────────────────────────────
def test_form_saves_in_order_keeps_ids_on_resave_and_is_audited(db):
    ids = _laptop_form(db)
    form = cf.get_form(db, T, 1)["questions"]
    assert [q["label"] for q in form][:3] == ["For", "Model", "Replacing?"]
    assert form[0]["help_text"] == "Who will use it"
    assert form[3]["show_if"] == {"field_id": int(ids["Replacing?"]), "equals": "Yes"}

    # re-save: keep "For" (same id), drop the rest, add one
    cf.save_form(db, T, 1, cf.FormIn(questions=[Q("Who for", "user", id=int(ids["For"])), Q("Note", "text")]), "admin@x")
    after = cf.get_form(db, T, 1)["questions"]
    assert [(q["id"], q["label"]) for q in after][0] == (int(ids["For"]), "Who for")
    assert len(after) == 2 and db.query(HDCustomField).filter_by(request_item_id=1).count() == 2
    assert db.query(AuditLog).filter_by(action="request_form.update").count() == 2
    # item questions are never global ticket fields
    assert cf.list_fields(db=db, _=True)["fields"] == []
    assert cf._defs(db, T, "service_request") == []


@pytest.mark.parametrize("questions,why", [
    ([Q("Model", "select")], "needs at least one choice"),
    ([Q("A", "text", show_if=cf.ShowIfIn(index=0, equals="x"))], "above it"),
    ([Q("A", "text"), Q("B", "text", show_if=cf.ShowIfIn(index=0, equals="x"))], "choice or yes/no"),
    ([Q("A", "select", options=["x"]), Q("B", "text", show_if=cf.ShowIfIn(index=0, equals="y"))], "not an answer"),
    ([Q("A", "yesno"), Q("B", "text", show_if=cf.ShowIfIn(index=0, equals="maybe"))], "not an answer"),
    ([Q("A", "text", id=999)], "not on this form"),
])
def test_bad_forms_are_refused(db, questions, why):
    with pytest.raises(HTTPException) as e:
        cf.save_form(db, T, 1, cf.FormIn(questions=questions), "admin@x")
    assert e.value.status_code == 400 and why in e.value.detail


def test_bad_form_input_fails_pydantic():
    for bad in ({"label": "x", "field_type": "rating"}, {"label": "", "field_type": "text"},
                {"label": "x", "field_type": "text", "help_text": "h" * 501}):
        with pytest.raises(ValidationError):
            cf.QuestionIn(**bad)
    with pytest.raises(ValidationError):
        cf.FormIn(questions=[{"label": f"q{i}", "field_type": "text"} for i in range(cf.MAX_QUESTIONS + 1)])


def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_routes_carry_the_help_desk_permissions():
    path = "/helpdesk/admin/catalogue/requests/{rid}/form"
    assert common.require_settings_view in _deps(path, "GET")
    write = _deps(path, "PUT")
    assert common.require_settings_manage in write and common.require_requester not in write
    assert common.require_request_create in _deps("/helpdesk/portal/requests/{name}/answers", "POST")
    assert common.require_edit in _deps("/helpdesk/tickets/{name}/custom-fields", "PUT")
    _deps("/helpdesk/form-people", "GET")  # mounted (requester or agent)


def test_another_tenants_item_has_no_form_and_its_ci_is_refused(db):
    for call in (lambda: cf.get_form(db, T, 2), lambda: cf.save_form(db, T, 2, cf.FormIn(), "admin@x")):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404
    ids = _laptop_form(db)
    assert cf.clean_form_answers(db, 2, 1, {ids["Model"]: "Pro"}) == {}  # tenant 2 sees no form on item 1
    with pytest.raises(HTTPException):  # a CI of another tenant
        cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, "Replacing?": True, "Old laptop": 20}))


# ─── answers: types, required, show-if ───────────────────────────────────────
@pytest.mark.parametrize("label,good,stored,bad", [
    ("For", " SAM@x ", "sam@x", ["gone@x", "nobody@x", 5]),
    ("Model", "Std", "Std", ["Basic", 1]),
    ("Replacing?", False, False, ["no", 0]),
    ("Extras", ["Dock", "Dock"], ["Dock"], [["Laptop"], "Dock"]),
    ("Reason", " why ", "why", [7, "x" * (cf.TEXTAREA_MAX + 1)]),
    ("Quantity", "2", 2, ["two", True]),
    ("Needed by", "2026-12-24", "2026-12-24", ["24/12/2026", 20261224]),
])
def test_each_type_is_checked(db, label, good, stored, bad):
    ids = _laptop_form(db)
    assert cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, label: good}))[ids[label]] == stored
    for b in bad:
        with pytest.raises(HTTPException) as e:
            cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, label: b}))
        assert e.value.status_code == 400


def test_ci_answer_must_be_a_live_ci_of_this_tenant(db):
    ids = _laptop_form(db)
    ok = cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, "Replacing?": True, "Old laptop": 10}))
    assert ok[ids["Old laptop"]] == 10
    for bad in (11, 999, "10"):  # retired, unknown, not an int
        with pytest.raises(HTTPException):
            cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, "Replacing?": True, "Old laptop": bad}))


def test_required_and_show_if(db):
    ids = _laptop_form(db)
    with pytest.raises(HTTPException) as e:
        cf.clean_form_answers(db, T, 1, _answers(ids, Model="Pro"))
    assert "For" in e.value.detail and "Replacing?" in e.value.detail and "Old laptop" not in e.value.detail
    # shown → required
    with pytest.raises(HTTPException) as e:
        cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, "Replacing?": True}))
    assert e.value.detail == "Required: Old laptop"
    # hidden → not required, and an answer to it is dropped
    out = cf.clean_form_answers(db, T, 1, _answers(ids, **{**GOOD, "Old laptop": 10}))
    assert ids["Old laptop"] not in out
    with pytest.raises(HTTPException):  # an id that isn't on this form
        cf.clean_form_answers(db, T, 1, {"999": "x", **_answers(ids, **GOOD)})


# ─── portal submit ───────────────────────────────────────────────────────────
@pytest.fixture
def stubbed(db, monkeypatch):
    def fake_create(_db, tid, data, raised_by=None, **_):
        t = HDTicket(tenant_id=tid, subject=data["subject"], process=data.get("process") or "incident",
                     raised_by=raised_by, agent_group_id=data.get("agent_group_id"))
        _db.add(t)
        _db.commit()
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(tickets, "create_ticket", fake_create)
    monkeypatch.setattr(approvals, "request_item_needs_approval", lambda *a: False)
    monkeypatch.setattr(approver_resolve, "request_stages", lambda *a, **k: [])
    monkeypatch.setattr(fulfilment, "ensure_tasks", lambda *a: None)
    from grc.modules.helpdesk_native import ai_assist
    monkeypatch.setattr(ai_assist, "suggest_in_background", lambda *a, **k: None)


def test_portal_submit_stores_typed_answers_on_the_ticket(db, stubbed):
    ids = _laptop_form(db)
    body = portal.RequestCreate(subject="New laptop", process="service_request", request_item_id=1,
                                answers=_answers(ids, **{**GOOD, "Extras": ["Headset"]}))
    t = db.get(HDTicket, int(portal.create_request(body, db, "sam@x", True)["name"]))
    stored = json.loads(t.custom_fields)
    assert stored == {ids["For"]: "sam@x", ids["Model"]: "Pro", ids["Replacing?"]: False, ids["Extras"]: ["Headset"]}
    block = cf.request_form_block(db, T, t)
    assert block["missing"] == []
    rows = {r["label"]: r for r in block["rows"]}
    assert rows["For"]["text"] == "Sam Lee" and rows["For"]["email"] == "sam@x"
    assert rows["Replacing?"]["text"] == "No" and "Old laptop" not in rows  # hidden question isn't shown


def test_portal_submit_with_a_missing_answer_creates_nothing(db, stubbed):
    _laptop_form(db)
    with pytest.raises(HTTPException) as e:
        portal.create_request(portal.RequestCreate(subject="New laptop", process="service_request",
                                                   request_item_id=1, answers={}), db, "sam@x", True)
    assert e.value.status_code == 400 and db.query(HDTicket).count() == 0


# ─── agent edit (audited) + approver view ────────────────────────────────────
def test_agent_edits_answers_audited_and_required_cannot_be_cleared(db):
    ids = _laptop_form(db)
    t = HDTicket(tenant_id=T, subject="New laptop", process="service_request", request_item_id=1,
                 custom_fields=json.dumps(_answers(ids, **GOOD)))
    db.add(t)
    db.commit()
    cf.set_ticket_values(str(t.id), cf.TicketValuesIn(values=_answers(ids, **{"Replacing?": True, "Old laptop": 10})),
                         db=db, user=ADMIN, _=True)
    rows = {r["label"]: r for r in cf.request_form_block(db, T, t)["rows"]}
    assert rows["Old laptop"]["text"] == "LT-0042" and rows["Old laptop"]["ci_id"] == 10
    audit = db.query(AuditLog).filter_by(action="ticket.update").one()
    assert "LT-0042" not in json.dumps(audit.changes)  # ids only, never the answer text
    with pytest.raises(HTTPException) as e:
        cf.set_ticket_values(str(t.id), cf.TicketValuesIn(values={ids["Model"]: None}), db=db, user=ADMIN, _=True)
    assert e.value.detail == "Required: Model"
    # flipping the source hides the dependant and drops its answer
    cf.set_ticket_values(str(t.id), cf.TicketValuesIn(values={ids["Replacing?"]: False}), db=db, user=ADMIN, _=True)
    assert ids["Old laptop"] not in json.loads(db.get(HDTicket, t.id).custom_fields)


def test_the_portal_catalogue_carries_each_items_form_for_its_tenant_only(db):
    ids = _laptop_form(db)
    db.add(HDCustomField(tenant_id=2, request_item_id=2, label="Theirs", field_type="text", enabled=True))
    db.commit()
    forms = cf.forms_by_item(db, T)
    assert list(forms) == [1] and [q["id"] for q in forms[1]][0] == int(ids["For"])


# ─── email intake → portal follow-up ─────────────────────────────────────────
def test_emailed_request_notes_missing_answers_and_the_requester_fills_them(db, stubbed):
    ids = _laptop_form(db)
    t = HDTicket(tenant_id=T, subject="laptop please", process="service_request", raised_by="sam@x")
    db.add(t)
    db.commit()
    mail._apply_request_item(db, T, {"ok": True, "name": str(t.id)}, t, db.get(HDRequestItem, 1), "sam@x")
    assert t.request_item_id == 1
    note = db.query(HDTicketActivity).filter_by(ticket_id=t.id).one().action
    assert "For" in note and "Model" in note and "Replacing?" in note

    with pytest.raises(HTTPException) as e:  # someone else's request
        portal.answer_request_form(str(t.id), portal.AnswersIn(answers=_answers(ids, **GOOD)), db, "eve@x", True)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:  # still incomplete
        portal.answer_request_form(str(t.id), portal.AnswersIn(answers=_answers(ids, Model="Pro")), db, "sam@x", True)
    assert "For" in e.value.detail and db.get(HDTicket, t.id).custom_fields is None
    out = portal.answer_request_form(str(t.id), portal.AnswersIn(answers=_answers(ids, **GOOD)), db, "sam@x", True)
    assert out["request_form"]["missing"] == []
    assert db.query(AuditLog).filter_by(action="ticket.update").count() == 1


def test_a_mail_rule_can_name_the_request_item():
    cond = {"field": "subject", "op": "contains", "value": "laptop"}
    rule = mail_rules.RuleBody(name="Laptops", conditions=[cond], set_request_item_id=1)
    assert ("request_item_id", "set_request_item_id") in mail_rules.ROUTE and rule.set_request_item_id == 1


# ─── seed: new tenants only ──────────────────────────────────────────────────
def test_the_laptop_item_gets_the_example_form_only_when_it_is_created(db):
    itsm_seed._ensure_service_catalog(db, 5)
    item = db.query(HDRequestItem).filter_by(tenant_id=5, name="Laptop").one()
    qs = cf._item_defs(db, 5, item.id)
    assert [q.field_type for q in qs] == [spec[1] for spec in cf.EXAMPLE_FORM]
    replacing = next(q for q in qs if q.field_type == "yesno")
    assert next(q for q in qs if q.field_type == "ci").show_if == {"field_id": replacing.id, "equals": "Yes"}
    itsm_seed._ensure_service_catalog(db, 5)  # heal again: nothing added
    assert len(cf._item_defs(db, 5, item.id)) == len(cf.EXAMPLE_FORM)

    # an existing tenant whose laptop item was there already: never touched
    cat = HDServiceCategory(tenant_id=6, code="CAT-HW", name="Hardware")
    db.add(cat)
    db.flush()
    db.add(HDRequestItem(tenant_id=6, code="REQ-X", name="Laptop", category_id=cat.id))
    db.commit()
    itsm_seed._ensure_service_catalog(db, 6)
    old = db.query(HDRequestItem).filter_by(tenant_id=6, name="Laptop").one()
    assert cf._item_defs(db, 6, old.id) == []


# --- integrator: the people picker never lists the directory and treats % / _ as text ----------------------
def test_search_people_needs_two_chars_and_escapes_wildcards():
    from grc.modules.helpdesk_native import custom_fields as CF
    seen = {}

    class Q:
        def filter(self, *a):
            seen["sql"] = " ".join(str(x.compile(compile_kwargs={"literal_binds": True})) for x in a)
            return self
        def order_by(self, *a): return self
        def limit(self, n): return self
        def all(self): return []

    db = type("DB", (), {"query": lambda self, *_: Q()})()
    assert CF.search_people(db, None) == [] and CF.search_people(db, " a ") == [] and "sql" not in seen
    CF.search_people(db, "10%_x")
    assert "10\%\_x" in seen["sql"] and "ESCAPE" in seen["sql"].upper()
