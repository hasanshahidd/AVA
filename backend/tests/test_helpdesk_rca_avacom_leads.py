"""Avacom's own test, ported unchanged but for imports (avacom tests/rca/test_leads.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""Leads from people: never evidence, each given a verdict; the RCA's questions for the on-call."""

import pytest

from grc.modules.helpdesk_native.rca.rca import leads, trust
from grc.modules.helpdesk_native.rca.rca.report import check
from tests.test_helpdesk_rca_avacom_trust import CAUSE, EVIDENCE, PAST, RIVAL, _answer

LEADS = [{"id": "L1", "kind": "hint", "text": "we patched the SAN firmware on san-ctrl-a last night",
          "at": "2026-10-13T06:00:00Z"},
         {"id": "L2", "kind": "answer", "question": "Was a change made on db-core-01?", "text": "no",
          "at": "2026-10-13T08:40:00Z"}]
LED = {**EVIDENCE, "leads": LEADS}


def _checked(evidence=LED, **answer) -> dict:
    return check(_answer(**answer), evidence, PAST)[0]


def test_a_lead_cited_as_evidence_is_taken_out_and_never_raises_the_confidence():
    plain = _checked(EVIDENCE)["probable_cause"]
    led = _checked(cause=("M1", "P1", "L1"))["probable_cause"]
    assert "L1" not in led["citations"] and led["confidence"] == plain["confidence"]
    assert any(r["code"] == "leads_not_counted" and r["ids"] == ["L1"] for r in led["confidence_basis"]["reasons"])
    assert _checked(cause=("L1",))["probable_cause"]["confidence"] == "low"  # leads alone prove nothing


def test_a_hypothesis_resting_on_leads_alone_is_not_confirmed_anywhere():
    on_leads = {**CAUSE, "evidence_for": ["l1 "]}
    checked = _checked(hypotheses=(on_leads, RIVAL))
    first = checked["hypotheses"][0]
    # the stored status is lowered: the incident report and the MCP tools read it, not only the grade
    assert (first["status"], first["claimed_status"], first["rests_on_leads"]) == ("likely", "confirmed", True)
    assert checked["probable_cause"]["confidence_basis"]["confirmed_by"] == []


def test_a_rival_ruled_out_by_a_lead_alone_stays_likely():
    by_lead = {**RIVAL, "evidence_against": ["L2"]}
    checked = _checked(hypotheses=(CAUSE, by_lead))
    rival = checked["hypotheses"][1]
    assert (rival["status"], rival["claimed_status"], rival["leads"]) == ("likely", "ruled_out", ["L2"])
    assert checked["probable_cause"]["confidence_basis"]["ruled_out"] == []


def test_a_rival_ruled_out_by_its_own_logs_stays_ruled_out_though_it_names_a_lead_too():
    both = {**RIVAL, "evidence_against": ["E3", "L2"]}
    rival = _checked(hypotheses=(CAUSE, both))["hypotheses"][1]
    assert rival["status"] == "ruled_out" and "claimed_status" not in rival


def test_each_lead_gets_a_verdict_and_a_verdict_without_evidence_stays_unchecked():
    review = [{"id": "L1", "verdict": "contradicted", "hypothesis": "H2", "reason": "no SAN errors", "citations": ["M1"]},
              {"id": "l2", "verdict": "confirmed", "hypothesis": "", "reason": "-", "citations": ["L1"]},
              {"id": "L9", "verdict": "confirmed", "hypothesis": "", "reason": "-", "citations": ["M1"]}]
    checked = _checked(lead_review=review)
    first, second = checked["lead_review"]
    assert (first["id"], first["verdict"], first["hypothesis"]) == ("L1", "contradicted", "H2")
    assert (second["id"], second["verdict"], second["claimed_verdict"]) == ("L2", "unchecked", "confirmed")
    assert checked["hypotheses"][1]["leads"] == ["L1"]
    assert any("lead L2 confirmed without evidence" in gap for gap in checked["gaps"])
    assert any("no verdict on lead L1" in gap for gap in _checked()["gaps"])


def test_at_most_two_questions_and_none_asking_for_a_secret():
    asked = [{"question": "Was a firmware change made on san-ctrl-a yesterday?", "why": "H2", "hypothesis": "h2"},
             {"question": "What is the root password of db-core-01?", "why": "-", "hypothesis": ""},
             {"question": "Was a firmware change made on san-ctrl-a yesterday?", "why": "again", "hypothesis": ""},
             {"question": "Did anyone restart postgres at 07:50?", "why": "-", "hypothesis": "H9"},
             {"question": "A third one?", "why": "-", "hypothesis": ""}]
    checked = _checked(oncall_questions=asked)
    assert [(q["id"], q["hypothesis"]) for q in checked["oncall_questions"]] == [("Q1", "H2"), ("Q2", None)]
    assert "A question for the on-call asked for a secret and was left out." in checked["gaps"]


def test_an_rca_without_leads_or_questions_is_as_before():
    checked = _checked(EVIDENCE)
    assert "lead_review" not in checked and "oncall_questions" not in checked


def test_leads_have_their_own_part_of_the_dossier_and_point_the_drill_down():
    lines = leads.dossier_lines(LED, lambda value, limit: str(value or "")[:limit])
    assert lines[1].startswith("LEADS FROM PEOPLE") and "never evidence" in lines[1]
    assert lines[2].startswith("L1 | ") and "a hint" in lines[2]
    assert 'the on-call\'s answer to "Was a change made on db-core-01?"' in lines[3]
    assert leads.dossier_lines(EVIDENCE, str) == []
    assert leads.named_hosts({"leads": [{"text": "a follow-up on san-ctrl-a and db01, re-run later"}]}) == [
        "san-ctrl-a", "db01"]


def test_tickets_versions_and_words_are_not_taken_for_hosts():
    text = ("CHG-4711, OPS-1234, INC0012345 and CVE-2024-12345 on TLS1.2, Win10 and firmware-1.2.3; "
            "a follow-up, then check core.bank.local and app-core-03")
    assert leads.named_hosts({"leads": [{"text": text}]}) == ["core.bank.local", "app-core-03"]


def test_a_name_the_evidence_knows_counts_however_it_is_written():
    assert leads.named_hosts({"leads": [{"text": "look at DR-NAS-01 and mainframe"}]},
                             known={"dr-nas-01", "mainframe"}) == ["DR-NAS-01", "mainframe"]


def test_the_newest_lead_names_its_hosts_first():
    old = {"text": " ".join(f"app-old-{n:02d}" for n in range(12))}
    new = {"text": "the payroll-db-01 disk is failing"}
    found = leads.named_hosts({"leads": [old, new]})
    assert found[0] == "payroll-db-01" and len(found) == leads.MAX_LEAD_HOSTS


@pytest.mark.parametrize("question", [
    "What is the pass\u200bword of db01?", "Send me the p a s s w o r d", "What is the pwd?", "Read me the OTP code",
    "Which SSH key do you use?", "Share your creds", "What is the connection string?", "What is the API-key?"])
def test_a_question_for_a_secret_is_found_however_it_is_written(question):
    assert leads.asks_for_secret(question)


@pytest.mark.parametrize("question", ["Was the SAN firmware changed yesterday?", "Did the spinning disk on db01 fail?",
                                      "Was a passive node promoted?"])
def test_an_ordinary_question_is_asked(question):
    assert not leads.asks_for_secret(question)


@pytest.mark.parametrize("text, told", [
    ("the root password is Spring2026! on db01", True), ("password for admin is x123", True), ("pwd: hunter2", True),
    ("api key = sk-123456", True), ("the password expired yesterday", False), ("we rotated the tokens", False)])
def test_a_hint_that_tells_a_secret_is_found(text, told):
    assert leads.tells_secret(text) is told


def test_the_notes_about_leads_and_questions_are_under_other():
    assert trust.area_of("The AI called lead L2 confirmed without evidence: it stays unchecked.") == "other"
    assert trust.area_of("A question for the on-call asked for a secret and was left out.") == "other"
