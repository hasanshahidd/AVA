"""CTEM / workflow / vulnerability emails through an internal mail relay that needs no login.

Ported from r7 (019d4021). On main the old workflow_engine sender is gone: CTEM Mobilise and
workflow notifications send via the Workflows action notify.email -> report_scheduler.mailer
(relay rules covered in test_report_mailer_relay.py; one end-to-end check here). The
vuln_management EmailService (assignment / SLA / status mails) must: send with only a host
configured, never log in without a username+password, upgrade to STARTTLS when offered, never
send a password over an unencrypted connection, and skip with one clear log line when no host
is configured. smtplib is faked - no network.
"""
import logging
import os
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "test-workflow-email")

import pytest

from grc.modules.report_scheduler import mailer
from grc.modules.vuln_management.services import email_service as vem
from grc.modules.vuln_management.services.email_service import EmailService
from grc.modules.workflows import actions as wf_actions

SMTP_ENV = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM_EMAIL", "SMTP_PORT")


class FakeSMTP:
    """Records the SMTP conversation; `tls` = the server offers STARTTLS."""
    sessions: list = []
    offers_tls = True

    def __init__(self, host, port, **kwargs):
        self.host, self.port, self.calls, self.encrypted = host, port, [], False
        FakeSMTP.sessions.append(self)

    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def ehlo(self): self.calls.append("ehlo")
    def has_extn(self, name): return self.offers_tls and name == "starttls"

    def starttls(self, **kwargs):
        self.calls.append("starttls")
        self.encrypted = True

    def login(self, user, password):
        assert self.encrypted, "password sent over an unencrypted connection"
        self.calls.append(("login", user, password))

    def sendmail(self, sender, to, raw):
        self.calls.append("sendmail")
        self.sender, self.to, self.raw = sender, to, raw


@pytest.fixture()
def smtp(monkeypatch):
    for key in SMTP_ENV:
        monkeypatch.delenv(key, raising=False)
    FakeSMTP.sessions = []
    monkeypatch.setattr(FakeSMTP, "offers_tls", True)
    monkeypatch.setattr(vem.smtplib, "SMTP", FakeSMTP)   # the one smtplib module every sender uses
    assert mailer.smtplib is vem.smtplib
    return FakeSMTP


class _NoTenantConfigDb:
    def query(self, *a, **k):
        raise RuntimeError("no tables in this test")

    def rollback(self):
        pass


def _vuln_env(monkeypatch, host=None, user=None, password=None, port=25):
    monkeypatch.setattr(EmailService, "SMTP_HOST", host)
    monkeypatch.setattr(EmailService, "SMTP_PORT", port)
    monkeypatch.setattr(EmailService, "SMTP_USER", user)
    monkeypatch.setattr(EmailService, "SMTP_PASSWORD", password)
    monkeypatch.setattr(EmailService, "SMTP_FROM_EMAIL", "caiva@bank.local")


# -- Workflows notify.email (CTEM Mobilise, workflow notifications) --------------

def test_workflow_email_through_relay_without_login(smtp, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "relay.bank.local")
    monkeypatch.setenv("SMTP_PORT", "25")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "caiva@bank.local")
    monkeypatch.setattr(smtp, "offers_tls", False)

    ctx = SimpleNamespace(db=_NoTenantConfigDb(), tenant_id=7)
    out = wf_actions.notify_email(ctx, {"emails": "owner@bank.local", "subject": "Fix assigned: X", "body": "x"})
    assert out["sent"] == 1
    session = smtp.sessions[0]
    assert (session.host, session.port) == ("relay.bank.local", 25)
    assert session.calls == ["ehlo", "sendmail"]            # no STARTTLS offered, no login
    assert "From: CAIVA <caiva@bank.local>" in session.raw   # display name is CAIVA, not Ava


# ── vuln_management EmailService (assignment / SLA / status-change mails) ──────

def test_vuln_relay_without_login_sends(smtp, monkeypatch):
    _vuln_env(monkeypatch, host="relay.bank.local")
    monkeypatch.setattr(smtp, "offers_tls", False)

    assert EmailService.is_smtp_configured() is True
    assert EmailService._send_email("owner@bank.local", "s", "<p>x</p>") is True
    assert smtp.sessions[0].calls == ["ehlo", "sendmail"]
    assert "From: CAIVA <caiva@bank.local>" in smtp.sessions[0].raw


def test_vuln_login_path_unchanged(smtp, monkeypatch):
    _vuln_env(monkeypatch, host="smtp.bank.local", user="u", password="pw", port=587)

    assert EmailService._send_email("owner@bank.local", "s", "<p>x</p>") is True
    assert smtp.sessions[0].calls == ["ehlo", "starttls", "ehlo", ("login", "u", "pw"), "sendmail"]


def test_vuln_never_sends_password_without_tls(smtp, monkeypatch):
    _vuln_env(monkeypatch, host="smtp.bank.local", user="u", password="pw")
    monkeypatch.setattr(smtp, "offers_tls", False)

    assert EmailService._send_email("owner@bank.local", "s", "<p>x</p>") is False
    assert smtp.sessions[0].calls == ["ehlo"]


def test_vuln_no_host_is_skipped_with_a_clear_log_line(smtp, monkeypatch, caplog):
    _vuln_env(monkeypatch, host=None)
    with caplog.at_level(logging.WARNING):
        EmailService._send_email("owner@bank.local", "s", "<p>x</p>")
    assert smtp.sessions == []
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and "SMTP_HOST is empty" in lines[0] and "EMAIL SKIPPED" in lines[0]
