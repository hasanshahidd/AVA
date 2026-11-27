"""sync_runner transcription fan-out: pulled transcripts become completed
committee meetings with draft minutes under the configured committee,
idempotently; no committee configured → stats only."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import CommitteeMeeting, GovernanceCommittee, MeetingMinutes
from grc.modules.connectors import sync_runner
from grc.modules.connectors.base import MeetingTranscript


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    GovernanceCommittee.__table__.metadata.create_all(eng, tables=[
        GovernanceCommittee.__table__, CommitteeMeeting.__table__, MeetingMinutes.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add(GovernanceCommittee(id=5, tenant_id=1, name="Risk Committee", committee_type="risk_committee"))
    s.commit()
    yield s
    s.close()


class _Adapter:
    def __init__(self, items=None, exc=None):
        self.items, self.exc = items or [], exc

    def fetch_transcripts(self, *, since=None, limit=50):
        if self.exc:
            raise self.exc
        return self.items


def _t(i):
    return MeetingTranscript(
        source_id=f"rec-{i}", title=f"Risk review {i}",
        started_at=datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc), ended_at=None,
        duration_minutes=45, attendees=["a@bank.test", "b@bank.test"],
        transcript_markdown="**Ana:**\nWe accept the risk.", summary="Accepted R-12.",
        action_items=["Ana to update the register"],
    )


def _conn(**cfg):
    return SimpleNamespace(id=1, tenant_id=1, category="transcribe", integration_type="zoom_transcripts",
                           provider_config=cfg, last_sync_at=None)


def test_transcripts_filed_as_meetings_with_minutes_idempotently(db):
    adapter = _Adapter([_t(1), _t(2)])
    r = sync_runner._sync_transcribe(adapter, _conn(committee_id="5"), db)
    assert r.success and r.items_pulled == 2 and r.details["minutes_created"] == 2
    m = db.query(CommitteeMeeting).filter_by(title="Risk review 1").one()
    assert m.committee_id == 5 and m.status == "completed"
    assert m.scheduled_date == datetime(2026, 11, 20, 9, 0)          # naive UTC column
    assert "## Summary\n\nAccepted R-12." in m.minutes.content
    assert "- Ana to update the register" in m.minutes.content
    assert m.minutes.status == "draft" and m.minutes.attendees == ["a@bank.test", "b@bank.test"]
    again = sync_runner._sync_transcribe(adapter, _conn(committee_id="5"), db)
    assert again.details["minutes_created"] == 0 and db.query(CommitteeMeeting).count() == 2


def test_no_or_foreign_committee_records_stats_only(db):
    for cfg in ({}, {"committee_id": "999"}, {"committee_id": "abc"}):
        r = sync_runner._sync_transcribe(_Adapter([_t(1)]), _conn(**cfg), db)
        assert r.success and r.items_pulled == 1 and r.details["minutes_created"] == 0
    assert db.query(CommitteeMeeting).count() == 0


def test_fetch_failure_is_a_clean_failed_result(db):
    r = sync_runner._sync_transcribe(_Adapter(exc=RuntimeError("Zoom: authentication rejected (401)")), _conn(), db)
    assert not r.success and r.errors == ["Zoom: authentication rejected (401)"]
