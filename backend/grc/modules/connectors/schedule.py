"""Per-connection sync schedule: is a 5-field cron expression due?

No croniter dependency: supports what the UI offers and common hand-written forms —
`*`, `*/n`, `a`, `a-b`, `a-b/n` and comma lists, in minute hour day-of-month month day-of-week
(0 or 7 = Sunday). Standard cron rule: when both day fields are restricted, either may match.
An invalid expression falls back to hourly, so a typo never silences a connector.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional, Set

DEFAULT = "0 * * * *"
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_MAX_SCAN = timedelta(days=8)   # anything older is simply overdue


def _field(spec: str, lo: int, hi: int) -> Set[int]:
    out: Set[int] = set()
    for part in spec.split(","):
        rng, _, step = part.partition("/")
        st = int(step) if step else 1
        if st < 1:
            raise ValueError(part)
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-", 1))
        else:
            a = int(rng)
            b = hi if step else a
        if a < lo or b > hi or a > b:
            raise ValueError(part)
        out.update(range(a, b + 1, st))
    return out


def parse(expr: str):
    parts = (expr or "").split()
    if len(parts) != 5:
        raise ValueError(expr)
    f = [_field(p, lo, hi) for p, (lo, hi) in zip(parts, _RANGES)]
    if 7 in f[4]:
        f[4].add(0)
    return f, parts[2] != "*", parts[4] != "*"


def valid(expr: str) -> bool:
    try:
        parse(expr)
        return True
    except (ValueError, TypeError):
        return False


def _matches(f, dom_r: bool, dow_r: bool, t: datetime) -> bool:
    if t.minute not in f[0] or t.hour not in f[1] or t.month not in f[3]:
        return False
    dom, dow = t.day in f[2], (t.isoweekday() % 7) in f[4]
    if dom_r and dow_r:
        return dom or dow
    return dom and dow


def is_due(expr: Optional[str], last_run: Optional[datetime], now: datetime) -> bool:
    """True if the schedule fired at some minute in (last_run, now]."""
    if last_run is None or now - last_run > _MAX_SCAN:
        return True
    try:
        f, dom_r, dow_r = parse(expr or DEFAULT)
    except (ValueError, TypeError):
        f, dom_r, dow_r = parse(DEFAULT)
    t = last_run.replace(second=0, microsecond=0) + timedelta(minutes=1)
    end = now.replace(second=0, microsecond=0)
    while t <= end:   # ponytail: minute walk, <= ~11.5k steps per connector; fine at beat cadence
        if _matches(f, dom_r, dow_r, t):
            return True
        t += timedelta(minutes=1)
    return False


if __name__ == "__main__":
    n = datetime(2026, 11, 26, 12, 7)
    assert is_due("*/15 * * * *", datetime(2026, 11, 26, 11, 59), n)          # 12:00 fired
    assert not is_due("*/15 * * * *", datetime(2026, 11, 26, 12, 1), n)       # next is 12:15
    assert not is_due("0 */4 * * *", datetime(2026, 11, 26, 12, 0), n)       # 12:00 already ran
    assert is_due("0 */4 * * *", datetime(2026, 11, 26, 7, 59), n)            # 08:00 and 12:00
    assert not is_due("0 2 * * *", datetime(2026, 11, 26, 3, 0), n)           # daily 02:00 already done
    assert is_due("0 2 * * 1", datetime(2026, 11, 20, 3, 0), n)               # Monday 23rd 02:00
    assert is_due("bogus", datetime(2026, 11, 26, 11, 0), n)                  # fallback hourly
    assert is_due(None, None, n) and not valid("61 * * * *") and valid("0 9-17/2 * * 1-5")
    print("schedule ok")
