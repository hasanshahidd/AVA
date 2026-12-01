"""Portal knowledge-base-first (r13): an "Access Request" was offered "Raise a ticket from a vulnerability" with an
AI-invented line. Platform how-to articles are agents-only (boot heal + on save), the portal only suggests public
articles that share meaningful terms with the request, never an AI "reason", and shows the article's own first
sentence."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-portal-kb-first")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDArticle, HDArticleCategory, HDArticleVersion
from grc.modules.helpdesk_native import kb, kb_ai, kb_suggest, kb_visibility

T = 1
HOWTO = "## Purpose\nOpen a Help Desk ticket for a specific vulnerability finding so its remediation is tracked.\n\n**Remediation**\n- step"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDArticleCategory, HDArticle, HDArticleVersion):  # r18: every article save writes a version
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    howto = HDArticleCategory(tenant_id=T, category_name="CAIVA platform how-to")
    access = HDArticleCategory(tenant_id=T, category_name="Access")
    s.add_all([howto, access])
    s.flush()
    s.add_all([
        HDArticle(tenant_id=T, title="Raise a ticket from a vulnerability", category_id=howto.id, status="Published",
                  visibility="public", content=HOWTO),
        HDArticle(tenant_id=T, title="Request access to a shared folder", category_id=access.id, status="Published",
                  visibility="public", content="<h2>Steps</h2><p>Ask your manager to approve the <b>folder</b> access. Then wait.</p>"),
    ])
    s.commit()
    s.cats = {"howto": howto.id, "access": access.id}
    yield s
    s.close()


def _vis(db, title):
    return db.query(HDArticle).filter(HDArticle.title == title).one().visibility


def test_boot_heal_makes_platform_howto_internal_and_is_idempotent(db):
    assert kb_visibility.heal(db, T) == 1
    assert _vis(db, "Raise a ticket from a vulnerability") == "internal"
    assert _vis(db, "Request access to a shared folder") == "public"
    assert kb_visibility.heal(db, T) == 0


def test_saving_into_the_howto_category_stays_internal(db):
    kb.create_article(db, T, "a@x", {"title": "Verify a fix by re-scan", "category_id": db.cats["howto"],
                                     "status": "Published", "visibility": "public", "content": "x"})
    assert _vis(db, "Verify a fix by re-scan") == "internal"


def test_requester_list_hides_howto_after_heal(db):
    kb_visibility.heal(db, T)
    titles = [a["title"] for a in kb.list_articles(db, T)["articles"]]
    assert titles == ["Request access to a shared folder"]


@pytest.mark.parametrize("ai", [True, False])
def test_portal_suggestions_need_shared_terms_and_carry_no_ai_reason(db, monkeypatch, ai):
    refs = [kb_ai.article_ref(a, "Guides on raising a ticket for access requests") for a in db.query(HDArticle).all()]
    monkeypatch.setattr(kb_ai, "allow", lambda _k: True)
    monkeypatch.setattr(kb_ai, "rank", lambda *a, **k: refs if ai else None)
    monkeypatch.setattr(kb_ai, "keyword", lambda *a, **k: refs)
    got = kb_suggest.for_text(db, T, "Access Request", "1:1")
    assert [a["title"] for a in got["articles"]] == ["Request access to a shared folder"]
    assert got["ai"] is ai
    assert all("reason" not in a for a in got["articles"])
    assert got["articles"][0]["summary"] == "Ask your manager to approve the folder access."


def test_relevance_floor():
    assert not kb_suggest.portal_relevant("Raise a ticket from a vulnerability", "Access Request")
    assert kb_suggest.portal_relevant("Printer not printing", "My printer jams on every page")
    assert not kb_suggest.portal_relevant("Printer drivers", "Laptop screen flickering")
    # no title word: two shared words with the article's own first sentence are needed
    assert kb_suggest.portal_relevant("Connection drops", "vpn lease expires", "The VPN lease expires hourly.")
    assert not kb_suggest.portal_relevant("Connection drops", "vpn lease expires", "Check the VPN client.")
    assert kb_suggest.portal_relevant("Connect to the VPN from home", "vpn")  # a short search word still finds it


def test_summary_is_the_articles_own_first_sentence():
    assert kb_ai.summary(HOWTO) == "Open a Help Desk ticket for a specific vulnerability finding so its remediation is tracked."
    assert kb_ai.summary("") == ""
