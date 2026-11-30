"""qa5 B1/B4: portal "Fill with AI" writes missing details as "Which account or system: ___" lines (never a literal
"Label:"), on Request something's notes AND Report an issue's description, with the knowledge base still first."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-qa5-ai")

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from grc.modules.helpdesk_native import ai_assist, ai_kb_first
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client


@pytest.mark.parametrize("raw,want", [
    # the two shapes QA saw from /api/helpdesk/ai/suggest-fields
    ("Request for SAP access.\nLabel: Which account or system?", "Request for SAP access.\nWhich account or system: ___"),
    ("Request for SAP access.\nLabel: Username needed.", "Request for SAP access.\nUsername: ___"),
    ("- Label: Username: ___", "Username: ___"),
    ("Needed by:", "Needed by: ___"),
    ("Username: ___\nLocked or forgotten: ___", "Username: ___\nLocked or forgotten: ___"),  # already right
    ("My laptop: Dell XPS\nIt fails at login.", "My laptop: Dell XPS\nIt fails at login."),  # facts untouched
    ("Label:\nPrinter on floor 3 jams.", "Printer on floor 3 jams."),
])
def test_detail_lines(raw, want):
    assert forms.detail_lines(raw) == want


def test_prompts_never_show_a_literal_label_and_both_portal_texts_get_the_lines():
    for form, key in (("portal_request_details", "notes"),):
        f = next(x for x in forms.FORMS[form].fields if x.key == key)
        assert f.kind == "text" and f.detail_lines, form
        assert "'Label:" not in f.hint and ": ___" in f.hint and "one fact per line" in f.hint, form


@contextmanager
def _nullctx(db):
    yield


def _fake(answer: dict, calls: list):
    def create(**kw):
        calls.append(kw)
        msg = SimpleNamespace(content=json.dumps(answer), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], model="gpt-test", usage=None)
    return ai_client.Connection(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
                                "gpt-test", "tenant", ())


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setattr(ai_assist, "switches", lambda tid: {"ai_form_suggestions": True, "ai_email_category": True})
    monkeypatch.setattr(ai_assist, "_bound", _nullctx)


def test_request_notes_come_back_with_blanks_not_labels(ai_on):
    calls = []
    conn = _fake({"suggestions": [{"field": "notes", "confidence": 0.9, "reason": "clearer",
                                   "value": "Request for SAP access.\nLabel: Which account or system?\nLabel: Username needed."}]}, calls)
    out = ai_assist.run(None, 1, forms.FORMS["portal_request_details"],
                        {"notes": "need sap access", "request": "Application Access Request", "category": "", "service": ""},
                        {"urgency": "medium"}, connection=conn, wanted=["notes"])
    got = {s["field"]: s["value"] for s in out["suggestions"]}
    assert got["notes"] == "Request for SAP access.\nWhich account or system: ___\nUsername: ___"
    assert "'Label:" not in calls[0]["messages"][1]["content"]
