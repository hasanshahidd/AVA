"""Offline contract tests for the ticketing connectors added on hd/connectors:
Jira Service Management, Freshservice, Zendesk, ManageEngine ServiceDesk Plus.

Each adapter is driven against the vendor's documented request/response shapes
via FakeHTTP (no network): test_connection ok/fail, push mapping, status
sync-back normalisation, close, and a 401 that must not leak the secret.
"""
import json

import pytest

from grc.modules.connectors.base import TicketingAdapter, TicketRequest
from grc.modules.connectors.providers import (
    freshservice, jira_service_management as jira, manageengine_sdp as sdp, zendesk,
)

from tests._connector_fakes import FakeHTTP, FakeResp

SECRET = "s3cr3t-token-value"
REQ = TicketRequest(kind="vulnerability", summary="CVE-2024-6387 on web01", description="regreSSHion",
                    severity="critical", external_id="42",
                    extra_fields={"vuln_id": "VULN-42", "cve_id": "CVE-2024-6387"})


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def _jira(**cfg):
    return jira.JiraServiceManagementAdapter(console_url="https://acme.atlassian.net",
                                             credentials={"email": "sec@acme.io", "api_token": SECRET},
                                             config={"project_key": "SEC", **cfg})


def _fresh():
    return freshservice.FreshserviceAdapter(console_url="https://acme.freshservice.com",
                                            credentials={"api_key": SECRET},
                                            config={"requester_email": "sec@acme.io", "group_id": "17"})


def _zd():
    return zendesk.ZendeskAdapter(console_url="https://acme.zendesk.com",
                                  credentials={"email": "sec@acme.io", "api_token": SECRET},
                                  config={"group_id": "9"})


def _sdp():
    return sdp.ManageEngineSdpAdapter(console_url="https://sdp.acme.local:8080",
                                      credentials={"api_key": SECRET},
                                      config={"requester_email": "sec@acme.io", "group": "Security"})


ALL = [(_jira, "/rest/api/3/myself"), (_fresh, "/api/v2/tickets"),
       (_zd, "/api/v2/users/me.json"), (_sdp, "/api/v3/requests")]


# ── Shared contract ──────────────────────────────────────────────────

@pytest.mark.parametrize("mod", [jira, freshservice, zendesk, sdp])
def test_meta_registrable_not_beta(mod):
    meta = mod.META
    assert meta.category == "ticketing" and meta.beta is False and not meta.internal
    assert issubclass(meta.adapter_cls, TicketingAdapter) and meta.docs_url.startswith("https://")
    for f in meta.fields:
        if f.kind == "password":
            assert f.is_credential, f.key
        if f.key == "console_url":
            assert not f.is_credential


@pytest.mark.parametrize("make,path", ALL)
def test_auth_failure_is_clean(fake, make, path):
    fake.add("GET", path, status=401, text=f"denied for {SECRET}")
    r = make().test_connection()
    assert not r.success and "authentication rejected (401)" in r.message and SECRET not in r.message


@pytest.mark.parametrize("make,path", ALL)
def test_rejects_non_http_url(fake, make, path):
    a = make()
    a.console_url = "file:///etc/passwd"
    r = a.test_connection()
    assert not r.success and "http(s)" in r.message and not fake.calls


# ── Jira Service Management ─────────────────────────────────────────

def test_jira_test_connection(fake):
    fake.add("GET", "/rest/api/3/myself", json={"displayName": "Sec Bot"})
    r = _jira().test_connection()
    assert r.success and r.details["account"] == "Sec Bot"
    _, kw = fake.last("GET", "/myself")
    assert kw["auth"] == ("sec@acme.io", SECRET) and kw["verify"] is True


def test_jira_create_maps_adf_and_priority(fake):
    fake.add("POST", "/rest/api/3/issue", status=201, json={"id": "10001", "key": "SEC-7"})
    assert _jira(issue_type="Incident", set_priority="true").create_ticket(REQ) == "SEC-7"
    fields = fake.last("POST", "/issue")[1]["json"]["fields"]
    assert fields["project"] == {"key": "SEC"} and fields["issuetype"] == {"name": "Incident"}
    assert fields["priority"] == {"name": "Highest"}
    text = json.dumps(fields["description"])
    assert fields["description"]["type"] == "doc" and "regreSSHion" in text and "VULN-42" in text
    assert "vuln_id" not in fields  # extra_fields never leak into vendor payloads


def test_jira_create_without_priority_by_default(fake):
    fake.add("POST", "/rest/api/3/issue", status=201, json={"key": "SEC-8"})
    _jira().create_ticket(REQ)
    assert "priority" not in fake.last("POST", "/issue")[1]["json"]["fields"]


def _issue(key, name, cat, resolution=None):
    return {"key": key, "fields": {"status": {"name": name, "statusCategory": {"key": cat}},
                                   "resolution": resolution, "resolutiondate": "2026-11-20T10:00:00.000+0000",
                                   "updated": "2026-11-20T10:05:00.000+0000"}}


def test_jira_fetch_statuses_batches_and_normalises(fake):
    fake.add("POST", "/rest/api/3/search/jql", json={"issues": [
        _issue("SEC-1", "To Do", "new"), _issue("SEC-2", "Waiting for support", "indeterminate"),
        _issue("SEC-3", "Resolved", "done", {"name": "Done"}), _issue("SEC-4", "Closed", "done"),
        _issue("SEC-5", "Canceled", "done"), _issue("SEC-6", "In Progress", "indeterminate")]})
    st = {s.external_id: s for s in _jira().fetch_statuses([f"SEC-{i}" for i in range(1, 7)])}
    assert [st[f"SEC-{i}"].normalised_status for i in range(1, 7)] == \
        ["new", "on_hold", "resolved", "closed", "cancelled", "in_progress"]
    assert st["SEC-3"].resolution_note == "Done" and st["SEC-3"].resolved_at.year == 2026
    assert fake.last("POST", "/search/jql")[1]["json"]["jql"] == "key in (SEC-1,SEC-2,SEC-3,SEC-4,SEC-5,SEC-6)"


def test_jira_fetch_statuses_falls_back_when_a_key_is_gone(fake):
    fake.add("POST", "/rest/api/3/search/jql", status=400, json={"errorMessages": ["does not exist"]})
    fake.add("GET", "/rest/api/3/issue/SEC-1", json=_issue("SEC-1", "Done", "done"))
    fake.add("GET", "/rest/api/3/issue/SEC-9", status=404, json={})
    st = _jira().fetch_statuses(["SEC-1", "SEC-9"])
    assert [(s.external_id, s.normalised_status) for s in st] == [("SEC-1", "resolved")]


def test_jira_close_comments_then_transitions(fake):
    fake.add("POST", "/issue/SEC-7/comment", status=201, json={"id": "1"})
    fake.add("GET", "/issue/SEC-7/transitions", json={"transitions": [
        {"id": "11", "name": "Start", "to": {"statusCategory": {"key": "indeterminate"}}},
        {"id": "31", "name": "Done", "to": {"statusCategory": {"key": "done"}}}]})
    fake.add("POST", "/issue/SEC-7/transitions", status=204)
    assert _jira().close_ticket("SEC-7", "Patched to 9.8p1") is True
    assert fake.last("POST", "/transitions")[1]["json"] == {"transition": {"id": "31"}}
    assert "Patched" in json.dumps(fake.last("POST", "/comment")[1]["json"])


# ── Freshservice ─────────────────────────────────────────────────────

def test_freshservice_test_connection(fake):
    fake.add("GET", "/api/v2/tickets", json={"tickets": []})
    r = _fresh().test_connection()
    assert r.success
    assert fake.last("GET")[1]["auth"] == (SECRET, "X")


def test_freshservice_create_maps_fields(fake):
    fake.add("POST", "/api/v2/tickets", status=201, json={"ticket": {"id": 501, "status": 2}})
    assert _fresh().create_ticket(REQ) == "501"
    t = fake.last("POST", "/api/v2/tickets")[1]["json"]
    assert t["priority"] == 4 and t["status"] == 2 and t["email"] == "sec@acme.io" and t["group_id"] == 17
    assert "regreSSHion" in t["description"] and "vuln_id" not in t


def test_freshservice_fetch_statuses(fake):
    fake.add("GET", "/api/v2/tickets/501", json={"ticket": {
        "id": 501, "status": 4, "updated_at": "2026-11-21T09:00:00Z",
        "stats": {"resolved_at": "2026-11-21T08:59:00Z"}}})
    fake.add("GET", "/api/v2/tickets/502", json={"ticket": {"id": 502, "status": 3}})
    fake.add("GET", "/api/v2/tickets/503", status=404, json={"code": "access_denied"})
    st = _fresh().fetch_statuses(["501", "502", "503"])
    assert [(s.external_id, s.normalised_status, s.status) for s in st] == \
        [("501", "resolved", "Resolved"), ("502", "on_hold", "Pending")]
    assert st[0].resolved_at.hour == 8


def test_freshservice_close_adds_note_and_resolves(fake):
    fake.add("POST", "/tickets/501/notes", status=201, json={"conversation": {"id": 1}})
    fake.add("PUT", "/api/v2/tickets/501", json={"ticket": {"id": 501, "status": 4}})
    assert _fresh().close_ticket("501", "Patched") is True
    assert fake.last("PUT")[1]["json"] == {"status": 4}


# ── Zendesk ──────────────────────────────────────────────────────────

def test_zendesk_test_connection_and_anonymous(fake):
    fake.add("GET", "/api/v2/users/me.json", json={"user": {"id": 7, "email": "sec@acme.io", "role": "agent"}})
    r = _zd().test_connection()
    assert r.success and fake.last("GET")[1]["auth"] == ("sec@acme.io/token", SECRET)


def test_zendesk_anonymous_user_is_failure(fake):
    fake.add("GET", "/api/v2/users/me.json", json={"user": {"id": None, "role": "end-user"}})
    assert not _zd().test_connection().success


def test_zendesk_create_maps_fields(fake):
    fake.add("POST", "/api/v2/tickets.json", status=201, json={"ticket": {"id": 35436}})
    assert _zd().create_ticket(REQ) == "35436"
    t = fake.last("POST")[1]["json"]["ticket"]
    assert t["priority"] == "urgent" and t["group_id"] == 9 and "CVE-2024-6387" in t["comment"]["body"]


def test_zendesk_fetch_statuses_show_many(fake):
    fake.add("GET", "/api/v2/tickets/show_many.json", json={"tickets": [
        {"id": 1, "status": "open"}, {"id": 2, "status": "solved", "updated_at": "2026-11-21T09:00:00Z"},
        {"id": 3, "status": "hold"}, {"id": 4, "status": "closed"}]})
    st = _zd().fetch_statuses(["1", "2", "3", "4", "5"])
    assert [(s.external_id, s.normalised_status) for s in st] == \
        [("1", "in_progress"), ("2", "resolved"), ("3", "on_hold"), ("4", "closed")]
    assert fake.last("GET")[1]["params"] == {"ids": "1,2,3,4,5"}


def test_zendesk_close_solves_with_private_note(fake):
    fake.add("PUT", "/api/v2/tickets/1.json", json={"ticket": {"id": 1, "status": "solved"}})
    assert _zd().close_ticket("1", "Patched") is True
    assert fake.last("PUT")[1]["json"] == {"ticket": {"status": "solved",
                                                      "comment": {"body": "Patched", "public": False}}}


# ── ManageEngine ServiceDesk Plus ────────────────────────────────────

def test_sdp_test_connection(fake):
    fake.add("GET", "/api/v3/requests", json={"requests": [], "response_status": [{"status": "success"}]})
    r = _sdp().test_connection()
    assert r.success
    _, kw = fake.last("GET")
    assert kw["headers"]["authtoken"] == SECRET
    assert json.loads(kw["params"]["input_data"]) == {"list_info": {"row_count": 1}}


def test_sdp_create_maps_input_data(fake):
    fake.add("POST", "/api/v3/requests", status=201, json={
        "request": {"id": "123456000000201", "status": {"name": "Open"}},
        "response_status": {"status_code": 2000, "status": "success"}})
    assert _sdp().create_ticket(REQ) == "123456000000201"
    r = json.loads(fake.last("POST")[1]["data"]["input_data"])["request"]
    assert r["priority"] == {"name": "High"} and r["group"] == {"name": "Security"}
    assert r["requester"] == {"email_id": "sec@acme.io"} and "VULN-42" in r["description"]


def test_sdp_failed_response_status_raises(fake):
    fake.add("POST", "/api/v3/requests", json={"response_status": {
        "status_code": 4000, "status": "failed", "messages": [{"message": "Invalid group"}]}})
    with pytest.raises(RuntimeError, match="Invalid group"):
        _sdp().create_ticket(REQ)


def test_sdp_fetch_statuses(fake):
    fake.add("GET", "/api/v3/requests/1", json={"request": {
        "id": "1", "status": {"name": "Resolved"}, "resolution": {"content": "Patched"},
        "resolved_time": {"value": "1763715600000", "display_value": "Nov 21, 2025"},
        "last_updated_time": {"value": "1763715600000"}}, "response_status": {"status": "success"}})
    fake.add("GET", "/api/v3/requests/2", json={"request": {"id": "2", "status": {"name": "Onhold"}}})
    fake.add("GET", "/api/v3/requests/3", status=404, json={})
    st = _sdp().fetch_statuses(["1", "2", "3"])
    assert [(s.external_id, s.normalised_status) for s in st] == [("1", "resolved"), ("2", "on_hold")]
    assert st[0].resolution_note == "Patched" and st[0].resolved_at.year == 2025


def test_sdp_close_resolves_with_resolution(fake):
    fake.add("PUT", "/api/v3/requests/1", json={"request": {"id": "1"}, "response_status": {"status": "success"}})
    assert _sdp().close_ticket("1", "Patched") is True
    assert json.loads(fake.last("PUT")[1]["data"]["input_data"]) == {
        "request": {"status": {"name": "Resolved"}, "resolution": {"content": "Patched"}}}
