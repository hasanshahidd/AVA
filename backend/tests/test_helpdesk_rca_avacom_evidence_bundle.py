"""Avacom's own test, ported unchanged but for imports (avacom tests/rca/test_evidence_bundle.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""An incident's evidence: the question its alerts ask, and the bundle the answers make."""

import datetime
from types import SimpleNamespace

import pytest

from grc.modules.helpdesk_native.rca.providers.evidence_bl import EvidenceReport, SourceReport
from grc.modules.helpdesk_native.rca.compat.alerts import AlertDto
from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import EvidenceRecord
from grc.modules.helpdesk_native.rca.rca import evidence
from grc.modules.helpdesk_native.rca.rca.evidence import build_bundle, collect_evidence, incident_entities, incident_query, incident_window

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 10, 13, 9, 0, tzinfo=UTC)


def _alert(name="disk full", at="2026-10-13T08:20:00Z", **fields):
    return AlertDto(name=name, status="firing", severity="critical", lastReceived=at, source=["msn"], **fields)


def _incident(**fields):
    defaults = {"affected_services": [], "start_time": None, "last_seen_time": None,
                "creation_time": datetime.datetime(2026, 10, 13, 8, 30)}
    return SimpleNamespace(**{**defaults, **fields})


def _record(minute, message, severity="info", host="db-core-01", verified=None, **fields):
    return EvidenceRecord(timestamp=datetime.datetime(2026, 10, 13, 8, minute, tzinfo=UTC), source="msn",
                          message=message, severity=severity, host=host, verified=verified, **fields)


def test_entities_come_from_the_alerts_and_the_incident():
    alerts = [_alert(labels={"host": "db-core-01.bank.local", "user": "dba1"}, service="postgres"),
              _alert(hostname="app-core-03", labels={"instance": "10.20.4.10:9100", "app": "core-banking"}),
              _alert(labels={"host": "*", "user": 'x"y'})]  # not names: never asked about
    entities = incident_entities(_incident(affected_services=["ledger", "postgres"]), alerts)
    assert entities["hosts"] == ("db-core-01.bank.local", "db-core-01", "app-core-03", "10.20.4.10")
    assert entities["services"] == ("postgres", "core-banking", "ledger")
    assert entities["users"] == ("dba1",)


def test_entities_come_from_the_fields_dynatrace_and_azure_monitor_name_them_in():
    dynatrace = _alert(impactedEntities=[{"type": "HOST", "name": "api-mob-02", "entity": "HOST-C3E8"},
                                         {"type": "SERVICE", "name": "mobile-api", "entity": "SERVICE-B398"},
                                         {"type": "PROCESS_GROUP", "name": "Tomcat", "entity": "PROCESS_GROUP-1"}])
    problems_api = _alert(impactedEntities=[{"entityId": {"id": "APPLICATION-1CC9", "type": "APPLICATION"},
                                             "name": "instant-payments"}])
    azure = _alert(essentials={"alertTargetIDs": [
        "/subscriptions/5f1c/resourcegroups/rg-mobile-prod/providers/microsoft.compute/virtualmachines/api-mob-01",
        "/subscriptions/5f1c/resourceGroups/rg-data/providers/Microsoft.Sql/servers/sql-01/databases/ledger"]})
    entities = incident_entities(_incident(), [dynatrace, problems_api, azure])
    assert entities["hosts"] == ("api-mob-02", "api-mob-01")
    assert entities["services"] == ("mobile-api", "instant-payments")
    bundle = build_bundle(None, EvidenceReport(records=[], sources=[]), [dynatrace, azure], NOW)
    assert [(row["host"], row["service"]) for row in bundle["alerts"]] == [
        ("api-mob-02", "mobile-api"), ("api-mob-01", None)]


def test_the_window_runs_from_before_the_first_alert_to_after_the_last():
    alerts = [_alert(at="2026-10-13T08:20:00Z", firingStartTime="2026-10-13T08:05:00Z"),
              _alert(at="2026-10-13T08:40:00Z")]
    start, end = incident_window(_incident(), alerts, NOW)
    assert start == datetime.datetime(2026, 10, 13, 7, 5, tzinfo=UTC)    # an hour before
    assert end == datetime.datetime(2026, 10, 13, 8, 45, tzinfo=UTC)     # 5 minutes after


def test_the_window_ends_now_at_the_latest_and_lasts_at_most_seven_days():
    alerts = [_alert(at="2026-10-01T00:00:00Z"), _alert(at="2026-10-13T08:58:00Z")]
    opened_long_ago = _incident(creation_time=datetime.datetime(2026, 10, 1, 0, 1))
    start, end = incident_window(opened_long_ago, alerts, NOW)
    assert end == NOW and end - start == datetime.timedelta(days=7)


def test_an_alert_that_started_long_before_its_incident_opened_does_not_stretch_the_window():
    # an alert that goes on firing, or that its tool raises once for many hosts, carries the start of its first firing
    alerts = [_alert(at="2026-10-13T08:31:00Z", firingStartTime="2026-09-02T07:13:26Z"),
              _alert(at="2026-10-13T08:40:00Z", firingStartTime="2026-10-13T08:25:00Z")]
    window = evidence.incident_times(_incident(start_time=datetime.datetime(2026, 9, 2, 7, 13)), alerts, NOW)
    assert window.first == datetime.datetime(2026, 10, 13, 8, 25, tzinfo=UTC)
    assert (window.start, window.end) == (datetime.datetime(2026, 10, 13, 7, 25, tzinfo=UTC),
                                          datetime.datetime(2026, 10, 13, 8, 45, tzinfo=UTC))


def test_alert_times_written_long_before_the_incident_opened_still_give_its_own_window():
    # the tool's own clock (or a time it repeats) says a month ago; the incident opened at 08:30
    alerts = [_alert(at="2026-09-02T07:20:00Z", firingStartTime="2026-09-02T07:13:26Z")]
    window = evidence.incident_times(_incident(last_seen_time=datetime.datetime(2026, 9, 2, 7, 20)), alerts, NOW)
    assert (window.start, window.first, window.end) == (datetime.datetime(2026, 10, 13, 7, 30, tzinfo=UTC),
                                                        datetime.datetime(2026, 10, 13, 8, 30, tzinfo=UTC),
                                                        datetime.datetime(2026, 10, 13, 8, 35, tzinfo=UTC))


def test_without_the_time_the_incident_opened_every_alert_start_counts():
    alerts = [_alert(at="2026-10-13T08:20:00Z", firingStartTime="2026-10-12T08:00:00Z")]
    start, _ = incident_window(_incident(creation_time=None), alerts, NOW)
    assert start == datetime.datetime(2026, 10, 12, 7, 0, tzinfo=UTC)


def test_an_alert_that_started_long_before_the_incident_is_noted():
    alerts = [_alert(name="Business Transaction error rate", at="2026-10-13T08:31:00Z",
                     firingStartTime="2026-09-02T07:13:26Z", service="internet-banking")]
    asked = evidence.Asked(opened=datetime.datetime(2026, 10, 13, 8, 30, tzinfo=UTC))
    bundle = build_bundle(None, EvidenceReport(records=[], sources=[]), alerts, NOW, asked=asked)
    assert bundle["notes"][-1] == (
        "Alerts that started more than 120 minutes before the incident opened (2026-10-13T08:30:00Z): A1; the "
        "first, A1 (Business Transaction error rate), on 2026-09-02T07:13:26Z. They fired before, or their tool "
        "raises one alert for many hosts, so the evidence window starts from the incident instead.")


def test_an_incident_people_put_together_takes_its_alerts_old_starts():
    # grouped by hand at 08:30 from alerts that began the day before: their starts are the incident's
    alerts = [_alert(at="2026-10-13T08:20:00Z", firingStartTime="2026-10-12T21:00:00Z")]
    for kind in ("manual", "ai"):
        start, _ = incident_window(_incident(incident_type=kind), alerts, NOW)
        assert start == datetime.datetime(2026, 10, 12, 20, 0, tzinfo=UTC)
    start, _ = incident_window(_incident(incident_type="correlation"), alerts, NOW)
    assert start == datetime.datetime(2026, 10, 13, 7, 20, tzinfo=UTC)


def test_an_incident_without_hosts_services_or_users_asks_no_one():
    assert incident_query(_incident(), [_alert()], NOW) is None
    bundle = collect_evidence("t", _incident(), [_alert()], now=NOW, collector=object())  # never called
    assert bundle["sources"] == [] and bundle["window"] is None
    assert bundle["notes"] == ["The incident's alerts name no host, service or user, so no source was asked."]
    assert bundle["alerts"][0]["id"] == "A1"


def test_the_collector_is_asked_about_the_window_a_day_earlier_and_the_hour_before():
    asked, topology_for = [], []
    start, end = datetime.datetime(2026, 10, 13, 7, 20, tzinfo=UTC), datetime.datetime(2026, 10, 13, 8, 25, tzinfo=UTC)

    class Collector:
        def collect(self, query):
            asked.append(query)
            records = [_record(10, "disk full")] if query.start == start else []
            return EvidenceReport(records=records, sources=[
                SourceReport(provider_id="msn", provider_type="msn", name="MSN", status="ok", records=len(records))])

    bundle = collect_evidence("t", _incident(), [_alert(labels={"host": "db-core-01"})], now=NOW,
                              collector=Collector(), topology_loader=lambda tenant: topology_for.append(tenant))
    assert sorted((q.start, q.end) for q in asked) == [
        (start - datetime.timedelta(days=1), end - datetime.timedelta(days=1)),  # the same window a day earlier
        (start - datetime.timedelta(hours=1), start),                            # the hour before
        (start, end)]
    assert {q.hosts for q in asked} == {("db-core-01",)} and {q.limit for q in asked} == {1000}
    assert bundle["stats"]["records"] == 1 and bundle["sources"][0]["status"] == "ok"
    assert bundle["entities"] == {"hosts": ["db-core-01"], "services": [], "users": []}
    assert bundle["correlation"]["baseline"]["reference"] is None and topology_for == ["t"]


def test_a_failing_baseline_question_leaves_the_baseline_empty():
    class Collector:
        def collect(self, query):
            if query.end <= datetime.datetime(2026, 10, 13, 7, 20, tzinfo=UTC):
                raise RuntimeError("the baseline query broke")
            return EvidenceReport(records=[_record(10, "disk full", severity="error")], sources=[])

    bundle = collect_evidence("t", _incident(), [_alert(labels={"host": "db-core-01"})], now=NOW,
                              collector=Collector(), topology_loader=lambda tenant: None)
    assert bundle["stats"]["records"] == 1 and bundle["correlation"]["baseline"]["day"]["records"] == 0
    assert [onset["kind"] for onset in bundle["correlation"]["onsets"]] == ["new pattern"]


def test_repeated_lines_become_patterns_with_counts_and_examples():
    records = [_record(10 + n, f"connection pool exhausted (200/200) for datasource ledger {n}",
                       severity="error" if n == 3 else "warning", verified=True) for n in range(6)]
    records.append(_record(9, "dba1 : COMMAND=/usr/sbin/lvextend -L +500G", severity="notice", user="dba1"))
    report = EvidenceReport(records=records, sources=[])

    bundle = build_bundle(incident_query(_incident(), [_alert(labels={"host": "db-core-01"})], NOW),
                          report, [], NOW)

    first, second = bundle["patterns"]
    assert first["template"].startswith("dba1 : COMMAND") and first["count"] == 1 and first["users"] == ["dba1"]
    assert second["template"] == "connection pool exhausted (<num>/<num>) for datasource ledger <num>"
    assert (second["count"], second["severity"]) == (6, "error")
    assert second["first_seen"] == "2026-10-13T08:10:00Z" and second["last_seen"] == "2026-10-13T08:15:00Z"
    assert second["verified"] == {"yes": 6, "no": 0, "unknown": 0}
    examples = {row["id"]: row for row in bundle["records"]}
    assert [examples[e]["timestamp"][11:16] for e in second["examples"]] == ["08:10", "08:13", "08:15"]
    assert all(examples[e]["pattern"] == "P2" for e in second["examples"])
    assert [row["id"] for row in bundle["records"]] == ["E1", "E2", "E3", "E4"]  # in time order
    assert bundle["stats"]["records"] == 7 and bundle["stats"]["records_kept"] == 4


def test_the_worst_and_rarest_patterns_hold_their_examples_first(monkeypatch):
    monkeypatch.setattr(evidence, "MAX_KEPT_RECORDS", 2)
    monkeypatch.setattr(evidence, "MAX_PATTERNS", 2)
    records = [_record(n, f"routine heartbeat ok {n}") for n in range(10)]
    records += [_record(20, "kernel: EXT4-fs remounting read-only", severity="error"),
                _record(21, "fan speed low", severity="warning")]
    bundle = build_bundle(None, EvidenceReport(records=records, sources=[]), [], NOW)
    assert [p["template"] for p in bundle["patterns"]] == ["kernel: EXT4-fs remounting read-only", "fan speed low"]
    assert bundle["stats"]["patterns"] == 3 and len(bundle["records"]) == 2
    assert "1 rarer patterns of lower severity are left out." in bundle["notes"]


def test_large_attributes_are_trimmed_in_the_bundle():
    record = _record(10, "big", attributes={"blob": "x" * 5000})
    bundle = build_bundle(None, EvidenceReport(records=[record], sources=[]), [], NOW)
    assert bundle["records"][0]["attributes"] == {"truncated": True, "original_bytes": 5012}


@pytest.mark.parametrize("source, note", [
    (SourceReport(provider_id="s", provider_type="splunk", name="SIEM", status="timeout", error="no answer within 30 s"),
     "SIEM did not answer: no answer within 30 s."),
    (SourceReport(provider_id="m", provider_type="msn", status="ok", records=1000, truncated=True),
     "msn returned 1000 records, the limit: it may hold more."),
    (SourceReport(provider_id="f", provider_type="snowflake", status="ok", records=3, truncated=True,
                  gaps=["QUERY_HISTORY for warehouse PAYMENTS_WH reached Snowflake's 10000-row limit"]),
     "snowflake: QUERY_HISTORY for warehouse PAYMENTS_WH reached Snowflake's 10000-row limit."),
    (SourceReport(provider_id="f", provider_type="snowflake", status="ok", records=200, truncated=True,
                  gaps=["LOGIN_HISTORY did not answer (SnowflakeStatementError)",
                        "returned 200 records, the limit: it may hold more"]),
     ["snowflake: LOGIN_HISTORY did not answer (SnowflakeStatementError).",
      "snowflake: returned 200 records, the limit: it may hold more."]),
])
def test_what_the_evidence_cannot_show_is_noted(source, note):
    query = incident_query(_incident(), [_alert(labels={"host": "h"})], NOW)
    notes = note if isinstance(note, list) else [note]
    assert build_bundle(query, EvidenceReport(records=[], sources=[source]), [], NOW)["notes"] == notes


def test_no_installed_source_is_noted():
    query = incident_query(_incident(), [_alert(labels={"host": "h"})], NOW)
    assert build_bundle(query, EvidenceReport(records=[], sources=[]), [], NOW)["notes"] == \
        ["No evidence source is installed (MSN, Elastic or Splunk)."]


def test_alerts_are_listed_from_the_first_to_start():
    alerts = [_alert(name="late", at="2026-10-13T08:40:00Z"),
              _alert(name="early", at="2026-10-13T08:41:00Z", firingStartTime="2026-10-13T08:01:00Z")]
    rows = build_bundle(None, EvidenceReport(records=[], sources=[]), alerts, NOW)["alerts"]
    assert [(r["id"], r["name"], r["started"]) for r in rows] == [
        ("A1", "early", "2026-10-13T08:01:00Z"), ("A2", "late", "2026-10-13T08:40:00Z")]
    assert rows[0]["severity"] == "critical" and rows[0]["source"] == ["msn"]


def test_performance_logs_become_metric_series_not_patterns():
    samples = [_record(10 + n, f"disk used {v}%", attributes={"metric": "disk.used_pct", "value": v, "unit": "%"})
               for n, v in enumerate([70, 85, 98])]
    report = EvidenceReport(records=samples + [_record(12, "archive command failed", severity="error")], sources=[])
    bundle = build_bundle(None, report, [], NOW)
    [series] = bundle["metrics"]
    assert (series["id"], series["metric"], series["max"]["value"], series["count"]) == ("M1", "disk.used_pct", 98, 3)
    assert [p["template"] for p in bundle["patterns"]] == ["archive command failed"]
    assert (bundle["stats"]["records"], bundle["stats"]["measurements"], bundle["stats"]["series"]) == (4, 3, 1)


def test_an_iban_is_masked_before_its_lines_become_a_pattern():
    # the miner turned the IBAN's digit groups into <num> first, so the masking no
    # longer recognised it and the pattern kept "iban GB82 WEST <num> ..."
    records = [_record(minute, f"debit {amount} to iban GB82 WEST 1234 5698 7654 32 rejected", severity="error")
               for minute, amount in ((10, "120.50"), (11, "75.00"), (12, "9.99"))]
    bundle = build_bundle(None, EvidenceReport(records=records, sources=[]), [], NOW)
    assert [p["template"] for p in bundle["patterns"]] == ["debit <num> to iban [IBAN] rejected"]
    sent = str(bundle["patterns"]) + str(bundle["records"])
    assert "GB82" not in sent and "WEST" not in sent
    assert bundle["stats"]["masked"]["iban"] >= 1


def test_secrets_are_masked_before_the_bundle_is_stored():
    record = _record(10, "login password=hunter2 ok", attributes={"db_password": "x", "rows": 3})
    bundle = build_bundle(None, EvidenceReport(records=[record], sources=[]),
                          [_alert(description="token=abc123 leaked")], NOW)
    stored = bundle["records"][0]
    assert stored["message"] == "login password=[REDACTED] ok"
    assert stored["attributes"] == {"db_password": "[REDACTED]", "rows": 3}
    assert bundle["patterns"][0]["template"] == "login password=[REDACTED] ok"
    assert bundle["alerts"][0]["description"] == "token=[REDACTED] leaked"
    assert bundle["stats"]["masked"] == {"secret": 4}
