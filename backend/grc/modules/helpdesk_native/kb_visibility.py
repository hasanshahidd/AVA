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

from sqlalchemy import or_

from ...models import HDArticle

PUBLIC, INTERNAL = "public", "internal"
VISIBILITIES = (PUBLIC, INTERNAL)


def is_public(article) -> bool:
    return (getattr(article, "visibility", None) or PUBLIC) != INTERNAL


def requester_may_read(article) -> bool:
    """A requester (not an agent) reads a Published, public article only."""
    return article.status == "Published" and is_public(article)


def public_only():
    """The query filter for requester-facing reads."""
    return or_(HDArticle.visibility.is_(None), HDArticle.visibility != INTERNAL)
