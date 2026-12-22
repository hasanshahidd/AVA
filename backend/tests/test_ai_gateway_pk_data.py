"""Gap 8: Pakistani data in the "Hide personal data" guardrail, and the organisation's own block rules.

Detectors: NTN, passport, Pakistani mobile and landline numbers, Pakistani names (Roman Urdu word list, Urdu script),
with the look-alikes that must NOT match (ordinary 8-digit IDs, KB numbers, order numbers shaped like phones).
Own rules: unsafe patterns refused at save; hide and stop applied in CAIVA's own AI (the OpenAI shim) and in the
Test a prompt console. The customer gateway case is in test_ai_gateway_own_rules_customer.py.
"""
import pytest

from grc.ai_gateway import detectors, own_rules, rails
from grc.ai_gateway.settings import default_settings, validate
from test_ai_gateway import ask, env, events, sent_user_text, set_mode  # noqa: F401 - env is a fixture

ALL = ["PERSON", "PHONE_NUMBER", "PK_NTN", "PK_PASSPORT", "PK_CNIC", "CREDIT_CARD", "IBAN_CODE", "EMAIL_ADDRESS"]


def found(text, entities=None):
    return [(h.entity, text[h.start:h.end]) for h in detectors.find(text, entities or ALL)]


# ------------------------------------------------------------------ true cases
@pytest.mark.parametrize("text,entity,value", [
    ("My NTN is 1234567-8, please file it.", "PK_NTN", "1234567-8"),
    ("National tax number 12345678 for the company", "PK_NTN", "12345678"),
    ("FBR registration: 7654321-0", "PK_NTN", "7654321-0"),
    ("Passport no AB1234567 expires in May", "PK_PASSPORT", "AB1234567"),
    ("پاسپورٹ نمبر AK7654321", "PK_PASSPORT", "AK7654321"),
    ("Call him on +92 300 1234567", "PHONE_NUMBER", "+92 300 1234567"),
    ("Call him on +923001234567", "PHONE_NUMBER", "+923001234567"),
    ("Call him on 0300-1234567", "PHONE_NUMBER", "0300-1234567"),
    ("Call him on 0092 321 7654321", "PHONE_NUMBER", "0092 321 7654321"),
    ("Office 042-35761234 (Lahore)", "PHONE_NUMBER", "042-35761234"),
    ("Office (051) 9201234", "PHONE_NUMBER", "(051) 9201234"),
    ("CNIC 35202-1234567-1 on file", "PK_CNIC", "35202-1234567-1"),
    ("IBAN PK36SCBL0000001123456702 credited", "IBAN_CODE", "PK36SCBL0000001123456702"),
    ("Card 4111 1111 1111 1111 declined", "CREDIT_CARD", "4111 1111 1111 1111"),
    ("Customer Ayesha Siddiqui asked for a statement", "PERSON", "Ayesha Siddiqui"),
    ("Ali Raza approved the change", "PERSON", "Ali Raza"),
    ("please ask mr bilal about it", "PERSON", "bilal"),
    ("Hamza sahab will sign the form", "PERSON", "Hamza"),
    ("Account opened for s/o Akram", "PERSON", "Akram"),
    ("نام: احمد علی", "PERSON", "احمد علی"),
    ("جناب زلفی بخاری صاحب نے منظوری دی", "PERSON", "زلفی بخاری"),
    ("محمد اقبال نے درخواست دی", "PERSON", "محمد اقبال"),
])
def test_pakistani_data_is_found(text, entity, value):
    assert any(e == entity and value in v for e, v in found(text)), found(text)


def test_urdu_father_name_is_its_own_name():
    assert found("نام: احمد علی ولد محمد اکرم", ["PERSON"]) == [("PERSON", "احمد علی"), ("PERSON", "محمد اکرم")]


# ------------------------------------------------------------------ false cases: must not match
@pytest.mark.parametrize("text", [
    "Order 12345678 shipped yesterday",                 # an ordinary 8-digit ID
    "Ticket 1234567-8 is still open",                   # NTN shape, no tax word
    "Invoice no 7654321-0 is overdue",
    "Install KB5034441 on the passport server",         # Windows update, even next to "passport"
    "Reference AB1234567 closed",                       # passport shape, no passport word
    "Order ORD-03001234567 delivered",                  # phone-shaped order numbers
    "Invoice INV03001234567 paid",
    "Tracking 0300123456789 in transit",
    "Ticket #20261130001",
    "Prophet Muhammad and the history of Islam",        # one name word, no context
    "The Rana Plaza report",
    "Summarise what a WAF does",
    "یہ ملک بہت اچھا ہے",                                # ملک = country
    "جناب آپ کا شکریہ",                                  # "Sir, thank you": no name after the honorific
])
def test_look_alikes_are_not_personal_data(text):
    assert found(text) == []


def test_a_phone_near_a_tax_word_stays_a_phone():
    assert found("NTN office phone 042-35761234") == [("PHONE_NUMBER", "042-35761234")]


def test_redaction_labels():
    text = "NTN 1234567-8 and passport AB1234567"
    assert detectors.redact(text, detectors.find(text, ALL)) == "NTN <NTN> and passport <PASSPORT>"


def test_gateway_hides_pakistani_data_before_it_leaves(env):
    ask(env, "Customer Ayesha Siddiqui, CNIC 35202-1234567-1, NTN 1234567-8, passport AB1234567, mobile 0300-1234567.")
    sent = sent_user_text(env)
    for raw in ("Ayesha", "35202-1234567-1", "1234567-8", "AB1234567", "0300-1234567"):
        assert raw not in sent
    assert {"<PERSON>", "<CNIC>", "<NTN>", "<PASSPORT>", "<PHONE_NUMBER>"} <= set(sent.replace(",", " ").replace(".", " ").split())


# ------------------------------------------------------------------ own rules: validation
def rule(pattern, kind="regex", action="redact", name="R"):
    return {"name": name, "kind": kind, "pattern": pattern, "action": action}


def test_safe_rules_are_kept():
    out = validate({"guardrails": {"own_rules": {"rules": [rule("  Project   Falcon ", "keyword", "block"),
                                                             rule(r"\bACC-\d{8}\b")]}}})
    assert out["guardrails"]["own_rules"]["rules"] == [rule("Project Falcon", "keyword", "block"), rule(r"\bACC-\d{8}\b")]
    assert default_settings()["guardrails"]["own_rules"] == {"enabled": True, "mode": "redact", "features": "all", "rules": []}


@pytest.mark.parametrize("bad,why", [
    (rule("("), "not valid"),
    (rule("(a+)+$"), "repeats a group"),
    (rule(r"(\w*)*x"), "repeats a group"),
    (rule("a*"), "empty text"),
    (rule("(a|aa)+b"), "too long"),
    (rule("x" * 301), "1 to 300"),
    (rule("   ", "keyword"), "1 to 300"),
    (rule("ok", action="warn"), "hide or stop"),
    (rule("ok", kind="glob"), "hide or stop"),
    (rule("ok", name=""), "needs a name"),
    ({**rule("ok"), "flags": "i"}, "may only have"),
])
def test_unsafe_or_broken_rules_are_refused(bad, why):
    with pytest.raises(ValueError, match=why):
        validate({"guardrails": {"own_rules": {"rules": [bad]}}})


def test_too_many_rules_are_refused():
    with pytest.raises(ValueError, match="at most"):
        own_rules.validate_rules([rule(f"w{i}", "keyword") for i in range(own_rules.MAX_RULES + 1)])


def test_keyword_is_whole_word_any_case():
    text, found_ = own_rules.apply("project FALCON, falconry and projectfalcon", [rule("Project Falcon", "keyword")])
    assert text == "<HIDDEN>, falconry and projectfalcon" and found_[0][1] == 1


def test_a_rule_that_runs_out_of_time_still_stops(monkeypatch):
    monkeypatch.setattr(own_rules, "RUN_TIMEOUT_S", 1e-9)
    settings = validate({"guardrails": {"own_rules": {"rules": [rule("secret plan", "keyword", "block")]}}})
    _text, hits = rails.scan_own_rules("x" * 200_000 + " secret plan", settings, "complychat")
    assert hits and hits[0]["action"] == "blocked" and "in time" in hits[0]["detail"]


def test_a_hide_rule_that_runs_out_of_time_stops_too(monkeypatch):
    """Fail closed: the text it should have hidden was not checked, so it must not go out."""
    monkeypatch.setattr(own_rules, "RUN_TIMEOUT_S", 1e-9)
    settings = validate({"guardrails": {"own_rules": {"rules": [rule("secret plan", "keyword", "redact")]}}})
    _text, hits = rails.scan_own_rules("x" * 200_000 + " secret plan", settings, "complychat")
    assert hits and hits[0]["action"] == "blocked"


# ------------------------------------------------------------------ own rules: CAIVA's own AI calls
def own(env, *rules, **row):
    set_mode(env, "own_rules", rules=own_rules.validate_rules(list(rules)), **row)


def test_own_redact_rule_hides_the_match_before_it_leaves(env):
    own(env, rule("Project Falcon", "keyword"), rule(r"\bACC-\d{8}\b"))
    ask(env, "Summarise the security risk of Project Falcon for account ACC-12345678.")
    sent = sent_user_text(env)
    assert "Falcon" not in sent and "ACC-12345678" not in sent and sent.count("<HIDDEN>") == 2
    ev = events(env)[-1]
    assert ev.decision == "redacted" and "own_rules" in ev.guardrails
    assert sorted(h["detail"] for h in ev.hits if h["guardrail"] == "own_rules") == [
        'Rule "R" matched 1 time', 'Rule "R" matched 1 time']


def test_own_block_rule_stops_the_call_with_no_network(env):
    from grc.ai_gateway import gateway
    own(env, rule("Operation Sandstorm", "keyword", "block", name="Code name"))
    with pytest.raises(gateway.GuardrailBlocked, match="Code name"):
        ask(env, "What controls protect operation  sandstorm?")
    assert env["requests"] == [] and events(env)[-1].decision == "blocked"


def test_own_rules_follow_their_scope_and_switch(env):
    own(env, rule("Falcon", "keyword", "block"), features=["helpdesk"])
    ask(env, "Is the Falcon firewall risk high?")                 # complychat: out of scope
    own(env, rule("Falcon", "keyword", "block"), enabled=False)
    ask(env, "Is the Falcon firewall risk high?")
    assert len(env["requests"]) == 2


def test_test_console_shows_own_rule_hits(env):
    from grc.ai_gateway import gateway
    from grc.services.ai_usage import AIUsageContext
    settings = validate({"guardrails": {"own_rules": {"rules": [rule("Falcon", "keyword", name="Code name")]}}})
    out = gateway.run_test(slug="bank1", ctx=AIUsageContext(tenant_slug="bank1"), settings=settings,
                           feature="complychat", text="Patch the Falcon server for NTN 1234567-8 holders.", output=None)
    assert out["input"]["text"] == "Patch the <HIDDEN> server for NTN <NTN> holders."
    assert {(h["guardrail"], h["action"]) for h in out["input"]["hits"]} >= {("own_rules", "redacted"), ("pii", "redacted")}
