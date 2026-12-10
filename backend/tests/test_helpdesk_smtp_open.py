"""STARTTLS mode: upgrade when offered; a no-TLS internal relay is used plain ONLY without a login."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-smtp")

from types import SimpleNamespace

import pytest

from grc.modules.helpdesk_native import mail


class FakeSMTP:
    def __init__(self, tls, *a, **k):
        self.tls, self.calls = tls, []

    def ehlo(self): self.calls.append("ehlo")
    def has_extn(self, n): return self.tls and n == "starttls"
    def starttls(self, **k): self.calls.append("starttls")
    def login(self, u, p): self.calls.append("login")
    def close(self): self.calls.append("close")


def _acc(user=None):
    return SimpleNamespace(smtp_use_tls=True, smtp_host="relay", smtp_user=user)


@pytest.mark.parametrize("tls,user,expect", [
    (True, "hd@bank", ["ehlo", "starttls", "ehlo", "login"]),
    (False, None, ["ehlo"]),
])
def test_open_smtp_upgrades_or_uses_plain_relay(monkeypatch, tls, user, expect):
    monkeypatch.setattr(mail.smtplib, "SMTP", lambda *a, **k: FakeSMTP(tls))
    assert mail._open_smtp(_acc(user), 25, "pw").calls == expect


def test_open_smtp_never_sends_password_in_plain(monkeypatch):
    monkeypatch.setattr(mail.smtplib, "SMTP", lambda *a, **k: FakeSMTP(False))
    with pytest.raises(RuntimeError, match="STARTTLS"):
        mail._open_smtp(_acc("hd@bank"), 25, "pw")
