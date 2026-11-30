"""Portal "Was this helpful?": a requester can rate only a Published article of their
tenant; re-voting updates their one row; agent stats count it."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-kb-feedback")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDAgent, HDArticle, HDArticleCategory, HDArticleFeedback, HDAttachment
from grc.modules.helpdesk_native import kb


class _U:
    email = "req@x"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDAgent, HDArticleCategory, HDArticle, HDArticleFeedback, HDAttachment):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDArticle(tenant_id=1, title="Reset VPN", status="Published", content="x"),
               HDArticle(tenant_id=1, title="Draft", status="Draft"),
               HDArticle(tenant_id=2, title="Other tenant", status="Published", content="y")])
    s.commit()
    monkeypatch.setattr(kb, "tenant_id", lambda db: 1)
    monkeypatch.setattr(kb, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def _vote(db, name, v):
    return kb.r_portal_feedback(name, kb.FeedbackBody(feedback=v), db=db, user=_U())


def test_requester_rates_published_article(db):
    assert _vote(db, "1", 1) == {"ok": True}
    assert _vote(db, "1", 2) == {"ok": True}  # changes the same row
    assert db.query(HDArticleFeedback).count() == 1
    assert kb.get_article_stats(db, 1, "1", "req@x") == {"views": 0, "likes": 0, "dislikes": 1}


@pytest.mark.parametrize("name,code", [("2", 403), ("3", 404)])
def test_cannot_rate_draft_or_other_tenant(db, name, code):
    with pytest.raises(HTTPException) as e:
        _vote(db, name, 1)
    assert e.value.status_code == code
    assert db.query(HDArticleFeedback).count() == 0
