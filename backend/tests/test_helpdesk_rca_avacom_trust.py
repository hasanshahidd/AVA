"""Avacom's own test, ported unchanged but for imports (avacom tests/rca/test_trust.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""Whether an RCA holds up: its confidence graded from what it cites, its hypotheses and its blind spots."""

import datetime
import json
import re
from types import SimpleNamespace

import pytest

from grc.modules.helpdesk_native.rca.rca import delivery_format as fmt
from grc.modules.helpdesk_native.rca.rca import report as report_module
from grc.modules.helpdesk_native.rca.rca import trust
from grc.modules.helpdesk_native.rca.rca.drilldown import report_without_fetched, without_fetched
from grc.modules.helpdesk_native.rca.rca.report import RCA_SCHEMA, SYSTEM_PROMPT, check, generate_report

INCIDENT = SimpleNamespace(user_generated_name="Core banking postings time out", ai_generated_name=None,
                           user_summary="", status="firing", start_time="2026-10-13 08:10:00",
                           last_seen_time="2026-10-13 08:30:00", affected_services=["postgres"])
UNVERIFIED = {"yes": 0, "no": 0, "unknown": 2}
EVIDENCE = {
    "window": {"start": "2026-10-13T07:00:00Z", "end": "2026-10-13T08:35:00Z"},
    "sources": [{"name": "MSN", "provider_type": "msn", "status": "ok", "records": 54, "truncated": False}],
    "notes": [],
    "alerts": [{"id": "A1", "name": "/var/lib/pgsql 98% full", "severity": "critical", "status": "firing",
                "host": "db-core-01", "service": "postgres", "started": "2026-10-13T07:53:00Z", "count": 1}],
    "metrics": [{"id": "M1", "source": "msn", "host": "db-core-01", "service": "postgres", "metric": "disk.used_pct",
                 "unit": "%", "count": 12, "first": {"at": "2026-10-13T07:00:00Z", "value": 62.0},
                 "last": {"at": "2026-10-13T08:25:00Z", "value": 98.0},
                 "min": {"at": "2026-10-13T07:00:00Z", "value": 62.0},
                 "max": {"at": "2026-10-13T08:20:00Z", "value": 99.1}, "threshold": 90.0,
                 "crossed_at": "2026-10-13T07:48:00Z", "trend": [62.0, 99.1], "severity": "critical",
                 "verified": {"yes": 0, "no": 0, "unknown": 12}}],
    "patterns": [
        {"id": "P1", "template": "archive command failed with exit code <num>", "count": 2, "severity": "error",
         "first_seen": "2026-10-13T06:50:00Z", "last_seen": "2026-10-13T08:20:00Z", "hosts": ["db-core-01"],
         "users": [], "sources": ["msn"], "verified": UNVERIFIED, "examples": ["E1", "E2"]},
        {"id": "P2", "template": "temp files <num> MB, no long-running query", "count": 1, "severity": "info",
         "first_seen": "2026-10-13T08:21:00Z", "last_seen": "2026-10-13T08:21:00Z", "hosts": ["db-core-01"],
         "users": [], "sources": ["msn"], "verified": UNVERIFIED, "examples": ["E3"]},
        {"id": "P3", "template": "nfs: server dr-nas-01 not responding", "count": 2, "severity": "error",
         "first_seen": "2026-10-13T06:40:00Z", "last_seen": "2026-10-13T06:45:00Z", "hosts": ["db-core-01"],
         "users": [], "sources": ["msn"], "verified": UNVERIFIED, "examples": [], "drilldown": "D1"},
    ],
    "records": [
        {"id": "E1", "pattern": "P1", "timestamp": "2026-10-13T06:50:00Z", "source": "msn", "host": "db-core-01",
         "severity": "error", "verified": None, "message": "archive command failed with exit code 1"},
        {"id": "E2", "pattern": "P1", "timestamp": "2026-10-13T08:20:00Z", "source": "msn", "host": "db-core-01",
         "severity": "error", "verified": False, "message": "archive command failed with exit code 1"},
        {"id": "E3", "pattern": "P2", "timestamp": "2026-10-13T08:21:00Z", "source": "msn", "host": "db-core-01",
         "severity": "info", "verified": None, "message": "temp files 120 MB, no long-running query"},
    ],
    "correlation": {"chains": [{"id": "C1"}, {"id": "C2"}]},
}
PAST = [{"id": "I1", "incident_id": "11111111-1111-1111-1111-111111111111", "name": "WAL archive full"}]
CAUSE = {"statement": "The WAL archive mount went read-only.", "status": "confirmed", "evidence_for": ["M1", "P1"],
         "evidence_against": []}
# a rival names what it is about (db-core-01), and E3 is a log line of its own about it
RIVAL = {"statement": "A runaway query filled the volume on db-core-01.", "status": "ruled_out", "evidence_for": [],
         "evidence_against": ["E3"]}
VERDICTS = [{"id": "C1", "verdict": "confirmed", "reason": "-", "citations": ["P1"]},
            {"id": "C2", "verdict": "partly", "reason": "-", "citations": []}]


def _answer(cause=("M1", "P1"), confidence="high", hypotheses=(CAUSE, RIVAL), review=VERDICTS, named="H1",
            **overrides):
    """``named``: the hypothesis the cause states; None leaves the field out, as an answer before it had."""
    probable = {"statement": "The WAL archive mount went read-only.", "confidence": confidence,
                "confidence_reason": "-", "citations": list(cause), **({"hypothesis": named} if named is not None else {})}
    answer = {"findings": [], "timeline": [], "correlation_review": list(review), "hypotheses": list(hypotheses),
              "probable_cause": probable,
              "blind_spots": [], "title": "WAL archive read-only", "summary": "The volume filled.",
              "category": "database", "component": "db-core-01", "impact": "", "fix_steps": [],
              "owner": {"team": "DBA", "reason": "-"}, "related_incidents": []}
    return {**answer, **overrides}


def _cause(evidence=EVIDENCE, **answer) -> dict:
    return check(_answer(**answer), evidence, PAST)[0]["probable_cause"]


def _codes(cause: dict) -> list[str]:
    return [reason["code"] for reason in cause["confidence_basis"]["reasons"]]


# --- the grade ----------------------------------------------------------------------------------------
def test_two_kinds_of_evidence_and_a_rival_ruled_out_hold_a_high_claim():
    cause = _cause()
    assert (cause["claimed_confidence"], cause["confidence"]) == ("high", "high")
    assert cause["hypothesis"] == "H1"
    assert cause["confidence_basis"] == {
        "supports": "high", "kinds": ["metrics", "logs"], "leading": "H1", "confirmed_by": ["H1"],
        "other_confirmed": [], "ruled_out": ["H2"], "open": [], "contradicted_by": [], "drilldown": [], "reasons": []}


@pytest.mark.parametrize("cited, kind", [(("P1", "E1"), "event logs"), (("M1",), "metric series")])
def test_one_kind_of_evidence_is_at_most_medium(cited, kind):
    cause = _cause(cause=cited)
    assert (cause["claimed_confidence"], cause["confidence"]) == ("high", "medium")
    [reason] = cause["confidence_basis"]["reasons"]
    assert reason == {"code": "one_kind", "limit": "medium", "ids": [],
                      "text": f"High needs a second kind of evidence: the cause cites only {kind}."}


def test_alerts_alone_are_at_most_medium():
    cause = _cause(cause=("A1",))
    assert cause["confidence"] == "medium" and _codes(cause) == ["alerts_only"]
    assert cause["confidence_basis"]["kinds"] == ["alerts"]


def test_alerts_count_as_one_kind_beside_metrics_or_logs():
    assert _cause(cause=("A1", "M1"))["confidence"] == "high"
    assert _cause(cause=("A1", "E1"))["confidence"] == "high"


def test_a_cause_without_a_valid_citation_is_low_and_the_unknown_ids_are_named():
    cause = _cause(cause=("Z9", "C1", "Q" * 60))  # a correlation finding is never evidence
    assert (cause["confidence"], cause["citations"], cause["supported"]) == ("low", [], False)
    assert _codes(cause) == ["no_evidence", "unknown_ids"]
    # the AI's made-up ids are not repeated in the text (the report's meta lists them)
    assert cause["confidence_basis"]["reasons"][1]["text"] == "3 cited ids were not in the evidence and were ignored."
    assert cause["confidence_basis"]["reasons"][1]["limit"] is None


def test_past_incidents_are_leads_never_proof():
    alone = _cause(cause=("I1",))
    assert alone["confidence"] == "low" and _codes(alone) == ["past_incidents_only"]
    beside = _cause(cause=("I1", "M1", "P1"))
    assert beside["confidence"] == "high" and beside["confidence_basis"]["kinds"] == ["metrics", "logs"]
    assert _codes(beside) == ["past_not_counted"]


def test_without_a_rival_ruled_out_the_cause_is_at_most_medium():
    cause = _cause(hypotheses=(CAUSE,))
    assert cause["confidence"] == "medium" and _codes(cause) == ["nothing_ruled_out"]
    assert cause["confidence_basis"]["reasons"][0]["text"] == (
        "High needs another possible cause ruled out by evidence of its own: metric series or event logs about what "
        "it names, showing something the cause does not rest on. None was.")


def test_a_rival_marked_ruled_out_without_evidence_against_it_does_not_count():
    cause = _cause(hypotheses=(CAUSE, {**RIVAL, "evidence_against": ["X1"]}))  # an id it was not given
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []


def test_a_rival_ruled_out_only_by_the_evidence_for_the_cause_was_not_tested():
    circular = {**RIVAL, "statement": "Something else filled the volume on db-core-01.",
                "evidence_against": ["P1", "M1"]}
    cause = _cause(hypotheses=(CAUSE, circular))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []
    [reason] = cause["confidence_basis"]["reasons"]
    assert (reason["text"], reason["ids"]) == (
        "High needs another possible cause ruled out by evidence of its own: metric series or event logs about what "
        "it names, showing something the cause does not rest on. The rivals marked ruled out cite no such "
        "evidence.", ["H2"])
    assert _cause(hypotheses=(CAUSE, {**circular, "evidence_against": ["P1", "E3"]}))["confidence"] == "high"


def test_a_record_shows_its_pattern_s_fact_so_it_cannot_rule_a_rival_out_for_the_pattern():
    # E1 is a record of P1, which the cause cites: the same fact under another id
    cause = _cause(hypotheses=(CAUSE, {**RIVAL, "evidence_against": ["E1"]}))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []


REPEATS = {**EVIDENCE,
           "patterns": EVIDENCE["patterns"] + [{**EVIDENCE["patterns"][0], "id": "P4", "drilldown": "D2"}],
           "metrics": EVIDENCE["metrics"] + [{**EVIDENCE["metrics"][0], "id": "M7", "drilldown": "D2"}]}


NARROWER = {**EVIDENCE, "patterns": EVIDENCE["patterns"] + [
    {**EVIDENCE["patterns"][0], "id": "P5", "template": "archive command failed with exit code 13", "drilldown": "D2"},
    {**EVIDENCE["patterns"][1], "id": "P6", "hosts": ["db-core-01", "db-core-02"], "drilldown": "D2"}],
    "metrics": EVIDENCE["metrics"] + [{**EVIDENCE["metrics"][0], "id": "M8", "host": " DB-CORE-01.bank.local ",
                                       "service": "", "metric": "Disk.used_pct ", "drilldown": "D2"}]}


@pytest.mark.parametrize("fetched, same", [("P5", "P1"), ("P6", "P2"), ("M8", "M1")])
def test_a_narrower_or_wider_fetch_of_the_same_lines_or_series_is_no_new_fact(fetched, same):
    # P5: P1's template with its placeholder filled in; P6: P2's on more hosts; M8: M1 with fewer labels,
    # another spelling of its host and stray spaces
    assert trust.facts(NARROWER)[fetched] == same


def test_another_host_s_lines_are_another_fact():
    other = {**EVIDENCE, "patterns": EVIDENCE["patterns"] + [{**EVIDENCE["patterns"][0], "id": "P7",
                                                              "hosts": ["db-core-02"], "drilldown": "D2"}]}
    assert trust.facts(other)["P7"] == "P7"


@pytest.mark.parametrize("again", ["P4", "M7"])
def test_what_the_drill_down_fetched_again_shows_the_same_fact(again):
    assert trust.facts(REPEATS)[again] == {"P4": "P1", "M7": "M1"}[again]
    cause = _cause(evidence=REPEATS, hypotheses=(CAUSE, {**RIVAL, "evidence_against": [again]}))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []


def test_a_cause_no_confirmed_hypothesis_stands_for_is_at_most_medium():
    # one rival ruled out with evidence of its own, and nothing put forward for the cause
    cause = _cause(hypotheses=(RIVAL,), named=None)
    assert cause["confidence"] == "medium" and _codes(cause) == ["cause_not_confirmed"]
    assert cause["confidence_basis"]["ruled_out"] == ["H1"]


def test_the_cause_states_the_hypothesis_it_names():
    rival = {**RIVAL, "status": "ruled_out"}
    cause = _cause(hypotheses=(rival, CAUSE), named="h2")
    assert (cause["hypothesis"], cause["confidence"], cause["confidence_basis"]["ruled_out"]) == ("H2", "high", ["H1"])


@pytest.mark.parametrize("named", ["H2", "H9", ""])
def test_a_named_hypothesis_that_is_not_confirmed_or_not_there_holds_the_cause_at_medium(named):
    cause = _cause(named=named)  # H2 is the ruled-out rival; H9 and "" name none
    assert cause["confidence"] == "medium" and "cause_not_confirmed" in _codes(cause)
    assert cause["hypothesis"] == ("H2" if named == "H2" else None)


def test_an_answer_without_the_field_falls_back_to_the_confirmed_hypothesis_sharing_the_cause_s_evidence():
    assert _cause(named=None)["confidence_basis"]["leading"] == "H1"
    assert "hypothesis" not in _cause(named=None)


@pytest.mark.parametrize("against, counts", [(["E3"], True), (["A1"], False), (["P2"], True)])
def test_only_metric_series_or_event_logs_about_what_a_rival_names_rule_it_out(against, counts):
    cause = _cause(hypotheses=(CAUSE, {**RIVAL, "evidence_against": against}))
    assert (cause["confidence_basis"]["ruled_out"] == ["H2"]) is counts


@pytest.mark.parametrize("rival", [
    {**RIVAL, "statement": "Aliens did it."},                            # names nothing it can be tested on
    {**RIVAL, "statement": "A runaway query filled the volume on db-core-02."},  # E3 is about db-core-01
])
def test_a_rival_ruled_out_by_evidence_about_something_else_is_not_tested(rival):
    cause = _cause(hypotheses=(CAUSE, rival))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []


def test_what_a_rival_cites_for_itself_says_what_it_is_about():
    rival = {**RIVAL, "statement": "Aliens did it.", "evidence_for": ["A1"]}  # A1 is about db-core-01
    assert _cause(hypotheses=(CAUSE, rival))["confidence_basis"]["ruled_out"] == ["H2"]


def test_a_confirmed_decoy_cannot_hide_a_rival_still_open():
    decoy = {"statement": "Something went wrong on the database host.", "status": "confirmed",
             "evidence_for": ["M1"], "evidence_against": []}
    real = {"statement": "Archiving stopped and the volume filled up.", "status": "likely",
            "evidence_for": ["P1"], "evidence_against": ["A1"]}
    cause = _cause(hypotheses=(decoy, real, RIVAL))
    assert cause["confidence"] == "medium" and _codes(cause) == ["open_rival"]
    assert cause["confidence_basis"]["open"] == ["H2"]


def test_a_second_confirmed_hypothesis_holds_the_cause_at_medium_and_says_why():
    # a contributing factor or a competing cause: code cannot tell, so the AI is asked to confirm one
    other = {"statement": "The retention job on db-core-01 was disabled.", "status": "confirmed",
             "evidence_for": ["A1"], "evidence_against": []}
    cause = _cause(hypotheses=(CAUSE, other, RIVAL))
    assert cause["confidence"] == "medium" and _codes(cause) == ["other_confirmed"]
    assert cause["confidence_basis"]["reasons"][0]["text"] == (
        "High needs one confirmed explanation; another hypothesis is confirmed too. A contributing factor belongs "
        "in the cause's own hypothesis.")


def test_evidence_against_another_hypothesis_does_not_count_against_the_cause():
    # a sibling ruled out by its own metric: it is ruled out, not evidence against the cause
    sibling = {"statement": "Memory exhaustion on db-core-01 stopped WAL archiving.", "status": "ruled_out",
               "evidence_for": [], "evidence_against": ["E3"]}
    cause = _cause(hypotheses=(CAUSE, sibling))
    assert cause["confidence"] == "high" and cause["confidence_basis"]["contradicted_by"] == []


def test_a_past_incident_cannot_rule_a_rival_out():
    cause = _cause(hypotheses=(CAUSE, {**RIVAL, "evidence_against": ["I1"]}))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []


def test_evidence_a_confirmed_hypothesis_rests_on_cannot_rule_a_rival_out():
    # E3 is not among the cause's citations, but the hypothesis the cause stands for rests on it
    cause = _cause(hypotheses=({**CAUSE, "evidence_for": ["M1", "P1", "E3"]}, RIVAL))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["ruled_out"] == []


def test_a_confirmed_decoy_named_as_the_cause_cannot_hide_a_second_confirmed_hypothesis():
    decoy = {**CAUSE, "statement": "The volume filled."}
    cause = _cause(hypotheses=(decoy, {**CAUSE, "evidence_against": ["A1"]}, RIVAL))
    assert cause["confidence"] == "medium" and cause["confidence_basis"]["other_confirmed"] == ["H2"]


def test_a_rejected_correlation_finding_does_not_rule_a_rival_out():
    # a rival is a hypothesis the AI states and tests; a verdict on code's chain is shown, not counted
    rejected = [VERDICTS[0], {"id": "C2", "verdict": "rejected", "reason": "-", "citations": ["E3"]}]
    cause = _cause(hypotheses=(CAUSE,), review=rejected)
    assert (cause["confidence"], cause["confidence_basis"]["ruled_out"]) == ("medium", [])


def test_a_past_incident_cited_against_the_cause_does_not_count_against_it():
    cause = _cause(hypotheses=({**CAUSE, "evidence_against": ["I1"]}, RIVAL))
    assert cause["confidence"] == "high" and cause["confidence_basis"]["contradicted_by"] == []


def test_evidence_against_the_leading_hypothesis_holds_the_cause_at_medium():
    cause = _cause(hypotheses=({**CAUSE, "evidence_against": ["A1", "Q7"]}, RIVAL))
    assert cause["confidence"] == "medium" and _codes(cause) == ["contradicted"]
    assert cause["confidence_basis"]["contradicted_by"] == ["A1"]
    assert cause["confidence_basis"]["reasons"][0]["text"] == "Cited evidence speaks against the cause."
    assert cause["confidence_basis"]["reasons"][0]["ids"] == ["A1"]


def test_without_the_field_the_first_confirmed_hypothesis_leads_else_the_first_likely_one():
    doubtful = {**CAUSE, "status": "likely", "evidence_against": ["A1"]}
    confirmed = _cause(hypotheses=(doubtful, CAUSE, RIVAL), named=None)
    assert confirmed["confidence_basis"]["leading"] == "H2" and confirmed["confidence_basis"]["open"] == ["H1"]
    assert confirmed["confidence"] == "medium"
    likely = _cause(hypotheses=(RIVAL, doubtful), named=None)
    assert likely["confidence_basis"]["leading"] == "H2" and likely["confidence_basis"]["contradicted_by"] == ["A1"]
    assert "cause_not_confirmed" in _codes(likely)
    assert _cause(hypotheses=(RIVAL,), named=None)["confidence_basis"]["leading"] is None


def test_a_cited_record_that_failed_its_integrity_check_holds_the_cause_at_medium():
    cause = _cause(cause=("M1", "E2"))
    assert cause["verified"] is False and cause["confidence"] == "medium" and _codes(cause) == ["integrity_failed"]


def test_the_ai_s_lower_rating_stands_and_says_what_the_evidence_would_allow():
    cause = _cause(confidence="low")
    assert (cause["claimed_confidence"], cause["confidence"]) == ("low", "low")
    assert cause["confidence_basis"]["supports"] == "high" and _codes(cause) == ["claimed_lower"]


def test_a_rating_out_of_the_scale_counts_as_low():
    assert _cause(confidence="certain")["claimed_confidence"] == "low"


def test_what_the_drill_down_fetched_counts_as_the_kind_it_is():
    logs = _cause(cause=("P1", "P3"))  # P3 came from drill-down call D1: still event logs
    assert logs["confidence"] == "medium" and _codes(logs) == ["one_kind"]
    assert logs["confidence_basis"]["drilldown"] == ["D1"]
    assert _cause(cause=("M1", "P3"))["confidence"] == "high"


def test_every_limit_is_listed_with_the_lowest_one_deciding():
    cause = _cause(cause=("A1", "E2"), hypotheses=({**CAUSE, "evidence_against": ["M1"]},))
    assert _codes(cause) == ["nothing_ruled_out", "contradicted", "integrity_failed"]
    assert all(set(reason) == {"code", "limit", "text", "ids"} for reason in cause["confidence_basis"]["reasons"])
    assert cause["confidence"] == "medium"


# --- hypotheses ---------------------------------------------------------------------------------------
def test_hypotheses_are_numbered_and_their_citations_checked():
    hypotheses = [{"statement": "", "status": "confirmed", "evidence_for": [], "evidence_against": []},
                  {**CAUSE, "evidence_for": ["M1", " P1 ", "M1", "Z1", 7]},
                  {**RIVAL, "status": "maybe"}] + [{**RIVAL, "statement": f"rival {n}"} for n in range(10)]
    checked, dropped = check(_answer(hypotheses=hypotheses), EVIDENCE, PAST)
    first, second = checked["hypotheses"][:2]
    # numbered by their place in the AI's list, so the cause can name one: the empty first one is left out
    assert first == {"id": "H2", "statement": CAUSE["statement"], "status": "confirmed",
                     "evidence_for": ["M1", "P1"], "evidence_against": []}
    assert second["status"] == "likely"  # a status it does not know: still open, so never the grade's high
    assert len(checked["hypotheses"]) == trust.MAX_HYPOTHESES and "Z1" in dropped


@pytest.mark.parametrize("hypotheses", ["H1 confirmed", {"statement": "x"}, 7, None])
def test_hypotheses_in_another_shape_are_none(hypotheses):
    answer = {**_answer(), "hypotheses": hypotheses}
    checked, _ = check(answer, EVIDENCE, PAST)
    assert checked["hypotheses"] == [] and checked["probable_cause"]["confidence"] == "medium"


@pytest.mark.parametrize("ids", ["M1, P1", {"M1": True}, 3, [None, ["M1"], {"id": "P1"}]])
def test_evidence_lists_in_another_shape_cite_nothing(ids):
    shaped = {**CAUSE, "statement": "x " * 2000, "evidence_for": ids, "evidence_against": ids}
    [first, _] = check(_answer(hypotheses=(shaped, RIVAL)), EVIDENCE, PAST)[0]["hypotheses"]
    assert (first["evidence_for"], first["evidence_against"]) == ([], [])
    assert len(first["statement"]) == trust.MAX_TEXT


def test_a_flood_of_blind_spots_is_capped_in_the_spots_and_in_the_gaps():
    spots = [{"area": "logs", "text": f"missing {n} " + "y" * 900} for n in range(500)]
    checked, _ = check(_answer(blind_spots=spots), EVIDENCE, PAST)
    assert len(checked["blind_spots"]) <= trust.MAX_BLIND_SPOTS
    assert len(checked["gaps"]) == trust.MAX_AI_BLIND_SPOTS
    assert max(len(text) for text in checked["gaps"]) == trust.MAX_TEXT


def test_an_answer_without_hypotheses_has_none_and_nothing_ruled_out():
    answer = _answer()
    del answer["hypotheses"]
    checked, _ = check(answer, EVIDENCE, PAST)
    assert checked["hypotheses"] == [] and checked["probable_cause"]["confidence"] == "medium"


# --- blind spots --------------------------------------------------------------------------------------
@pytest.mark.parametrize("note, area", [
    ("The incident's alerts name no host, service or user, so no source was asked.", "logs"),
    ("No evidence source is installed (MSN, Elastic or Splunk).", "logs"),
    ("Splunk did not answer: unreachable (ConnectionError).", "logs"),
    ("MSN returned 5000 records, the limit: it may hold more.", "logs"),
    ("12 rarer patterns of lower severity are left out.", "logs"),
    ("3 metric series that changed least are left out.", "metrics"),
    ("MSN did not answer for the baseline (a day earlier and the hour before).", "other"),
    ("4 error or worse patterns seen now were also recorded in the hour before the window, so they count as "
     "routine.", "logs"),
    ("No source had records for the same window a day earlier or for the hour before it, so there is no baseline: "
     "every warning or worse pattern counts as new, and each metric is compared with its own first values.", "other"),
    ("No service topology is set up, so anomalies are linked only when they share a host or service.", "topology"),
    ("2 later onsets are left out of the correlation.", "other"),
    ("The correlation could not run (KeyError), so there are no cause chains to check.", "other"),
    ("The AI used all 3 drill-down rounds; it could not ask for more evidence.", "other"),
    ("The drill-down stopped early: its time budget of 150 s was used up.", "other"),
    ("No drill-down was offered: the AI token budget of 10000 cannot cover a round.", "other"),
    ("The AI asked for 4 more queries than its rounds allow; they were not run.", "other"),
    ("A drill-down query failed (D1 query_logs): unreachable (ConnectionError).", "logs"),
    ("A drill-down query failed (D2 query_metrics): timeout.", "metrics"),
    ("A drill-down query failed (D3 topology): KeyError.", "topology"),
    ("A drill-down query failed (D4 past_incident): KeyError.", "other"),
    ("The probable cause cites no evidence: treat it as a hypothesis.", "other"),
    ("The AI gave no verdict on correlation finding C2.", "other"),
])
def test_each_note_the_code_writes_falls_in_its_area(note, area):
    assert trust.area_of(note) == area


def test_the_code_s_blind_spots_come_first_then_the_ai_s_each_once():
    evidence = {**EVIDENCE, "notes": ["Splunk did not answer: unreachable (ConnectionError)."],
                "drilldown": {"notes": ["A drill-down query failed (D2 query_metrics): timeout."]}}
    spots = [{"area": "changes", "text": "No deployment records were available."},
             {"area": "astrology", "text": "Nothing about the moon."},
             {"area": "logs", "text": "Splunk did not answer: unreachable (ConnectionError)."},
             {"area": "traces", "text": "  "}]
    checked, _ = check(_answer(blind_spots=spots, review=VERDICTS[:1]), evidence, PAST)
    assert checked["blind_spots"] == [
        {"area": "logs", "text": "Splunk did not answer: unreachable (ConnectionError).", "by": "code"},
        {"area": "metrics", "text": "A drill-down query failed (D2 query_metrics): timeout.", "by": "code"},
        {"area": "other", "text": "The AI gave no verdict on correlation finding C2.", "by": "code"},
        {"area": "changes", "text": "No deployment records were available.", "by": "ai"},
        {"area": "other", "text": "Nothing about the moon.", "by": "ai"}]


def test_the_gaps_hold_the_ai_s_blind_spots_and_the_code_s_lines_as_before():
    spots = [{"area": "changes", "text": "No deployment records were available."}]
    checked, _ = check(_answer(blind_spots=spots, review=VERDICTS[:1]), EVIDENCE, PAST)
    assert checked["gaps"] == ["No deployment records were available.",
                               "The AI gave no verdict on correlation finding C2."]


def test_an_answer_with_plain_gaps_keeps_them():
    checked, _ = check(_answer(gaps=["the NFS server's own logs were missing", 3]), EVIDENCE, PAST)
    assert checked["gaps"] == ["the NFS server's own logs were missing"]
    assert {"area": "other", "text": "the NFS server's own logs were missing", "by": "ai"} in checked["blind_spots"]


def test_missing_metric_series_or_log_lines_are_blind_spots_when_the_sources_answered():
    empty = {**EVIDENCE, "metrics": [], "patterns": [], "records": []}
    areas = {spot["area"]: spot["text"] for spot in check(_answer(cause=("A1",)), empty, PAST)[0]["blind_spots"]}
    assert areas["metrics"].startswith("No metric series") and areas["logs"].startswith("No event-log lines")
    failed = {**empty, "sources": [{"name": "MSN", "status": "error"}], "notes": ["MSN did not answer: error."]}
    texts = [spot["text"] for spot in check(_answer(cause=("A1",)), failed, PAST)[0]["blind_spots"]]
    assert texts[0] == "MSN did not answer: error." and not any(t.startswith("No metric series") for t in texts)


class FakeClient:
    def __init__(self, answer: dict):
        self.content = json.dumps(answer)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        message = SimpleNamespace(content=self.content, refusal=None, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test",
                               usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50))


PLAIN = {**EVIDENCE, "correlation": {}}  # the dossier needs whole cause chains; these tests need none


def test_what_was_left_out_to_fit_is_a_blind_spot(monkeypatch):
    whole = report_module.dossier(INCIDENT, PLAIN, PAST)[0]
    monkeypatch.setattr(report_module, "MAX_DOSSIER_CHARS", len(whole) - 1)
    written = generate_report(INCIDENT, PLAIN, PAST, client=FakeClient(_answer(review=())))
    assert written["meta"]["left_out"] == ["example records"]
    assert written["report"]["blind_spots"][0] == {
        "area": "logs", "text": "Some example records were left out of what the AI read, to fit.", "by": "code"}


def test_the_stored_report_holds_the_claim_the_grade_and_its_basis():
    written = generate_report(INCIDENT, PLAIN, PAST, client=FakeClient(_answer(cause=("P1",), review=())),
                              now=datetime.datetime(2026, 10, 13, 9, tzinfo=datetime.timezone.utc))
    cause = written["report"]["probable_cause"]
    assert (cause["claimed_confidence"], cause["confidence"], _codes(cause)) == ("high", "medium", ["one_kind"])
    assert [h["id"] for h in written["report"]["hypotheses"]] == ["H1", "H2"]


# --- what the AI is asked for -------------------------------------------------------------------------
def test_the_schema_asks_for_the_facts_and_hypotheses_before_the_cause_and_the_headline_last():
    order = list(RCA_SCHEMA["properties"])
    assert order == RCA_SCHEMA["required"] and "gaps" not in order
    assert order.index("findings") < order.index("hypotheses") < order.index("probable_cause") < order.index("title")
    hypothesis = RCA_SCHEMA["properties"]["hypotheses"]["items"]
    assert hypothesis["properties"]["status"]["enum"] == ["confirmed", "likely", "ruled_out"]
    assert set(hypothesis["required"]) == {"statement", "status", "evidence_for", "evidence_against"}
    spot = RCA_SCHEMA["properties"]["blind_spots"]["items"]
    assert spot["properties"]["area"]["enum"] == ["logs", "metrics", "changes", "topology", "traces", "other"]


def test_the_prompt_separates_facts_from_hypotheses_and_says_when_the_analysis_is_complete():
    for words in ('"findings" are facts', '"hypotheses" are the causes you weighed', '"ruled_out" when cited evidence '
                  'contradicts it', "WHAT failed", "WHY it failed", "WHEN it started", "which EVIDENCE shows it",
                  "A past incident is a lead, not proof", '"blind_spots"', "Code checks your rating"):
        assert words in SYSTEM_PROMPT, words


# --- reports written before this, and who sees what ---------------------------------------------------
OLD_REPORT = {"title": "Disk full", "summary": "The volume filled.", "impact": "Postings failed.",
              "probable_cause": {"statement": "WAL piled up", "confidence": "high", "confidence_reason": "-",
                                 "citations": ["P1"], "supported": True, "verified": None},
              "owner": {"team": "DBA", "reason": ""}, "fix_steps": [], "gaps": ["no NFS logs"]}
DELIVERY_INCIDENT = SimpleNamespace(user_generated_name="Payments failing", ai_generated_name=None, severity=5)


def test_an_rca_written_before_the_grading_is_sent_as_before():
    message = fmt.compose(DELIVERY_INCIDENT, OLD_REPORT, "https://avacom.bank.local/incidents/1")
    assert ("Confidence", "high") in message.facts
    assert not any(label == "Why not higher" for label, _ in message.facts)


def test_the_channels_show_the_graded_confidence_the_ai_s_claim_and_why_not_higher():
    report = check(_answer(cause=("P1",)), EVIDENCE, PAST)[0]
    message = fmt.compose(DELIVERY_INCIDENT, report, "https://avacom.bank.local/incidents/1")
    assert ("Confidence", "medium (graded from the evidence; the AI said high)") in message.facts
    assert ("Why not higher", "High needs a second kind of evidence: the cause cites only event logs.") \
        in message.facts
    assert "Confidence: medium (graded from the evidence; the AI said high)" in fmt.plain_text(message)
    held = check(_answer(), EVIDENCE, PAST)[0]
    assert ("Confidence", "high") in fmt.compose(DELIVERY_INCIDENT, held, "https://x").facts


def test_when_the_ai_rated_lower_the_channels_say_so_rather_than_a_limit_that_does_not_hold_it():
    report = check(_answer(cause=("P1",), confidence="low"), EVIDENCE, PAST)[0]
    facts = dict(fmt.compose(DELIVERY_INCIDENT, report, "https://x").facts)
    assert facts["Confidence"] == "low"
    assert facts["Why not higher"] == "The AI rated it low; the cited evidence would allow medium. The lower rating " \
                                      "stands."


def test_the_channels_name_no_ids_a_reader_cannot_open():
    circular = {**RIVAL, "evidence_against": ["P1"]}
    report = check(_answer(hypotheses=(CAUSE, circular), confidence="medium"), EVIDENCE, PAST)[0]
    facts = dict(fmt.compose(DELIVERY_INCIDENT, report, "https://x").facts)
    assert facts["Why not higher"].startswith("High needs another possible cause ruled out")
    assert not re.search(r"\b[ACDEHIMP]\d+\b", facts["Why not higher"])


CALL = {"id": "D1", "round": 1, "tool": "query_logs", "arguments": {"hosts": ["dr-nas-01"]},
        "reason": "check the NFS server", "status": "ok", "records": 37, "evidence": ["P3"], "note": "-"}
MADE_UP = {"id": "D2", "round": 1, "tool": "hosts dr-nas-01 since monday", "status": "refused", "records": 0}


def test_readers_who_may_not_query_the_sources_see_which_tools_ran_not_what_they_asked():
    reduced = report_without_fetched({**OLD_REPORT, "looked_at": [CALL, MADE_UP]})
    assert reduced["looked_at"] == [{"id": "D1", "round": 1, "tool": "query_logs", "status": "ok", "records": 37},
                                    {"id": "D2", "round": 1, "tool": "unknown", "status": "refused", "records": 0}]
    assert reduced["looked_at_reduced"] is True
    hidden = without_fetched({**EVIDENCE, "drilldown": {"calls": [CALL, MADE_UP], "notes": []}})
    assert hidden["drilldown"]["calls"] == reduced["looked_at"] and hidden["drilldown"]["fetched_hidden"] is True
    assert [p["id"] for p in hidden["patterns"]] == ["P1", "P2"]


def test_a_report_without_a_drill_down_is_left_as_it_is():
    assert report_without_fetched(OLD_REPORT) is OLD_REPORT


def test_odd_calls_are_reduced_to_checked_values():
    junk = ["junk", None, 7, {"id": {"hosts": ["dr-nas-01"]}, "round": True, "tool": ["query_logs"], "status": "evil",
                             "records": "37 records from dr-nas-01", "arguments": {"hosts": ["dr-nas-01"]}},
            {"id": "D9" * 20, "round": 2, "records": 4}]
    reduced = report_without_fetched({**OLD_REPORT, "looked_at": junk})["looked_at"]
    assert reduced == [{"id": None, "round": None, "tool": "unknown", "status": "unknown", "records": None},
                       {"id": "D9" * 6, "round": 2, "records": 4}]
    assert without_fetched({"drilldown": {"calls": "D1 query_logs"}})["drilldown"]["calls"] == []
