"""Scheduled-report email through a bank relay that needs no login (same rule as workflow/CTEM mail)."""
from unittest import mock

from grc.modules.report_scheduler import mailer


class _Db:
    def query(self, *a, **k):
        raise RuntimeError("no tables in this test")

    def rollback(self):
        pass


def test_env_host_alone_is_enough(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "relay.bank.local")
    monkeypatch.setenv("SMTP_PORT", "25")
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.setenv("SMTP_FROM_EMAIL", "caiva@bank.local")
    s = mailer.resolve_smtp(_Db(), 1)
    assert s is not None and s.source == "env" and s.host == "relay.bank.local"
    assert s.username == "" and s.from_email == "caiva@bank.local" and s.from_name == "CAIVA"


def test_no_host_means_not_configured(monkeypatch):
    for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert mailer.resolve_smtp(_Db(), 1) is None


def _smtp(has_tls):
    server = mock.MagicMock()
    server.__enter__.return_value = server
    server.has_extn.return_value = has_tls
    server.sendmail.return_value = {}
    return server


def _settings(user="", pw=""):
    return mailer.SmtpSettings(host="relay", port=25, username=user, password=pw, from_email="caiva@bank.local",
                               from_name="CAIVA", use_tls=True, source="env")


def test_relay_without_tls_and_without_login_sends_plain():
    server = _smtp(False)
    with mock.patch.object(mailer.smtplib, "SMTP", return_value=server):
        r = mailer.send_with_attachment(_settings(), ["a@bank.local"], "s", "b", "<p>b</p>", "r.csv", b"x", "text/csv")
    assert r["success"] is True
    server.starttls.assert_not_called(); server.login.assert_not_called(); server.sendmail.assert_called_once()


def test_password_is_never_sent_without_tls():
    server = _smtp(False)
    with mock.patch.object(mailer.smtplib, "SMTP", return_value=server):
        r = mailer.send_with_attachment(_settings("u", "p"), ["a@bank.local"], "s", "b", "<p>b</p>", "r.csv", b"x", "text/csv")
    assert r["success"] is False
    server.login.assert_not_called(); server.sendmail.assert_not_called()


def test_login_path_unchanged_when_tls_is_offered():
    server = _smtp(True)
    with mock.patch.object(mailer.smtplib, "SMTP", return_value=server):
        r = mailer.send_with_attachment(_settings("u", "p"), ["a@bank.local"], "s", "b", "<p>b</p>", "r.csv", b"x", "text/csv")
    assert r["success"] is True
    server.starttls.assert_called_once(); server.login.assert_called_once_with("u", "p")
