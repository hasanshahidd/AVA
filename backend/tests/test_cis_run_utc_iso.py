"""CIS run times leave the API with an explicit UTC offset."""
from datetime import datetime, timedelta, timezone

from grc.modules.compliance_plugins.services.utc_iso import utc_iso


def test_naive_utc_gets_the_utc_offset():
    assert utc_iso(datetime(2026, 11, 28, 21, 15, 55)) == "2026-11-28T21:15:55+00:00"


def test_aware_time_is_converted_to_utc_not_relabelled():
    pkt = timezone(timedelta(hours=5))
    assert utc_iso(datetime(2026, 11, 29, 2, 15, 55, tzinfo=pkt)) == "2026-11-28T21:15:55+00:00"


def test_none_stays_none():
    assert utc_iso(None) is None


def test_note_times_carry_the_utc_offset():
    from grc.routers.entity_extras_router import NoteOut
    out = NoteOut(id=1, body="x", created_at=datetime(2026, 11, 28, 21, 15, 55)).model_dump_json()
    assert "2026-11-28T21:15:55Z" in out or "2026-11-28T21:15:55+00:00" in out
