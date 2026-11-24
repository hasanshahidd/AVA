"""SLA business hours run in local time (Asia/Karachi, UTC+5), timestamps are naive UTC."""
import os

os.environ.setdefault("SESSION_SECRET", "test-sla-tz")

from datetime import datetime, time
from types import SimpleNamespace as NS

from grc.modules.helpdesk_native import sla

PKT = sla._sla_tz()
# Mon-Fri 09:00-17:30 local
WD = {d: NS(start_time=time(9, 0), end_time=time(17, 30))
      for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")}


def test_default_timezone_is_karachi():
    assert str(PKT) in ("Asia/Karachi", "UTC+05:00")


def test_after_hours_ticket_waits_for_next_local_morning():
    # Mon 2026-11-23 17:32 PKT == 12:32 UTC: after hours, so a 1h response target
    # lands Tue 10:00 PKT == 05:00 UTC (not 13:32 UTC as with UTC-as-local).
    due = sla._calc_time(datetime(2026, 11, 23, 12, 32), 3600, set(), WD, tz=PKT)
    assert due == datetime(2026, 11, 24, 5, 0)


def test_in_hours_ticket_and_elapsed_use_local_window():
    # Mon 10:00 PKT == 05:00 UTC; 2h target -> 12:00 PKT == 07:00 UTC
    assert sla._calc_time(datetime(2026, 11, 23, 5, 0), 7200, set(), WD, tz=PKT) == datetime(2026, 11, 23, 7, 0)
    # 17:00 PKT Mon -> 10:00 PKT Tue = 30 min Mon + 60 min Tue
    assert sla._calc_elapsed_time(datetime(2026, 11, 23, 12, 0), datetime(2026, 11, 24, 5, 0),
                                  set(), WD, PKT) == 90 * 60


def test_no_tz_keeps_naive_behaviour():
    assert sla._calc_time(datetime(2026, 11, 23, 10, 0), 3600, set(), WD) == datetime(2026, 11, 23, 11, 0)
