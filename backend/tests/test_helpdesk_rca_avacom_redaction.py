"""Avacom's own test, ported unchanged but for imports (avacom tests/rca/test_redaction.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""Credentials and personal data never reach the AI service; what an RCA needs stays."""

import time

import pytest

from grc.modules.helpdesk_native.rca.rca.redaction import Redactor


@pytest.mark.parametrize("line, expected, kind", [
    ("login failed password=hunter2 for dba1", "login failed password=[REDACTED] for dba1", "secret"),
    ('body {"user": "dba1", "pwd": "s3cr3t!"} sent', 'body {"user": "dba1", "pwd": [REDACTED]} sent', "secret"),
    ("api_key: 'abc123xyz' rotated", "api_key: [REDACTED] rotated", "secret"),
    ("GET /x Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
     "GET /x Authorization: Bearer [REDACTED]", "bearer token"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl seen", "jwt [TOKEN] seen", "token"),
    ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl seen", "token [REDACTED] seen", "bearer token"),
    ("key AKIAIOSFODNN7EXAMPLE used", "key [ACCESS KEY] used", "access key"),
    ("set OPENAI sk-proj-abcdefghijklmnop1234", "set OPENAI [KEY]", "api key"),
    ("connect postgres://app:Pa55w0rd@db-core-01:5432/ledger", "connect postgres://[REDACTED]@db-core-01:5432/ledger",
     "url credentials"),
    ("card 4111 1111 1111 1111 declined", "card [CARD] declined", "card number"),
    ("IBAN DE89 3704 0044 0532 0130 00 credited", "IBAN [IBAN] credited", "iban"),
    ("mail from j.doe@bank.example bounced", "mail from [EMAIL] bounced", "email"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", "[PRIVATE KEY]", "private key"),
])
def test_secrets_and_personal_data_are_masked(line, expected, kind):
    redactor = Redactor()
    assert redactor.text(line) == expected
    assert redactor.summary() == ({kind: 1} if kind else {})


@pytest.mark.parametrize("line", [
    "Failed password for root from 203.0.113.7 port 52211 ssh2",       # the word, not a value
    "posting batch 88231 timed out after 4000 ms waiting for db-core-01",
    "order 1234567890123 shipped",                                      # 13 digits, not a card (Luhn)
    "change CHG0041901 by dba1 on BR12-WS07",
    "dba1 : TTY=pts/0 ; COMMAND=/usr/sbin/lvextend -L +500G /dev/vg_pgdata/lv_pgdata",
])
def test_what_an_rca_needs_stays(line):
    redactor = Redactor()
    assert redactor.text(line) == line and redactor.summary() == {}


def test_values_under_secret_keys_are_masked_in_structures():
    redactor = Redactor()
    value = {"user": "dba1", "password": "x", "nested": [{"Authorization": "Basic abc"}, "pwd=1"], "count": 3,
             "token": ""}
    assert redactor.value(value) == {"user": "dba1", "password": "[REDACTED]",
                                     "nested": [{"Authorization": "[REDACTED]"}, "pwd=[REDACTED]"], "count": 3,
                                     "token": ""}
    assert redactor.summary() == {"secret": 3}


@pytest.mark.parametrize("line, expected", [
    ("db_password=hunter2xyz", "db_password=[REDACTED]"),
    ("DB_PASSWORD=hunter2xyz", "DB_PASSWORD=[REDACTED]"),
    ("secret_key=abc", "secret_key=[REDACTED]"),
    ("access_token=ya29.a0AfH6SMB", "access_token=[REDACTED]"),
    ("refresh_token: 1//0gAbC", "refresh_token: [REDACTED]"),
    ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG", "AWS_SECRET_ACCESS_KEY=[REDACTED]"),
    ("passphrase=correct-horse", "passphrase=[REDACTED]"),
    ("Authorization: Token abcdef0123456789", "Authorization: Token [REDACTED]"),
])
def test_secrets_under_compound_names_are_masked(line, expected):
    assert Redactor().text(line) == expected


def test_a_private_key_cut_off_before_its_end_is_still_masked():
    assert Redactor().text("key -----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC") == "key [PRIVATE KEY]"


def test_compound_secret_keys_are_masked_in_structures():
    redactor = Redactor()
    value = {"access_token": "a", "db_password": "b", "x-api-key": "c", "nested": {"secret_key": "d"}, "user": "dba1"}
    assert redactor.value(value) == {"access_token": "[REDACTED]", "db_password": "[REDACTED]",
                                     "x-api-key": "[REDACTED]", "nested": {"secret_key": "[REDACTED]"}, "user": "dba1"}


def test_masked_values_are_not_masked_or_counted_again():
    first = Redactor()
    once = first.value({"message": "login password=hunter2", "token": "abc"})
    second = Redactor()
    assert second.value(once) == once == {"message": "login password=[REDACTED]", "token": "[REDACTED]"}
    assert second.summary() == {}


@pytest.mark.parametrize("text", ["password" * 2500, "a" * 20000, "a." * 10000, "x=password=" * 1500,
                                  "a@" + "a.b" * 6000, "http://" * 3000])
def test_a_crafted_long_line_is_masked_quickly(text):
    # a log line is written by whoever controls the logged system: it must not stall the server
    started = time.perf_counter()
    Redactor().text(text)
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize("line, expected", [
    ("db-core-01 (10.20.30.40) refused", "db-core-01 ([IP]) refused"),
    ("host_10.1.2.3 down", "host_[IP] down"),
    ("IP 10.0.0.1.443 > 10.0.0.2.51234: Flags [S]", "IP [IP].443 > [IP].51234: Flags [S]"),
    ("GET http://10.0.0.5:8080/health failed", "GET http://[IP]:8080/health failed"),
    ("peer 2001:db8::7 and fe80::1%eth0 and ::1", "peer [IP] and [IP]%eth0 and [IP]"),
    ("from 2001:0db8:85a3:0000:0000:8a2e:0370:7334.", "from [IP]."),
    ("started 12:30:45.120 on node 3", "started 12:30:45.120 on node 3"),  # a time stays
    ("mac 00:1A:2B:3C:4D:5E link up", "mac 00:1A:2B:3C:4D:5E link up"),
    ("agent v1.2.3.4 and std::vector", "agent v1.2.3.4 and std::vector"),
    ("value 999.1.1.1", "value 999.1.1.1"),
])
def test_ip_addresses_are_masked_only_when_a_tenant_asks(line, expected):
    redactor = Redactor(extra=("ip address",))
    assert redactor.text(line) == expected
    assert Redactor().text(line) == line
