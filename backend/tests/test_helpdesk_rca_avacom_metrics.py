"""Avacom's own test, ported unchanged but for imports (avacom tests/rca/test_metrics.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""Performance logs become metric series: first, last, lowest, highest, threshold and trend."""

import datetime

from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import EvidenceRecord
from grc.modules.helpdesk_native.rca.rca import metrics
from grc.modules.helpdesk_native.rca.rca.metrics import measurement, metric_series

UTC = datetime.timezone.utc


def _sample(minute, value, metric="disk.used_pct", host="db-core-01", source="msn", **attributes):
    return EvidenceRecord(timestamp=datetime.datetime(2026, 10, 13, 8, minute, tzinfo=UTC), source=source,
                          host=host, service="postgres", message=f"{metric} {value}",
                          severity="critical" if value >= 95 else "info", verified=True,
                          attributes={"metric": metric, "value": value, "unit": "%", **attributes})


def test_a_record_is_a_measurement_only_with_a_metric_and_a_number():
    assert measurement(_sample(1, 62)) == ("disk.used_pct", 62.0, "%")
    for attributes in ({"metric": "x", "value": "62"}, {"metric": "", "value": 1}, {"value": 1},
                       {"metric": "x", "value": True}, {"metric": "x", "value": float("nan")}):
        record = EvidenceRecord(timestamp=datetime.datetime(2026, 10, 13, tzinfo=UTC), source="msn",
                                attributes=attributes)
        assert measurement(record) is None


def test_one_series_per_host_and_metric_with_its_shape():
    values = [62, 70, 81, 90, 97, 99.1, 98]
    records = [_sample(minute, value, threshold=90) for minute, value in zip(range(0, 56, 8), values)]
    records.append(_sample(5, 40, host="db-core-02"))
    [first, second], left_out = metric_series(records)
    assert left_out == 0
    assert (first["id"], first["host"], first["metric"], first["unit"], first["count"]) == \
        ("M1", "db-core-01", "disk.used_pct", "%", 7)
    assert first["first"] == {"at": "2026-10-13T08:00:00Z", "value": 62.0}
    assert first["last"] == {"at": "2026-10-13T08:48:00Z", "value": 98.0}
    assert first["max"] == {"at": "2026-10-13T08:40:00Z", "value": 99.1}
    assert first["min"] == {"at": "2026-10-13T08:00:00Z", "value": 62.0}
    assert first["crossed_at"] == "2026-10-13T08:24:00Z" and first["threshold"] == 90.0
    assert first["trend"] == [62.0, 70.0, 81.0, 90.0, 97.0, 99.1, 98.0] and first["severity"] == "critical"
    assert first["verified"] == {"yes": 7, "no": 0, "unknown": 0}
    assert (second["id"], second["host"], second["crossed_at"]) == ("M2", "db-core-02", None)


def test_long_series_get_a_short_trend_with_both_ends():
    records = [_sample(minute, minute) for minute in range(50)]
    [series], _ = metric_series(records)
    assert len(series["trend"]) == 12 and series["trend"][0] == 0 and series["trend"][-1] == 49


def test_the_series_that_moved_most_are_kept(monkeypatch):
    monkeypatch.setattr(metrics, "MAX_SERIES", 1)
    flat = [_sample(m, 50, metric="cpu.pct") for m in range(5)]
    steep = [_sample(m, 10 + 20 * m, metric="latency.ms") for m in range(5)]
    [kept], left_out = metric_series(flat + steep)
    assert kept["metric"] == "latency.ms" and left_out == 1


def test_each_module_measures_its_own_series():
    def from_module(module, offset):
        return [_sample(m, 60 + m + offset).model_copy(update={"reference": {"stream": module}}) for m in range(3)]

    first, second = metric_series(from_module("solarwinds", 0) + from_module("db-core-01", 1))[0]
    assert {first["module"], second["module"]} == {"solarwinds", "db-core-01"}
    assert first["source"] == second["source"] == "msn" and first["count"] == second["count"] == 3
