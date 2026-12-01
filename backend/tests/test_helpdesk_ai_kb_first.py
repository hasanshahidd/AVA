"""Fill with AI, knowledge first (ai_kb_first via ai_assist.run): a strong published-article or resolved-ticket match
fills the fields it settles (marked source "knowledge base" with the article / ticket), the LLM is asked only for the
rest, a match below the relevance floor is ignored, no match means LLM only; and an LLM choice the text neither names
nor shares words with is shown below "High" (qa7 #17). The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ai-kb-first")

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDAgent, HDAgentSkill, HDArticle, HDArticleCategory, HDChangeCategory, HDChangeType, HDCIType,
    HDConfigurationItem, HDCustomer, HDDepartment, HDIncidentCategory, HDProblemCategory, HDRcaSettings,
    HDSupportGroupMap, HDTicket, HDTicketPriority, HDTicketStatus, HDTicketTemplate, HDTicketType, Team, Tenant,
)
from grc.modules.helpdesk_native import ai_assist
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, AuditLog, Team, HDAgent, HDAgentSkill, HDDepartment, HDSupportGroupMap,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDChangeType, HDCIType, HDConfigurationItem,
              HDCustomer, HDArticleCategory, HDArticle, HDTicketStatus, HDTicketPriority, HDTicketType,
              HDTicketTemplate, HDTicket, HDRcaSettings):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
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


@pytest.fixture
def ai(monkeypatch):
    fake = FakeClient([])
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: ai_client.Connection(fake, "gpt-test", "tenant", ()))
    return fake


def _option(fake, field: str, label: str) -> str:
    lines = fake.calls[-1]["messages"][1]["content"].splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith(f"- {field} ("))
    for line in lines[start + 1:]:
        if not line.startswith("    "):
            break
        if line.strip().split(": ", 1)[1].startswith(label):
            return line.strip().split(":")[0]
    raise AssertionError(f"{label} was not offered for {field}")


def _seed(db):
    team = Team(tenant_id=1, name="Print Desk", is_active=True)
    db.add_all([team, Team(tenant_id=1, name="Network Ops", is_active=True)])
    hw = HDIncidentCategory(tenant_id=1, key="hardware", name="Hardware", level="category")
    net = HDIncidentCategory(tenant_id=1, key="network", name="Network", level="category")
    db.add_all([hw, net])
    db.flush()
    printer = HDIncidentCategory(tenant_id=1, key="hardware/printer", name="Printer", level="subcategory", parent_id=hw.id)
    db.add(printer)
    db.commit()
    return team, hw, net, printer


def _resolved(db, subject, **kw):
    t = HDTicket(tenant_id=1, subject=subject, status_category="Resolved", process="incident",
                 resolution_details="Cleared the jammed rollers and reset the tray.", resolution_date=datetime.utcnow(), **kw)
    db.add(t)
    db.commit()
    return t


TYPED = {"subject": "Printer paper jam on 3rd floor", "description": "The 3rd floor printer jams on every page"}


def test_a_resolved_ticket_match_fills_its_fields_and_the_llm_fills_only_the_rest(db, ai):
    team, hw, net, printer = _seed(db)
    src = _resolved(db, "Printer paper jam 3rd floor", incident_category_id=printer.id, agent_group_id=team.id,
                    impact="low", urgency="medium")
    ai.suggestions = []
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident"})
    kb = {s["field"]: s for s in out["suggestions"] if s.get("source") == "knowledge base"}
    assert {k: s["value"] for k, s in kb.items()} == {
        "category": str(hw.id), "subcategory": str(printer.id), "impact": "low", "urgency": "medium", "team": "Print Desk"}
    assert out["kb_match"] == {"kind": "ticket", "title": src.subject, "name": str(src.id), "url": f"/helpdesk/tickets/{src.id}"}
    assert all(s["kb"]["title"] == src.subject for s in kb.values())
    # the LLM was asked, but only for the fields the match left open
    prompt = ai.calls[-1]["messages"][1]["content"]
    assert "- category (" not in prompt and "- team (" not in prompt and "- impact (" not in prompt
    assert "- subject (" in prompt


def test_the_knowledge_base_wins_over_the_llm_for_a_field_it_settles(db, ai):
    team, hw, net, printer = _seed(db)
    _resolved(db, "Printer paper jam 3rd floor", incident_category_id=printer.id, agent_group_id=team.id)
    ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident"})  # learn the option numbers
    ai.suggestions = [{"field": "subject", "value": "3rd floor printer jams", "confidence": 0.8, "reason": "title"}]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident"})
    by = {s["field"]: s for s in out["suggestions"]}
    assert by["team"]["source"] == "knowledge base" and by["team"]["value"] == "Print Desk"
    assert by["subject"]["source"] == "ai"


def test_a_published_article_fills_the_workaround_of_a_problem(db, ai):
    db.add(HDArticle(tenant_id=1, title="Printer paper jam 3rd floor", status="Published",
                     content="<p>Open tray 2 and clear the rollers.</p>"))
    db.commit()
    out = ai_assist.run(db, 1, forms.FORMS["problem"], {"subject": "Printer paper jam on the 3rd floor",
                                                       "description": "jams every page"}, {})
    ws = [s for s in out["suggestions"] if s["field"] == "workaround"]
    assert ws and ws[0]["source"] == "knowledge base" and "clear the rollers" in ws[0]["value"]
    assert out["kb_match"]["kind"] == "article" and out["kb_match"]["url"].startswith("/helpdesk/kb/")


def test_a_field_the_person_set_is_never_taken_from_the_knowledge_base(db, ai):
    team, hw, net, printer = _seed(db)
    _resolved(db, "Printer paper jam 3rd floor", incident_category_id=printer.id, agent_group_id=team.id, urgency="high")
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident", "team": "Network Ops", "urgency": "low"})
    kb = {s["field"] for s in out["suggestions"] if s.get("source") == "knowledge base"}
    assert "team" not in kb and "urgency" not in kb and "category" in kb


def test_a_weak_match_below_the_floor_is_ignored_and_the_llm_alone_answers(db, ai):
    team, hw, net, printer = _seed(db)
    _resolved(db, "Printer toner replacement request for finance office", incident_category_id=printer.id, agent_group_id=team.id)
    db.add(HDArticle(tenant_id=1, title="Printer driver install guide for macOS laptops", status="Published", content="x"))
    db.commit()
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident"})
    assert "kb_match" not in out
    assert not any(s.get("source") == "knowledge base" for s in out["suggestions"])
    assert "- team (" in ai.calls[-1]["messages"][1]["content"]


def test_no_match_means_llm_only_and_drafts_or_cancelled_tickets_never_match(db, ai):
    team, hw, net, printer = _seed(db)
    db.add(HDArticle(tenant_id=1, title="Printer paper jam 3rd floor", status="Draft", content="x"))
    _resolved(db, "Printer paper jam 3rd floor", incident_category_id=printer.id, cancelled_on=datetime.utcnow())
    db.add(HDArticle(tenant_id=2, title="Printer paper jam 3rd floor", status="Published", content="other tenant"))
    db.commit()
    ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident"})
    ai.suggestions = [{"field": "team", "value": _option(ai, "team", "Print Desk"), "confidence": 0.9, "reason": "printer"}]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], TYPED, {"process": "incident"})
    assert "kb_match" not in out
    assert [(s["field"], s["source"]) for s in out["suggestions"]] == [("team", "ai")]


def test_an_unnamed_judgement_call_is_shown_below_high(db, ai):
    _seed(db)
    ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "Something odd happens sometimes at login"}, {"process": "incident"})
    ai.suggestions = [{"field": "impact", "value": _option(ai, "impact", "High"), "confidence": 0.95, "reason": "guess"},
                      {"field": "category", "value": _option(ai, "category", "Network"), "confidence": 0.9, "reason": "guess"}]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "Something odd happens sometimes at login"},
                        {"process": "incident"})
    conf = {s["field"]: s["confidence"] for s in out["suggestions"]}
    assert conf["impact"] <= 0.75 and conf["category"] <= 0.75


def test_resolve_dialog_uses_a_resolved_twin_as_reference_only_and_says_what_it_read(db, ai):
    """owner #31 + prod verify5: in the Resolve dialog the knowledge match is shown and given to the AI as a similar
    case, but it settles no field: the notes and code come from THIS ticket's thread (the AI), never copied."""
    src = _resolved(db, "Printer paper jam 3rd floor", resolution_code="Solved (permanently)")
    db.add(HDTicket(tenant_id=1, subject="x"))  # keeps ids apart
    db.commit()
    thread = "Subject: Printer paper jam on 3rd floor" + "\n" + "Description: jams every page" + "\n" + "Requester: still jamming"
    out = ai_assist.run(db, 1, forms.FORMS["resolve"], {"ticket": thread}, {"code": "", "notes": ""},
                        wanted={"code", "notes"}, ticket_id=999)
    assert not [s for s in out["suggestions"] if s.get("source") == "knowledge base"]
    assert out["kb_match"]["name"] == str(src.id)
    prompt = ai.calls[-1]["messages"][1]["content"]
    assert "<similar_case>" in prompt and "rollers" in prompt and "still jamming" in prompt
    assert ai_assist.used_line(thread, out) == f"Used: subject, description, 1 reply, KB: {src.subject}"
    assert ai_assist.used_line(thread, {"suggestions": []}) == "Used: subject, description, 1 reply, KB: no match"


def test_a_cancelled_or_duplicate_ending_is_never_a_knowledge_match(db, ai):
    """prod verify5: a "[verify4] … cancelled" ticket resolved as "Cancelled by requester" was offered as the fix."""
    _resolved(db, "Printer paper jam 3rd floor", resolution_code="Cancelled by requester")
    _resolved(db, "Printer paper jam 3rd floor", resolution_code="Duplicate")
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], dict(TYPED), {}, wanted=None)
    assert "kb_match" not in out


def test_one_shared_word_is_not_a_knowledge_base_match_r13_82(db, ai):
    """Prod #82: a CVE redis-server remediation got "Found in knowledge base: Installation · High 95%" and the code
    "Solved (permanently)" because the thread said "install". One shared word is not a match: no KB label, no code."""
    db.add(HDArticle(tenant_id=1, title="Installation", status="Published",
                     content="<p>Install the agent with the MSI and reboot.</p>"))
    _resolved(db, "Installation", resolution_code="Solved (permanently)")
    thread = ("Subject: CVE-2025-XXXX redis-server remediation\n"
              "Description: redis-server 6.0 on db-01 is vulnerable; install the patched package\n"
              "Internal note: upgraded redis-server to 7.2.4 and restarted the service")
    out = ai_assist.run(db, 1, forms.FORMS["resolve"], {"ticket": thread}, {"code": "", "notes": ""},
                        wanted={"code", "notes"}, ticket_id=999)
    assert "kb_match" not in out
    assert not [s for s in out["suggestions"] if s.get("source") == "knowledge base"]
    assert ai_assist.used_line(thread, out) == "Used: subject, description, 1 note, KB: no match"


def test_kb_confidence_comes_from_the_match_and_replies_are_plural(db, ai):
    from grc.modules.helpdesk_native import ai_kb_first
    text = "Printer paper jam on 3rd floor. The 3rd floor printer jams on every page"
    s = ai_kb_first._score("Printer paper jam 3rd floor", text)
    assert s >= 0.75 and ai_kb_first.confidence("Printer paper jam 3rd floor", text, s) < 0.95
    assert ai_kb_first._score("Installation", "install the patched redis-server package") == 0.0
    assert ai_assist.used_line("Subject: x\nRequester: a\nAgent reply: b", None) == "Used: subject, 2 replies"
