"""Round-7 AI quality: a saved reply / catalogue item must share words with the ticket (no "Ask Outlook
version" at 90% on a printer ticket), its confidence reflects how much matches, a resolution code is dropped
when the AI's own notes say the ticket is not resolved, a contract's supplier must come from the typed text,
weak guesses are not shown ("No confident suggestion"), and the ticket's category rides along in the prompt.
The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r7-ai-quality")

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDArticle, HDIncidentCategory, HDRcaSettings, HDSavedReply, HDTicket, Tenant
from grc.modules.helpdesk_native import ai_assist, ai_relevance
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client
from grc.modules.helpdesk_native.tickets import RESOLUTION_CODES

PRINTER = "Subject: Printer on floor 3 jams every page\nRequester: the printer jams on every print job since Monday"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDRcaSettings, HDSavedReply, HDIncidentCategory, HDTicket, HDArticle):  # KB-first fill reads articles
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a"))
    s.commit()
    yield s
    s.close()


class FakeClient:
    def __init__(self, suggestions):
        self.calls, self.suggestions = [], suggestions
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps({"suggestions": self.suggestions}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


def _run(db, form, text, suggestions, values=None):
    fake = FakeClient(suggestions)
    out = ai_assist.run(db, 1, forms.FORMS[form], text, values or {},
                        connection=ai_client.Connection(fake, "gpt-test", "tenant", ()))
    return out, fake


def _macros(db):
    db.add_all([HDSavedReply(tenant_id=1, title="Ask Outlook version",
                             message="<p>Which Outlook version are you on? File, Office account shows it.</p>"),
                HDSavedReply(tenant_id=1, title="Paper jam fix",
                             message="<p>Please open tray 2 and clear the paper path, then print a test page.</p>")])
    db.commit()  # numbered by title: 1 = Ask Outlook version, 2 = Paper jam fix


def test_an_unrelated_saved_reply_is_not_suggested_even_at_high_ai_confidence(db):
    _macros(db)
    out, _ = _run(db, "macro_pick", {"ticket": PRINTER},
                  [{"field": "macro", "value": "1", "confidence": 0.95, "reason": "asks for details"}])
    assert out["suggestions"] == []
    assert out["note"] == ai_assist.NO_CONFIDENT


def test_a_matching_saved_reply_shows_a_confidence_that_reflects_the_match(db):
    _macros(db)
    out, fake = _run(db, "macro_pick", {"ticket": PRINTER},
                     [{"field": "macro", "value": "2", "confidence": 0.95, "reason": "printer jam"}])
    [s] = out["suggestions"]
    assert s["label"] == "Paper jam fix"
    assert ai_assist.MIN_CONFIDENCE <= s["confidence"] < 0.9      # not the flat 90%
    prompt = fake.calls[-1]["messages"][1]["content"]
    assert "clear the paper path" in prompt                          # the AI sees what each reply says


def test_resolve_drops_the_code_when_its_own_notes_say_unresolved(db):
    code = str(RESOLUTION_CODES.index("Not reproducible") + 1)
    # r10: resolution notes must come from work recorded on the ticket, so the thread carries the agent's note
    thread = PRINTER + "\nInternal note: not resolved yet, waiting on the vendor for a new fuser"
    out, _ = _run(db, "resolve", {"ticket": thread}, [
        {"field": "code", "value": code, "confidence": 0.9, "reason": "could not reproduce"},
        {"field": "notes", "value": "The issue isn't resolved yet; waiting on the vendor for a new fuser.",
         "confidence": 0.8, "reason": "from the thread"}])
    assert [s["field"] for s in out["suggestions"]] == ["notes"]


def test_resolve_keeps_a_code_that_agrees_with_its_notes(db):
    code = str(RESOLUTION_CODES.index("Solved (permanently)") + 1)
    thread = PRINTER + "\nAgent reply: replaced the fuser, the printer prints cleanly again"  # r10: recorded work
    out, _ = _run(db, "resolve", {"ticket": thread}, [
        {"field": "code", "value": code, "confidence": 0.85, "reason": "fuser replaced"},
        {"field": "notes", "value": "Replaced the fuser; the printer prints cleanly again.",
         "confidence": 0.8, "reason": "from the thread"}])
    assert {s["field"] for s in out["suggestions"]} == {"code", "notes"}


def test_contract_supplier_must_come_from_the_typed_text(db):
    invented = [{"field": "supplier_name", "value": "Dell Technologies", "confidence": 0.8, "reason": "vendor"}]
    out, _ = _run(db, "contract", {"title": "Annual maintenance for the core switches"}, invented)
    assert out["suggestions"] == []
    named = [{"field": "supplier_name", "value": "Cisco", "confidence": 0.8, "reason": "named in the title"}]
    out, _ = _run(db, "contract", {"title": "Cisco SmartNet renewal for the core switches"}, named)
    assert [s["value"] for s in out["suggestions"]] == ["Cisco"]


def test_a_weak_guess_is_not_shown(db):
    out, _ = _run(db, "contract", {"title": "Cisco SmartNet renewal for the core switches"},
                  [{"field": "kind", "value": "1", "confidence": 0.45, "reason": "maybe a supplier"}])
    assert out["suggestions"] == [] and out["note"] == ai_assist.NO_CONFIDENT


def test_the_ticket_category_line_names_parent_and_child(db):
    hw = HDIncidentCategory(tenant_id=1, key="hardware", name="Hardware", level="category")
    db.add(hw); db.flush()
    pr = HDIncidentCategory(tenant_id=1, key="hardware/printer", name="Printer", level="subcategory", parent_id=hw.id)
    db.add(pr); db.flush()
    t = HDTicket(tenant_id=1, subject="jam", process="incident", incident_category_id=pr.id)
    sr = HDTicket(tenant_id=1, subject="x", process="service_request", request_category="Access & Accounts")
    bare = HDTicket(tenant_id=1, subject="y", process="incident")
    db.add_all([t, sr, bare]); db.commit()
    assert ai_assist._category_line(db, 1, t) == "Category: Hardware › Printer\n"
    assert ai_assist._category_line(db, 1, sr) == "Category: Access & Accounts\n"
    assert ai_assist._category_line(db, 1, bare) == ""
    assert ai_assist._category_line(db, 2, t) == ""                  # another tenant's lookup finds nothing


# --- the pure checks ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,unresolved", [
    ("The issue isn't resolved yet", True), ("It has not been fixed", True), ("Could not be resolved", True),
    ("Still failing after the reboot", True), ("No fix available from the vendor", True),
    ("Replaced the toner; it prints again", False), ("Not reproducible on site", False),
    ("The user confirmed it was resolved", False),
])
def test_says_unresolved(text, unresolved):
    assert ai_relevance.says_unresolved(text) is unresolved


def test_overlap_and_matched_confidence():
    assert ai_relevance.overlap("Ask Outlook version", PRINTER) == 0
    assert ai_relevance.overlap("Printer jam: clear the paper path", PRINTER) > 0
    assert ai_relevance.matched_confidence(0.95, 0) == 0
    assert ai_relevance.matched_confidence(0.95, 1) == 0.9
    assert ai_relevance.matched_confidence(0.6, 1) == 0.6            # never above what the AI said
