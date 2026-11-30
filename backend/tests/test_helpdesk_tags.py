"""Ticket tags (night-a): add/remove on a ticket with audit, the list's one-query tag map,
and tag management (rename / recolour / delete) — all tenant-scoped."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-tags")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, HDTag, HDTicket, HDTicketActivity, HDTicketTag
from grc.modules.helpdesk_native import tags


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTag, HDTicketTag, HDTicketActivity, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicket(id=1, tenant_id=1, subject="VPN"), HDTicket(id=2, tenant_id=1, subject="Mail"),
               HDTicket(id=3, tenant_id=2, subject="Other tenant")])
    s.commit()
    monkeypatch.setattr(tags, "tenant_id", lambda _db: 1)
    yield s
    s.close()


def _labels(db, ticket_id):
    return [t["name"] for t in tags.serialize_ticket_tags(db, ticket_id)]


def test_add_and_remove_tags_logs_activity_and_audit(db):
    tags.update_tags(db, 1, "1", [{"name": " vpn ", "color": "Blue"}, {"name": "urgent"}], None, "a@x")
    assert _labels(db, 1) == ["urgent", "vpn"]
    assert db.query(HDTag).filter_by(name="vpn").one().color == "Blue"
    assert db.query(HDTag).filter_by(name="urgent").one().color == "Gray"  # default colour

    tags.update_tags(db, 1, "1", None, ["urgent"], "a@x")
    assert _labels(db, 1) == ["vpn"]
    assert db.query(HDTag).filter_by(name="urgent").count() == 1  # unlink keeps the master
    assert db.query(HDTicketActivity).count() == 2
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.tags").count() == 2

    # a no-op batch writes no activity or audit
    tags.update_tags(db, 1, "1", [{"name": "vpn"}], ["missing"], "a@x")
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.tags").count() == 2


def test_bad_labels_and_other_tenant_ticket_are_refused(db):
    for bad in ("", "   ", "x" * 141, None):
        with pytest.raises(HTTPException) as e:
            tags.update_tags(db, 1, "1", [{"name": bad}], None)
        assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        tags.update_tags(db, 1, "3", [{"name": "x"}], None)  # tenant 2's ticket
    assert e.value.status_code == 404
    assert _labels(db, 1) == []


def test_unknown_colour_falls_back_to_gray(db):
    tags.update_tags(db, 1, "1", [{"name": "odd", "color": "url(javascript:1)"}], None)
    assert db.query(HDTag).filter_by(name="odd").one().color == "Gray"


def test_tag_map_and_list_counts(db):
    tags.update_tags(db, 1, "1", [{"name": "vpn"}, {"name": "net"}], None)
    tags.update_tags(db, 1, "2", [{"name": "vpn"}], None)
    db.add(HDTag(tenant_id=2, name="secret"))
    db.commit()
    assert tags.tag_map(db, 1) == {1: ["net", "vpn"], 2: ["vpn"]}
    listed = {t["name"]: t["tickets"] for t in tags.list_tags(db=db, _=True)["tags"]}
    assert listed == {"net": 1, "vpn": 2}  # tenant 2's tag never shows


def test_rename_recolour_and_delete(db):
    tags.update_tags(db, 1, "1", [{"name": "vpn"}, {"name": "net"}], None)
    vpn = db.query(HDTag).filter_by(name="vpn").one()

    tags.edit_tag(db, 1, vpn.id, "remote-access", "Green", "admin@x")
    assert _labels(db, 1) == ["net", "remote-access"]  # links follow the rename
    assert db.get(HDTag, vpn.id).color == "Green"

    for name, color in (("net", None), (None, "Neon")):
        with pytest.raises(HTTPException) as e:
            tags.edit_tag(db, 1, vpn.id, name, color)
        assert e.value.status_code == 400

    tags.delete_tag(db, 1, vpn.id, "admin@x")
    assert _labels(db, 1) == ["net"]
    assert db.query(HDTicketTag).count() == 1
    assert [a for (a,) in db.query(AuditLog.action).filter(AuditLog.action.like("tag.%"))] == \
        ["tag.update", "tag.delete"]


def test_manage_other_tenant_tag_is_404(db):
    other = HDTag(tenant_id=2, name="theirs")
    db.add(other)
    db.commit()
    for call in (lambda: tags.edit_tag(db, 1, other.id, "mine", None),
                 lambda: tags.delete_tag(db, 1, other.id)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404
    assert db.get(HDTag, other.id).name == "theirs"
