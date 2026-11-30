"""KB-article attachment gate (pure — no DB / FS): who may upload, list and
download a knowledge-base article's files."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from grc.modules.helpdesk_native import attachments, kb


def _setup(monkeypatch, *, status, perms, is_agent=False, exists=True):
    article = SimpleNamespace(id=7, status=status)
    monkeypatch.setattr(kb, "_get_article", lambda db, tid, name: article if exists else None)
    monkeypatch.setattr(kb, "_is_agent", lambda db, tid, email: is_agent)
    monkeypatch.setattr(attachments, "_has_perm", lambda db, user, perm: perm in perms)
    return article


USER = SimpleNamespace(email="u@example.com")


def _gate(write):
    return attachments._gate_article(None, 1, USER, "7", write=write)


def _status_of(write):
    with pytest.raises(HTTPException) as e:
        _gate(write)
    return e.value.status_code


def test_unknown_article_is_404(monkeypatch):
    _setup(monkeypatch, status="Published", perms={"helpdesk:kb:author"}, exists=False)
    assert _status_of(True) == 404
    assert _status_of(False) == 404


def test_upload_needs_kb_author(monkeypatch):
    art = _setup(monkeypatch, status="Draft", perms={"helpdesk:kb:author"})
    assert _gate(True) is art
    _setup(monkeypatch, status="Published", perms={"helpdesk:kb:view"}, is_agent=True)
    assert _status_of(True) == 403


def test_portal_requester_reads_only_published(monkeypatch):
    art = _setup(monkeypatch, status="Published", perms={"helpdesk:requests:view_own"})
    assert _gate(False) is art
    for st in ("Draft", "Archived"):
        _setup(monkeypatch, status=st, perms={"helpdesk:requests:view_own"})
        assert _status_of(False) == 403


def test_agent_reads_drafts(monkeypatch):
    art = _setup(monkeypatch, status="Draft", perms={"helpdesk:kb:view"}, is_agent=True)
    assert _gate(False) is art


def test_no_kb_or_portal_perm_is_403(monkeypatch):
    _setup(monkeypatch, status="Published", perms=set(), is_agent=True)
    assert _status_of(False) == 403
