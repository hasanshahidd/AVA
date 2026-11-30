"""Who may read a KB article (rd-rca-kb, owner decision B).

``HDArticle.visibility``: ``public`` (agents, and requesters on the portal once Published) or ``internal``
(agents only). NULL reads as public, so articles from before the column stay where they were.

Knowledge captured from a resolved ticket in the default capture mode (``publish_internal``) is published as
internal at once, so agents can use it straight away; one KB author's "Approve for portal" (the capture's
publish, ``kb_capture.publish``) makes it public. Every requester-facing read (the portal list, read-one,
feedback, search, "while you type" deflection, category pages, article files) reads public articles only;
the agent console, its search and the ticket's suggestions read both.
"""
from __future__ import annotations

import re

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import HDArticle, HDArticleCategory

PUBLIC, INTERNAL = "public", "internal"
VISIBILITIES = (PUBLIC, INTERNAL)
# r13: how to use the platform itself (raise a ticket from a vulnerability, verify a fix by re-scan) and
# agent/admin guides are for the support team; a requester asking for access must never be offered them.
AGENT_ONLY_CATEGORY = re.compile(r"platform how[\s-]*to|agent guide|admin guide|agents? only", re.IGNORECASE)


def agent_only_category(name) -> bool:
    return bool(AGENT_ONLY_CATEGORY.search(name or ""))


def enforce(db: Session, article) -> None:
    """An article filed under an agents-only category is internal, whatever the form sent."""
    if article.category_id is None:
        return
    name = db.query(HDArticleCategory.category_name).filter(HDArticleCategory.id == article.category_id).scalar()
    if agent_only_category(name):
        article.visibility = INTERNAL


def heal(db: Session, tid: int) -> int:
    """Boot heal (idempotent): every article in an agents-only category becomes internal. Commits."""
    cats = [c.id for c in db.query(HDArticleCategory.id, HDArticleCategory.category_name)
            .filter(HDArticleCategory.tenant_id == tid).all() if agent_only_category(c.category_name)]
    if not cats:
        return 0
    rows = (db.query(HDArticle).filter(HDArticle.tenant_id == tid, HDArticle.category_id.in_(cats),
                                       public_only()).all())
    for a in rows:
        a.visibility = INTERNAL
    db.commit()
    return len(rows)


def is_public(article) -> bool:
    return (getattr(article, "visibility", None) or PUBLIC) != INTERNAL


def requester_may_read(article) -> bool:
    """A requester (not an agent) reads a Published, public article only."""
    return article.status == "Published" and is_public(article)


def public_only():
    """The query filter for requester-facing reads."""
    return or_(HDArticle.visibility.is_(None), HDArticle.visibility != INTERNAL)
