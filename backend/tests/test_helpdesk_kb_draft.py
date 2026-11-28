"""KB article from a resolved ticket (night-a): a Draft pre-filled from the ticket, linked
to it, audited; refused before resolution and for another tenant's ticket."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-kbdraft")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, HDArticle, HDTicket, HDTicketKBLink
from grc.modules.helpdesk_native import kb_draft


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDArticle, HDTicketKBLink, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDTicket(id=1, tenant_id=1, subject="VPN drops hourly", status_category="Resolved",
                 description="<p>Users lose <b>VPN</b> every hour</p>", resolution_code="Solved (permanently)",
                 resolution_details="Raised the DHCP lease time to 8h."),
        HDTicket(id=2, tenant_id=1, subject="Still open", status_category="Open"),
        HDTicket(id=3, tenant_id=2, subject="Other tenant", status_category="Resolved"),
    ])
    s.commit()
    yield s
    s.close()


def test_resolved_ticket_becomes_a_linked_draft(db):
    res = kb_draft.create_draft(db, 1, "1", "agent@x")
    a = db.get(HDArticle, int(res["article"]))
    assert (a.tenant_id, a.title, a.status, a.author) == (1, "VPN drops hourly", "Draft", "agent@x")
    assert "## Symptom" in a.content and "Users lose VPN every hour" in a.content
    assert "<b>" not in a.content  # email HTML is flattened for the Markdown editor
    assert "## Resolution (Solved (permanently))" in a.content and "DHCP lease time" in a.content
    assert "ticket #1" in a.content
    link = db.query(HDTicketKBLink).one()
    assert (link.ticket_id, link.article_id, link.tenant_id) == (1, a.id, 1)
    assert {x for (x,) in db.query(AuditLog.action)} == {"kb.article.draft_from_ticket", "ticket.kb_link.add"}


def test_unresolved_or_foreign_ticket_is_refused(db):
    for name, code in (("2", 400), ("3", 404), ("99", 404)):
        with pytest.raises(HTTPException) as e:
            kb_draft.create_draft(db, 1, name)
        assert e.value.status_code == code
    assert db.query(HDArticle).count() == 0


def test_empty_ticket_still_gives_an_editable_outline():
    t = HDTicket(id=9, subject="x")
    body = kb_draft.draft_content(t)
    assert "_Describe what the user sees._" in body and "_Describe the fix step by step._" in body


def test_second_call_returns_the_existing_draft(db):
    first = kb_draft.create_draft(db, 1, "1", "agent@x")
    again = kb_draft.create_draft(db, 1, "1", "other@x")
    assert again == {"ok": True, "article": first["article"], "existing": True}
    assert db.query(HDArticle).count() == 1 and db.query(HDTicketKBLink).count() == 1
    db.get(HDArticle, int(first["article"])).status = "Published"  # once published, a fresh draft may be made
    db.commit()
    assert kb_draft.create_draft(db, 1, "1", "agent@x")["article"] != first["article"]
