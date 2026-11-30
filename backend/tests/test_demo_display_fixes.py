"""Read-time display fixes: register open_findings fold, export durations, fresh TLS days."""
from datetime import datetime, timedelta, timezone

from grc.modules.asset_discovery.services.external_probe import fresh_tls
from grc.routers.assets_router import _fold_open_counts
from grc.routers.reporting_router import _fmt_duration


def _row(i, cve=None, title="t", sev="high"):
    return {"id": i, "cve_id": cve, "title": title, "severity": sev,
            "affected_url": None, "affected_component": None}


def test_open_findings_fold_dedups_per_asset():
    pairs = [
        (1, _row(10, "CVE-2021-1")), (1, _row(11, "CVE-2021-1", sev="low")),  # same CVE twice -> 1
        (1, _row(12, "CVE-2021-2")),
        (2, _row(13, "CVE-2021-1")),                                          # other asset counted alone
    ]
    counts = _fold_open_counts(pairs, {1: "server", 2: "server"})
    assert counts == {1: 2, 2: 1}
    assert _fold_open_counts([], {}) == {}


def test_fmt_duration():
    assert _fmt_duration(None) is None
    assert _fmt_duration(42) == "42s"
    assert _fmt_duration(720) == "12m"
    assert _fmt_duration(3 * 3600 + 5 * 60) == "3h 5m"
    assert _fmt_duration(2 * 86400 + 4 * 3600 + 59) == "2d 4h"
    assert _fmt_duration("n/a") == "n/a"


def test_fresh_tls_recomputes_days_now():
    exp = datetime.now(timezone.utc) + timedelta(days=16, hours=1)
    ep = fresh_tls({"tls_not_after": exp.isoformat(), "tls_days_to_expiry": 83, "tls_expired": False})
    assert ep["tls_days_to_expiry"] == 16 and ep["tls_expired"] is False
    past = fresh_tls({"tls_not_after": (datetime.utcnow() - timedelta(days=2)).isoformat()})
    assert past["tls_expired"] is True
    assert fresh_tls({}) == {} and fresh_tls({"tls_not_after": "garbage"})["tls_not_after"] == "garbage"
