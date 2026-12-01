"""ai-kb: AI knowledge capture on resolve, the review queue, AI KB suggestions with keyword
fallback, agent assist. The LLM is mocked (kb_ai._complete); no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ai-kb")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AuditLog, GRCUser, HDArticle, HDArticleCategory, HDArticleVersion, HDCommunication, HDContact,
                        HDKBCapture, HDKBCaptureSettings, HDRcaSettings, HDTicket, HDTicketComment, HDTicketKBLink)
from grc.modules.helpdesk_native import agent_assist, kb_ai, kb_capture, kb_draft, kb_suggest
from grc.modules.helpdesk_native import common, router as hd_router

PII = ("jane.doe@corp.com", "415 555 0199", "Jane", "Doe")


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDArticle, HDArticleCategory, HDTicketKBLink, HDCommunication, HDTicketComment, HDContact,
              GRCUser, AuditLog, HDKBCapture, HDKBCaptureSettings, HDRcaSettings,
              HDArticleVersion):  # r18: every article save writes a version
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDArticleCategory(id=1, tenant_id=1, category_name="Network"),
        HDArticleCategory(id=2, tenant_id=1, category_name="Email"),
        HDArticleCategory(id=3, tenant_id=2, category_name="Other tenant's"),
        HDContact(tenant_id=1, first_name="Jane", last_name="Doe", email_id="jane.doe@corp.com",
                  mobile_no="+1 415 555 0199"),
        HDTicket(id=1, tenant_id=1, subject="VPN drops every hour", status_category="Resolved",
                 raised_by="jane.doe@corp.com", assigned_agent="agent@x",
                 description="<p>Hi, Jane Doe here (+1 415 555 0199). The VPN drops every hour.</p>",
                 resolution_code="Solved (permanently)", resolution_details="Raised the DHCP lease to 8h."),
        HDTicket(id=2, tenant_id=1, subject="Printer jam", status_category="Resolved",
                 resolution_code="Solved (permanently)", resolution_details="Cleared it."),
        HDTicket(id=3, tenant_id=1, subject="Dup of VPN", status_category="Resolved", resolution_code="Duplicate"),
        HDTicket(id=4, tenant_id=1, subject="Open one", status_category="Open"),
        HDCommunication(tenant_id=1, reference_ticket_id=1, sent_or_received="Received",
                        sender="jane.doe@corp.com", content="Still dropping, mail me at jane.doe@corp.com"),
        HDCommunication(tenant_id=1, reference_ticket_id=1, sent_or_received="Sent", sender="agent@x",
                        content="Checking the DHCP lease on the VPN concentrator."),
        HDTicketComment(tenant_id=1, reference_ticket_id=1, content="Lease was 1h, matches the drops."),
        HDCommunication(tenant_id=1, reference_ticket_id=3, sent_or_received="Sent", sender="agent@x", content="dup"),
    ])
    s.commit()
    yield s
    s.close()


class FakeAI:
    """Stands in for kb_ai._complete: records each prompt, answers by schema name."""

    def __init__(self, answers):
        self.answers, self.prompts = answers, []

    def __call__(self, db, tid, system, user, name, schema, timeout):
        self.prompts.append(user)
        answer = self.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer(user) if callable(answer) else answer


ARTICLE = {"title": "VPN disconnects every hour", "symptoms": "The VPN drops once an hour.",
           "cause": "The DHCP lease on the VPN pool was one hour.",
           "steps": ["Open the VPN concentrator DHCP settings", "Set the lease time to 8 hours", "Reconnect"],
           "category": "Network", "tags": ["VPN", "dhcp"]}


@pytest.fixture
def ai(monkeypatch):
    fake = FakeAI({"kb_article": ARTICLE})
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    return fake


# ─── capture on resolve ─────────────────────────────────────────────────────
def _draft_mode(db):
    """These tests cover the "Draft for review" mode (the default is publish_internal since rd-rca-kb)."""
    db.add(HDKBCaptureSettings(tenant_id=1, mode="draft"))
    db.commit()


def test_resolve_event_captures_an_ai_draft_linked_to_the_ticket(db, ai, monkeypatch):
    _draft_mode(db)
    monkeypatch.setattr(kb_capture, "_spawn", lambda fn, *a: fn(*a))  # run the background worker inline
    kb_capture.on_event(db, 1, "ticket_resolved", db.get(HDTicket, 1))
    db.expire_all()
    row = db.query(HDKBCapture).one()
    a = db.get(HDArticle, row.article_id)
    assert (row.state, row.ticket_id, row.tags) == ("drafted", 1, ["dhcp", "vpn"])
    assert (a.status, a.title, a.category_id, a.author) == ("Draft", "VPN disconnects every hour", 1, "agent@x")
    assert "## Symptoms" in a.content and "1. Open the VPN concentrator" in a.content and "ticket #1" in a.content
    assert db.query(HDTicketKBLink).filter_by(ticket_id=1, article_id=a.id).count() == 1
    assert "kb.capture.drafted" in {x for (x,) in db.query(AuditLog.action)}
    prompt = ai.prompts[0]
    assert "Raised the DHCP lease" in prompt and "Lease was 1h" in prompt and "Email, Network" in prompt and "Checking the DHCP lease" in prompt
    assert not any(p in prompt for p in PII), prompt  # masked before it left
    assert "Other tenant" not in prompt


def test_other_events_and_mode_off_capture_nothing(db, ai, monkeypatch):
    monkeypatch.setattr(kb_capture, "_spawn", lambda fn, *a: fn(*a))
    kb_capture.on_event(db, 1, "reply_added", db.get(HDTicket, 1))
    db.add(HDKBCaptureSettings(tenant_id=1, mode="off"))
    db.commit()
    kb_capture.on_event(db, 1, "ticket_resolved", db.get(HDTicket, 1))
    assert db.query(HDKBCapture).count() == 0 and ai.prompts == []


def test_stored_article_never_holds_requester_personal_data(db, monkeypatch):
    leaky = dict(ARTICLE, symptoms="Jane Doe (jane.doe@corp.com, +1 415 555 0199) loses the VPN on 2026-11-28.",
                 steps=["Call Jane on 415-555-0199", "Raise the lease"])
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", FakeAI({"kb_article": leaky}))
    row = kb_capture.capture(db, 1, 1)
    content = db.get(HDArticle, row.article_id).content
    assert not any(p.lower() in content.lower() for p in PII), content
    assert "2026-11-28" in content  # a date is not a phone number


def test_one_article_per_ticket(db, ai):
    first = kb_capture.capture(db, 1, 1)
    again = kb_capture.capture(db, 1, 1)
    assert again.id == first.id and db.query(HDArticle).count() == 1 and len(ai.prompts) == 1
    # the agent's own "Create KB article" button opens the same draft instead of a second one
    assert kb_draft.create_draft(db, 1, "1", "agent@x")["existing"] is True
    assert db.query(HDArticle).count() == 1


def test_trivial_tickets_are_skipped_with_a_reason(db, ai):
    assert kb_capture.capture(db, 1, 2).reason.startswith("Fewer than 1 agent reply")  # no agent reply
    assert "Duplicate" in kb_capture.capture(db, 1, 3).reason
    assert kb_capture.capture(db, 1, 4) is None  # not resolved
    assert db.query(HDArticle).count() == 0 and ai.prompts == []


def test_no_ai_skips_capture_but_the_manual_button_still_drafts(db, monkeypatch):
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)
    row = kb_capture.capture(db, 1, 1)
    assert (row.state, row.reason, row.article_id) == ("skipped", kb_ai.OFF_NOTE, None)
    res = kb_draft.create_draft(db, 1, "1", "agent@x")
    content = db.get(HDArticle, int(res["article"])).content
    assert res["ai"] is False and "## Symptom" in content and "VPN drops every hour" in content
    assert not any(p in content for p in PII), content  # the template is masked too


def test_ai_failure_is_recorded_and_retry_captures(db, monkeypatch):
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", FakeAI({"kb_article": kb_ai.AIError("The AI service did not answer (Timeout)")}))
    row = kb_capture.capture(db, 1, 1)
    assert row.state == "failed" and "Timeout" in row.reason and db.query(HDArticle).count() == 0
    monkeypatch.setattr(kb_ai, "_complete", FakeAI({"kb_article": ARTICLE}))
    assert kb_capture.capture(db, 1, 1, force=True, actor="author@x").state == "drafted"


def test_auto_publish_only_when_the_agent_ticked_publish(db, ai):
    assert kb_capture.request_publish(db, 1, "4", "author@x") is False  # draft mode: nothing to request
    db.add(HDKBCaptureSettings(tenant_id=1, mode="auto_publish", min_agent_replies=0, skip_codes=[]))
    db.commit()
    assert kb_capture.request_publish(db, 1, "4", "author@x") is True
    t = db.get(HDTicket, 4)
    t.status_category, t.resolution_details = "Resolved", "Replaced the toner."
    db.commit()
    row = kb_capture.capture(db, 1, 4)
    assert row.state == "published" and row.reviewed_by == "author@x"
    assert db.get(HDArticle, row.article_id).status == "Published"
    unticked = kb_capture.capture(db, 1, 2)  # resolved without the tick: stays a draft for review
    assert db.get(HDArticle, unticked.article_id).status == "Draft"


def test_a_refused_resolve_drops_the_publish_request(db):
    db.add(HDKBCaptureSettings(tenant_id=1, mode="auto_publish"))
    db.commit()
    kb_capture.request_publish(db, 1, "4", "author@x")
    kb_capture.drop_request(db, 1, "4")
    assert db.query(HDKBCapture).count() == 0


# ─── review queue ───────────────────────────────────────────────────────────
def test_review_queue_publish_with_edits_and_discard(db, ai):
    _draft_mode(db)
    kb_capture.capture(db, 1, 1)
    queue = kb_capture.list_captured(db, 1, "review")
    item = queue["items"][0]
    assert item["status"] == "review" and item["ticket"]["subject"] == "VPN drops every hour"
    assert item["article"]["category"] == "Network" and queue["counts"]["review"] == 1
    row = db.get(HDKBCapture, item["id"])
    kb_capture.publish(db, 1, row, "author@x", {"title": "Fix hourly VPN drops"})
    a = db.get(HDArticle, row.article_id)
    assert (a.status, a.title) == ("Published", "Fix hourly VPN drops")
    assert kb_capture.list_captured(db, 1, "published")["counts"] == {"review": 0, "published": 1, "skipped": 0}
    with pytest.raises(HTTPException) as e:
        kb_capture.discard(db, 1, row, "author@x")  # a published article is archived, not discarded
    assert e.value.status_code == 400

    db.get(HDTicket, 2).resolution_details = "Cleared it."
    db.add(HDTicketComment(tenant_id=1, reference_ticket_id=2, content="jam in tray 2"))
    db.commit()
    second = kb_capture.capture(db, 1, 2)
    art_id = second.article_id
    kb_capture.discard(db, 1, second, "author@x")
    assert db.get(HDArticle, art_id) is None and db.query(HDTicketKBLink).filter_by(article_id=art_id).count() == 0
    assert second.state == "discarded" and kb_capture.list_captured(db, 1, "skipped")["counts"]["skipped"] == 1
    assert {"kb.capture.publish", "kb.capture.discard"} <= {x for (x,) in db.query(AuditLog.action)}


def test_queue_is_tenant_scoped(db, ai):
    kb_capture.capture(db, 1, 1)
    assert kb_capture.list_captured(db, 2, "review")["items"] == []
    with pytest.raises(HTTPException):
        kb_capture._get_row(db, 2, db.query(HDKBCapture).one().id)


def test_settings_validate_and_audit(db, monkeypatch):
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)
    assert kb_capture.settings_dict(db, 1)["mode"] == "publish_internal"  # default before anything is saved
    with pytest.raises(HTTPException):
        kb_capture.save_settings(db, 1, kb_capture.SettingsBody(mode="draft", skip_codes=["Spam!"]), "admin@x")
    out = kb_capture.save_settings(db, 1, kb_capture.SettingsBody(mode="auto_publish", min_agent_replies=2,
                                                                  skip_codes=["Duplicate"]), "admin@x")
    assert (out["mode"], out["min_agent_replies"], out["skip_codes"], out["ai"]) == ("auto_publish", 2, ["Duplicate"], False)
    assert db.query(AuditLog).filter_by(action="kb.capture.settings").count() == 1


# ─── suggestions ────────────────────────────────────────────────────────────
def _published(db):
    db.add_all([
        HDArticle(id=10, tenant_id=1, title="Reset your password", status="Published",
                  content="Use the self-service portal to reset a forgotten password."),
        HDArticle(id=11, tenant_id=1, title="VPN keeps disconnecting", status="Published", content="DHCP lease."),
        HDArticle(id=12, tenant_id=1, title="VPN draft", status="Draft", content="secret draft"),
        HDArticle(id=13, tenant_id=2, title="VPN other tenant", status="Published", content="x"),
    ])
    db.commit()


def test_suggestions_fall_back_to_keyword_search_without_ai(db, monkeypatch):
    _published(db)
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)
    out = kb_suggest.for_text(db, 1, "my vpn is disconnecting", "1:7")
    assert out["ai"] is False and [a["name"] for a in out["articles"]] == ["11"]
    agent = kb_suggest.for_ticket(db, 1, db.get(HDTicket, 1))
    assert agent["ai"] is False and [a["name"] for a in agent["suggestions"]] == ["11"]


def test_ticket_suggestions_need_a_shared_term(db, monkeypatch):
    """rd-flows: the ranker fills its top N; on the ticket page an article must share a meaningful term."""
    _published(db)
    monkeypatch.setattr(kb_ai, "rank", lambda *a, **k: [{"name": "11", "title": "VPN keeps disconnecting"},
                                                       {"name": "10", "title": "Reset your password"}])
    t = db.get(HDTicket, 1)
    t.subject, t.description = "VPN drops every hour", None
    db.commit()
    assert [a["name"] for a in kb_suggest.for_ticket(db, 1, t)["suggestions"]] == ["11"]


def test_ai_reranks_by_meaning_published_only(db, monkeypatch):
    _published(db)
    fake = FakeAI({"kb_matches": {"matches": [{"id": 10, "reason": "Forgotten password is a login problem"},
                                              {"id": 12, "reason": "draft"}, {"id": 13, "reason": "foreign"}]}})
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    out = kb_suggest.for_text(db, 1, "I can't sign in, forgot my password, call me on +44 20 7946 0958", "1:8")
    # r13: the requester never sees the AI's own words, only the article's first sentence
    assert out["ai"] is True and [(a["name"], a.get("reason"), a["summary"]) for a in out["articles"]] == \
        [("10", None, "Use the self-service portal to reset a forgotten password.")]
    assert "7946" not in fake.prompts[0] and "[10]" in fake.prompts[0] and "secret draft" not in fake.prompts[0]


def test_ai_failure_falls_back_to_keyword(db, monkeypatch):
    _published(db)
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", FakeAI({"kb_matches": kb_ai.AIError("down")}))
    out = kb_suggest.for_text(db, 1, "vpn disconnecting again", "1:9")
    assert out["ai"] is False and [a["name"] for a in out["articles"]] == ["11"]


def test_embeddings_rank_when_the_tenant_has_them(db, monkeypatch):
    _published(db)
    from grc.modules.helpdesk_native.rca.memory import embeddings, settings as memory_settings
    monkeypatch.setattr(memory_settings, "load", lambda tid: memory_settings.MemorySettings(embeddings=True))
    monkeypatch.setattr(memory_settings, "embedding_model", lambda tid, s: "emb-1")
    monkeypatch.setattr(embeddings, "query_vector", lambda tid, text: ("emb-1", [1.0, 0.0]))
    vec = {"Reset your password": [0.9, 0.1], "VPN keeps disconnecting": [0.0, 1.0]}
    monkeypatch.setattr(embeddings, "embed_texts", lambda tid, texts: ("emb-1", [vec[t.split("\n")[0]] for t in texts]))
    assert kb_ai._embedding_rank(db, 1, "cannot log in", kb_ai._published(db, 1, set()), 5) == \
        [(10, "Close in meaning (0.99)")]


def test_portal_ai_budget_per_user(monkeypatch):
    monkeypatch.setattr(kb_ai, "MAX_CALLS_PER_MINUTE", 2)
    assert [kb_ai.allow("t:u1") for _ in range(3)] == [True, True, False]
    assert kb_ai.allow("t:u2") is True


def test_phone_mask_keeps_dates_and_addresses():
    m = kb_ai._PHONE.sub(kb_ai._phone, "ring +44 20 7946 0958 or (415) 555-0199 on 2026-11-28 from 10.20.30.40")
    assert m == "ring [PHONE] or [PHONE] on 2026-11-28 from 10.20.30.40"


# ─── agent assist ───────────────────────────────────────────────────────────
def test_reply_draft_cites_only_the_articles_it_was_given(db, monkeypatch):
    _published(db)
    fake = FakeAI({"kb_matches": {"matches": [{"id": 11, "reason": "same symptom"}]},
                   "reply_draft": {"reply": "Hello, Jane: please reconnect after we raised the lease.",
                                   "used_articles": [11, 12, 999]}})
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    out = agent_assist.draft_reply(db, 1, "1")
    assert [a["name"] for a in out["articles"]] == ["11"] and "Jane" not in out["reply"]
    assert "DHCP lease." in fake.prompts[-1] and not any(p in fake.prompts[-1] for p in PII)
    assert out["basis"] == "knowledge base"


def test_reply_draft_with_no_matching_article_is_labelled_an_ai_draft(db, monkeypatch):
    """owner #28: KB first; when no article is used the draft says it is the AI's own."""
    _published(db)
    fake = FakeAI({"kb_matches": {"matches": []},
                   "reply_draft": {"reply": "Hello, please restart the router and tell us if it persists.", "used_articles": []}})
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    out = agent_assist.draft_reply(db, 1, "1")
    assert out["articles"] == [] and out["basis"] == "ai" and out["reply"].startswith("Hello")


def test_summary_and_reply_need_ai(db, monkeypatch):
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)
    with pytest.raises(HTTPException) as e:
        agent_assist.summarise(db, 1, "1")
    assert e.value.status_code == 503 and e.value.detail == kb_ai.OFF_NOTE
    with pytest.raises(HTTPException) as e:
        agent_assist.summarise(db, 2, "1")  # another tenant's ticket looks missing
    assert e.value.status_code == 404


def test_summary_masks_the_thread(db, monkeypatch):
    fake = FakeAI({"ticket_summary": {"summary": "VPN drops hourly.", "needs": "A stable VPN.",
                                      "done": "Lease checked.", "next_step": "Confirm with the user."}})
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    assert agent_assist.summarise(db, 1, "1")["next_step"] == "Confirm with the user."
    assert not any(p in fake.prompts[0] for p in PII)


# ─── RBAC ───────────────────────────────────────────────────────────────────
def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_every_route_is_gated():
    assert common.require_kb_author in _deps("/helpdesk/kb/captured/{capture_id}/publish", "POST")
    assert common.require_kb_author in _deps("/helpdesk/kb/captured/{capture_id}/discard", "POST")
    assert common.require_kb_author in _deps("/helpdesk/kb/captured/{capture_id}/retry", "POST")
    assert common.require_kb_view in _deps("/helpdesk/kb/captured", "GET")
    assert common.require_settings_manage in _deps("/helpdesk/kb/capture-settings", "PUT")
    assert kb_capture.require_capture_view in _deps("/helpdesk/kb/capture-settings", "GET")
    assert common.require_requester in _deps("/helpdesk/portal/kb/suggest", "POST")
    assert common.require_view in _deps("/helpdesk/tickets/{name}/ai/summary", "POST")
    assert common.require_edit in _deps("/helpdesk/tickets/{name}/ai/reply-draft", "POST")
    assert common.require_edit in _deps("/helpdesk/tickets/{name}/ai/reply-draft/used", "POST")


def test_review_card_shows_a_plain_text_excerpt_of_the_draft():
    assert kb_capture._excerpt("<h2>Fix</h2><p>Restart the <b>VPN</b> client &amp; sign in.</p>") \
        .startswith("Fix") and "&amp;" not in kb_capture._excerpt("<p>a &amp; b</p>")
    assert kb_capture._excerpt("## Steps\n1. **Open** settings") == "Steps 1. Open settings"
    long = kb_capture._excerpt("word " * 200)
    assert len(long) <= kb_capture.EXCERPT_CHARS + 1 and long.endswith("…")
    assert kb_capture._excerpt(None) == ""


# ─── rd-rca-kb: agents-only knowledge until one portal approval ───────────────
from grc.models import HDAgent, HDArticleFeedback, HDAttachment  # noqa: E402
from grc.modules.helpdesk_native import kb  # noqa: E402


def _agents(db):
    for m in (HDAgent, HDArticleFeedback, HDAttachment):
        m.__table__.create(db.get_bind(), checkfirst=True)
    db.add(HDAgent(tenant_id=1, user="agent@x", agent_name="Agent"))
    db.commit()


def _portal_ids(db):
    return {a["name"] for a in kb.list_articles(db, 1)["articles"]}


def test_default_capture_publishes_for_agents_only(db, ai):
    row = kb_capture.capture(db, 1, 1)
    a = db.get(HDArticle, row.article_id)
    assert (row.state, a.status, a.visibility) == ("published", "Published", "internal")
    item = kb_capture.list_captured(db, 1, "review")["items"][0]
    assert item["status"] == "portal_review"  # listed under To review, awaiting portal approval
    assert "kb.capture.publish_internal" in {x for (x,) in db.query(AuditLog.action)}
    assert kb_draft.create_draft(db, 1, "1", "agent@x")["existing"] is True  # no second article


def test_internal_articles_stay_off_every_requester_read(db, ai):
    _agents(db)
    row = kb_capture.capture(db, 1, 1)
    aid = str(row.article_id)
    db.add(HDArticle(id=50, tenant_id=1, title="Old VPN article", status="Published", content="vpn dhcp lease",
                     category_id=1, visibility=None))  # pre-column article: reads as public
    db.commit()
    assert aid not in _portal_ids(db) and "50" in _portal_ids(db)
    assert aid in {a["name"] for a in kb.list_articles(db, 1, include_internal=True)["articles"]}
    assert aid in {a["name"] for a in kb.list_articles(db, 1, published_only=False)["articles"]}  # agent console
    with pytest.raises(HTTPException) as e:
        kb.get_article(db, 1, aid, "requester@corp.com")
    assert e.value.status_code == 403
    assert kb.get_article(db, 1, aid, "agent@x")["visibility"] == "internal"
    assert [a["name"] for a in kb_ai.keyword(db, 1, "VPN DHCP lease")] == ["50"]  # portal search / deflection
    assert aid in {a["name"] for a in kb_ai.keyword(db, 1, "VPN DHCP lease", include_internal=True)}
    assert [a["name"] for a in kb_suggest.for_text(db, 1, "VPN DHCP lease", "1:9")["articles"]] == ["50"]
    cat = kb.get_categories(db, 1, include_internal=False)["categories"][0]
    assert cat["article_count"] == 1
    assert [a["name"] for a in kb.get_category_articles(db, 1, "1", include_internal=False)["articles"]] == ["50"]


def test_approve_for_portal_makes_it_public_and_discard_is_allowed_before(db, ai):
    row = kb_capture.capture(db, 1, 1)
    kb_capture.publish(db, 1, row, "author@x", {"title": "Fix hourly VPN drops"})
    a = db.get(HDArticle, row.article_id)
    assert (a.status, a.visibility, a.title) == ("Published", "public", "Fix hourly VPN drops")
    assert str(a.id) in _portal_ids(db)
    assert kb_capture.list_captured(db, 1, "published")["items"][0]["status"] == "published"
    assert "kb.capture.approve_portal" in {x for (x,) in db.query(AuditLog.action)}
    with pytest.raises(HTTPException):
        kb_capture.discard(db, 1, row, "author@x")  # public now: archive, not discard

    db.add(HDTicketComment(tenant_id=1, reference_ticket_id=2, content="jam in tray 2"))
    db.commit()
    second = kb_capture.capture(db, 1, 2)
    art_id = second.article_id
    assert db.get(HDArticle, art_id).visibility == "internal"
    kb_capture.discard(db, 1, second, "author@x")  # agents-only capture: may still be discarded
    assert db.get(HDArticle, art_id) is None


def test_old_modes_stay_selectable(db):
    for mode in ("off", "draft", "auto_publish", "publish_internal"):
        assert kb_capture.save_settings(db, 1, kb_capture.SettingsBody(mode=mode), "admin@x")["mode"] == mode
