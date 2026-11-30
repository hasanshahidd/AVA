"""Portal "Rate this request" (rd-forms): a requester rates their own resolved request on the tenant's
feedback options; re-rating overwrites; cancelled requests (by the requester or ended Cancelled/Rejected
by an agent) cannot be rated."""
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-portal-rating")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDTicket, HDTicketActivity, HDTicketFeedbackOption
from grc.modules.helpdesk_native import csat_followup, portal


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketFeedbackOption, HDTicketActivity):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketFeedbackOption(tenant_id=1, label="Bad", rating=0.2),
               HDTicketFeedbackOption(tenant_id=1, label="Great", rating=1.0),
               HDTicketFeedbackOption(tenant_id=2, label="Other tenant", rating=1.0)])
    s.add(HDTicket(id=1, tenant_id=1, subject="VPN", raised_by="req@x", status_category="Resolved"))
    s.commit()
    monkeypatch.setattr(portal, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(portal, "_own_ticket", lambda _db, tid, name, email: _db.get(HDTicket, int(name)))
    s.followups = []
    monkeypatch.setattr(csat_followup, "maybe_open_followup", lambda *a, **k: s.followups.append(a[2].id))
    yield s
    s.close()


def _rate(db, rating, comment=None):
    return portal.submit_feedback("1", portal.FeedbackSubmit(rating=rating, comment=comment), db=db, email="req@x", _=True)


def test_rating_is_stored_on_the_matching_option_and_rerating_overwrites(db):
    assert _rate(db, 1.0, "  quick fix  ")["ok"] is True
    t = db.get(HDTicket, 1)
    great = db.query(HDTicketFeedbackOption).filter_by(tenant_id=1, label="Great").one()
    assert (t.feedback_rating, t.feedback_id, t.feedback_extra) == (1.0, great.id, "quick fix")
    _rate(db, 0.2)
    assert (t.feedback_rating, t.feedback_extra) == (0.2, None)
    assert db.followups == [1, 1]  # the low-CSAT follow-up check runs on every rating


def test_only_a_resolved_request_can_be_rated(db):
    db.get(HDTicket, 1).status_category = "Open"
    db.commit()
    with pytest.raises(HTTPException) as e:
        _rate(db, 1.0)
    assert e.value.status_code == 400 and db.get(HDTicket, 1).feedback_rating is None


@pytest.mark.parametrize("cancel", [{"resolution_code": "Cancelled by requester"}, {"cancelled_on": datetime(2026, 11, 1)}])
def test_a_cancelled_request_cannot_be_rated(db, cancel):
    t = db.get(HDTicket, 1)
    for k, v in cancel.items():
        setattr(t, k, v)
    db.commit()
    with pytest.raises(HTTPException) as e:
        _rate(db, 1.0)
    assert "cancelled" in e.value.detail and db.get(HDTicket, 1).feedback_rating is None


def test_feedback_options_are_the_tenants_enabled_ones_in_order(db):
    db.add(HDTicketFeedbackOption(tenant_id=1, label="Hidden", rating=0.6, disabled=True))
    db.commit()
    out = portal.portal_feedback_options(db=db, _=True)
    assert out == {"options": [{"rating": 0.2, "label": "Bad"}, {"rating": 1.0, "label": "Great"}]}


def test_the_rating_and_its_comment_reach_the_agent_timeline_and_ticket(db):
    """qa7 #7: the comment the portal promises the agent sees: a feedback event on the timeline + the detail field."""
    from grc.modules.helpdesk_native.common import ticket_detail
    _rate(db, 0.8, "Fixed fast, but the first reply was confusing")
    acts = [a.action for a in db.query(HDTicketActivity).filter_by(ticket_id=1)]
    assert acts == ['req@x rated this request 4/5: "Fixed fast, but the first reply was confusing"']
    assert ticket_detail(db.get(HDTicket, 1), {})["feedback_comment"] == "Fixed fast, but the first reply was confusing"
    _rate(db, 1.0)
    assert db.query(HDTicketActivity).filter_by(ticket_id=1).count() == 2  # a re-rating is its own event
