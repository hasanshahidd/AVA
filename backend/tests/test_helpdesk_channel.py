"""Help desk intake channel (dashboard "By channel" + list Source)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-channel")

from types import SimpleNamespace as T

from grc.modules.helpdesk_native.tickets import ticket_channel

AGENTS = {"agent@bank.local"}


def _t(**kw):
    base = dict(email_account=None, via_customer_portal=False, raised_by=None)
    return T(**{**base, **kw})


def test_channels():
    assert ticket_channel(_t(), True, AGENTS) == "Security finding"
    assert ticket_channel(_t(email_account="helpdesk@bank.local"), False, AGENTS) == "Email"
    assert ticket_channel(_t(via_customer_portal=True), False, AGENTS) == "Portal"
    assert ticket_channel(_t(raised_by="Agent@bank.local"), False, AGENTS) == "Agent"
    assert ticket_channel(_t(raised_by="teller@bank.local"), False, AGENTS) == "Portal"
    assert ticket_channel(_t(), False, AGENTS) == "Agent"
    for r in ("api:siem-key", "alert:wazuh", "Integration:splunk"):
        assert ticket_channel(_t(raised_by=r), False, AGENTS) == "Integration"
