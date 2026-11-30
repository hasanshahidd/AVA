"""Sending the RCA (Avacom's rca/delivery.py over CAIVA's connectors): only the tenant's connected Teams, Slack,
Jira and ServiceNow connections are offered; each send goes through the connector's own client and is recorded,
audited and logged on the ticket, sent or not; the same RCA is not sent twice in a minute. No network: the HTTP
layer (requests.request) is faked."""
import json
from types import SimpleNamespace

import pytest
import requests

from test_helpdesk_rca import _inline, _problem, ai, client, db, tenant  # noqa: F401 — shared fixtures

from grc.models import AuditLog, HDRcaAudit, HDRcaDelivery, HDTicketActivity, IntegrationConnection
from grc.services.connector_credentials import encrypt_credentials


def _conn(db, kind, name, tid=1, status="connected", credentials=None, config=None, url="https://x.example"):
    c = IntegrationConnection(tenant_id=tid, integration_type=kind, category="collab", connection_name=name,
                              console_url=url, status=status, is_active=True, provider_config=config or {},
                              encrypted_credentials=encrypt_credentials(credentials or {}))
    db.add(c)
    db.commit()
    return c


class Wire:
    """requests.request, answering each host as its API would; keeps what was sent."""

    def __init__(self):
        self.calls, self.slack_ok = [], True

    def __call__(self, method, url, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, json=kwargs.get("json")))
        if "slack.com" in url:
            body = {"ok": True, "ts": "1"} if self.slack_ok else {"ok": False, "error": "channel_not_found"}
        elif "/rest/api/2/issue" in url:
            body = {"key": "OPS-7"}
        elif "/api/now/table/" in url:
            body = {"result": {"number": "INC0010001", "sys_id": "abc123"}}
        else:
            body = {}
        return SimpleNamespace(status_code=201 if "/api/now/" in url else 200, json=lambda: body, text=json.dumps(body))


@pytest.fixture
def wire(monkeypatch):
    from tests.connector_http_fake import offline_dns
    fake = Wire()
    monkeypatch.setattr(requests, "request", fake)
    offline_dns(monkeypatch)  # the SSRF guard resolves hosts; keep it offline
    return fake


@pytest.fixture
def analysed(db, client, ai):
    problem = _problem(db)
    assert client.post(f"/helpdesk/tickets/{problem.id}/rca").status_code == 202
    return problem


def _send(client, problem, conn):
    return client.post(f"/helpdesk/tickets/{problem.id}/rca/deliveries", json={"connection_id": str(conn.id)})


def test_only_the_tenants_connected_channels_are_offered(db, client, analysed):
    slack = _conn(db, "slack", "Ops Slack", credentials={"bot_token": "xoxb-1"})
    _conn(db, "jira_service_management", "Broken Jira", status="error")
    _conn(db, "slack", "Other bank", tid=2)
    _conn(db, "splunk", "SIEM")
    got = client.get(f"/helpdesk/tickets/{analysed.id}/rca/deliveries").json()
    assert got["channels"] == [{"provider_id": str(slack.id), "provider_type": "slack", "name": "Ops Slack",
                                "label": "Slack"}]
    assert got["deliveries"] == []


def test_slack_gets_the_rca_with_a_link_back_and_the_delivery_is_recorded_and_audited(db, client, analysed, wire):
    slack = _conn(db, "slack", "Ops Slack", credentials={"bot_token": "xoxb-1"}, config={"default_channel": "C01"})
    r = _send(client, analysed, slack)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "sent" and r.json()["provider_type"] == "slack"
    [call] = wire.calls
    assert call.url.endswith("/chat.postMessage") and call.json["channel"] == "C01"
    sent = json.dumps(call.json)
    assert "rotated certificate" in sent and f"/helpdesk/tickets/{analysed.id}" in sent and "Avacom" not in sent
    assert db.query(HDRcaDelivery).count() == 1
    assert db.query(AuditLog).filter(AuditLog.action == "rca.sent").count() == 1
    assert db.query(HDTicketActivity).filter(HDTicketActivity.ticket_id == analysed.id,
                                             HDTicketActivity.action.like("RCA sent%")).count() == 1
    again = _send(client, analysed, slack)
    assert again.status_code == 409 and "just sent" in again.json()["detail"]
    log = client.get(f"/helpdesk/tickets/{analysed.id}/rca/deliveries").json()["deliveries"]
    assert [d["status"] for d in log] == ["sent"]


def test_jira_and_servicenow_create_a_ticket_whose_reference_and_link_are_kept(db, client, analysed, wire):
    jira = _conn(db, "jira_service_management", "Jira", url="https://jira.example",
                 credentials={"email": "a@b.c", "api_token": "t"}, config={"project_key": "OPS"})
    snow = _conn(db, "servicenow", "ServiceNow", url="https://snow.example",
                 credentials={"username": "u", "password": "p"})
    issue = _send(client, analysed, jira).json()
    assert issue["status"] == "sent" and issue["reference"] == "OPS-7"
    assert issue["link"] == "https://jira.example/browse/OPS-7"
    fields = wire.calls[0].json["fields"]
    assert fields["project"] == {"key": "OPS"} and fields["labels"] == ["caiva-rca"]
    record = _send(client, analysed, snow).json()
    assert record["status"] == "sent" and record["reference"] == "INC0010001"
    assert wire.calls[1].url == "https://snow.example/api/now/table/incident"
    assert record["link"].startswith("https://snow.example/nav_to.do?uri=incident.do?sys_id=abc123")


def test_teams_posts_the_adaptive_card_to_the_connections_webhook(db, client, analysed, wire):
    teams = _conn(db, "msteams", "Teams", credentials={"webhook_url": "https://hook.example/wf"})
    assert _send(client, analysed, teams).json()["status"] == "sent"
    [call] = wire.calls
    assert call.url == "https://hook.example/wf"
    assert call.json["attachments"][0]["contentType"] == "application/vnd.microsoft.card.adaptive"


def test_a_refused_send_is_recorded_as_not_sent_with_the_channels_reason(db, client, analysed, wire):
    wire.slack_ok = False
    slack = _conn(db, "slack", "Ops Slack", credentials={"bot_token": "xoxb-1"}, config={"default_channel": "C01"})
    out = _send(client, analysed, slack).json()
    assert out["status"] == "failed" and "channel_not_found" in out["error"]
    assert db.query(HDRcaAudit).filter(HDRcaAudit.action == "RCA sent").count() == 1


def test_a_jira_connection_without_a_project_cannot_be_sent_to(db, client, analysed, wire):
    jira = _conn(db, "jira_service_management", "Jira", credentials={"email": "a@b.c", "api_token": "t"})
    r = _send(client, analysed, jira)
    assert r.status_code == 422 and "project key" in r.json()["detail"]
    assert wire.calls == []


def test_another_tenants_connection_or_a_ticket_without_an_rca_is_refused(db, client, ai, wire):
    other = _conn(db, "slack", "Other bank", tid=2, credentials={"bot_token": "xoxb-2"})
    problem = _problem(db)
    assert _send(client, problem, other).status_code == 404
    mine = _conn(db, "slack", "Ops Slack", credentials={"bot_token": "xoxb-1"}, config={"default_channel": "C01"})
    r = _send(client, problem, mine)
    assert r.status_code == 409 and "no RCA" in r.json()["detail"]
    assert wire.calls == []


def test_sending_needs_processes_manage_and_makes_no_route_without_it(db, client, analysed, wire):
    """Security fix: plain tickets:edit may not send an RCA out of CAIVA (nor create its route)."""
    from fastapi import HTTPException
    from grc.models import HDRcaRoute
    from grc.modules.helpdesk_native import common

    def deny():
        raise HTTPException(status_code=403, detail="Permission denied")
    client.app.dependency_overrides[common.require_processes_manage] = deny
    slack = _conn(db, "slack", "Ops Slack", credentials={"bot_token": "xoxb-1"}, config={"default_channel": "C01"})
    assert _send(client, analysed, slack).status_code == 403
    assert wire.calls == [] and db.query(HDRcaRoute).count() == 0 and db.query(HDRcaDelivery).count() == 0


def test_every_channel_gets_the_masked_rca(db, client, ai, wire, monkeypatch):
    """Security fix: the tenant's optional masks (IP addresses) and the usual ones (secrets, emails) apply to
    Teams, Slack, Jira and ServiceNow alike, not only the Teams bot."""
    from grc.modules.helpdesk_native.rca.rca import delivery
    from test_helpdesk_rca import _answer
    monkeypatch.setattr(delivery, "stored_masks", lambda tid: ("ip address",))
    ai.answer = {**_answer(), "summary": "Gateway 10.20.30.40 failed; ops@bank.com saw password=Hunter2xyz in logs."}
    problem = _problem(db)
    assert client.post(f"/helpdesk/tickets/{problem.id}/rca").status_code == 202
    conns = [_conn(db, "slack", "Slack", credentials={"bot_token": "xoxb-1"}, config={"default_channel": "C01"}),
             _conn(db, "msteams", "Teams", credentials={"webhook_url": "https://hook.example/wf"}),
             _conn(db, "jira_service_management", "Jira", url="https://jira.example",
                   credentials={"email": "a@b.c", "api_token": "t"}, config={"project_key": "OPS"}),
             _conn(db, "servicenow", "SNOW", url="https://snow.example", credentials={"username": "u", "password": "p"})]
    for c in conns:
        assert _send(client, problem, c).json()["status"] == "sent"
    assert len(wire.calls) == 4
    for call in wire.calls:
        sent = json.dumps(call.json)
        assert "Gateway" in sent, call.url
        for leaked in ("10.20.30.40", "ops@bank.com", "Hunter2xyz"):
            assert leaked not in sent, (call.url, leaked)


def test_a_webhook_on_an_internal_address_is_refused(db, client, analysed, wire):
    teams = _conn(db, "msteams", "Teams", credentials={"webhook_url": "http://169.254.169.254/latest/meta-data"})
    out = _send(client, analysed, teams).json()
    assert out["status"] == "failed" and wire.calls == []
