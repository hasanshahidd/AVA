"""Contract: Jira Cloud REST v3 (developer.atlassian.com/cloud/jira/platform/rest/v3).
Basic email:api_token; GET /rest/api/3/myself; POST /rest/api/3/issue {"fields"} -> 201 {"id","key"};
POST /rest/api/3/search/jql {"jql","fields","maxResults","nextPageToken"} -> {"issues","nextPageToken","isLast"}
(pages can be shorter than maxResults; a JQL naming a missing key -> 400); transitions GET/POST; comment POST."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import re

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.jira_service_management import JiraServiceManagementAdapter
from tests.vendor_mock import VendorMock, basic

EMAIL, TOKEN = "sec@bank.example", "atl-token-1"
TODO = {"name": "Open", "statusCategory": {"key": "new"}}
DONE = {"name": "Resolved", "statusCategory": {"key": "done"}}
PAGE = 20  # the server's own page cap, below the adapter's maxResults


@pytest.fixture()
def jira(monkeypatch):
    issues, comments = {}, []
    auth = basic(EMAIL, TOKEN)
    m = VendorMock()

    def create(r):
        f = r.json["fields"]
        if f.get("project", {}).get("key") != "SEC" or f.get("description", {}).get("type") != "doc":
            return 400, {"errors": {"project": "valid project and ADF description required"}}
        key = f"SEC-{len(issues) + 1}"
        issues[key] = {"id": str(10000 + len(issues)), "key": key,
                       "fields": {"summary": f["summary"], "status": TODO, "updated": "2026-11-28T10:00:00.000+0000"}}
        return 201, {"id": issues[key]["id"], "key": key, "self": f"{m.base}/rest/api/3/issue/{key}"}

    def search(r):
        keys = re.fullmatch(r"key in \((.*)\)", r.json["jql"]).group(1).split(",")
        missing = [k for k in keys if k not in issues]
        if missing:
            return 400, {"errorMessages": [f"An issue with key '{missing[0]}' does not exist for field 'key'."]}
        start = int(r.json.get("nextPageToken") or 0)
        page = keys[start:start + min(PAGE, r.json["maxResults"])]
        nxt = start + len(page)
        body = {"issues": [issues[k] for k in page], "isLast": nxt >= len(keys)}
        if nxt < len(keys):
            body["nextPageToken"] = str(nxt)
        return body

    def one(r):
        k = r.match.group(1)
        return issues[k] if k in issues else (404, {"errorMessages": ["Issue does not exist"]})

    def transition(r):
        if r.json["transition"]["id"] != "31":
            return 400, {"errorMessages": ["transition not valid"]}
        issues[r.match.group(1)]["fields"].update(status=DONE, resolution={"name": "Done"},
                                                  resolutiondate="2026-11-29T09:00:00.000+0000")
        return 204, None

    m.route("GET", "/rest/api/3/myself", auth=auth, reply={"accountId": "a1", "displayName": "CAIVA Bot"})
    m.route("POST", "/rest/api/3/issue", auth=auth, json={"fields"}, reply=create)
    m.route("POST", "/rest/api/3/search/jql", auth=auth, json={"jql", "fields", "maxResults"}, reply=search)
    m.route("GET", r"/rest/api/3/issue/([A-Z]+-\d+)", auth=auth, query={"fields"}, reply=one)
    m.route("POST", r"/rest/api/3/issue/([A-Z]+-\d+)/comment", auth=auth, json={"body"},
            reply=lambda r: (comments.append(r.json["body"]), (201, {"id": "c1"}))[1])
    m.route("GET", r"/rest/api/3/issue/([A-Z]+-\d+)/transitions", auth=auth,
            reply={"transitions": [{"id": "11", "name": "Start", "to": {"statusCategory": {"key": "indeterminate"}}},
                                   {"id": "31", "name": "Resolve", "to": DONE}]})
    m.route("POST", r"/rest/api/3/issue/([A-Z]+-\d+)/transitions", auth=auth, json={"transition"}, reply=transition)
    m.start(monkeypatch)
    yield m, issues, comments
    m.stop()


def _a(base, token=TOKEN):
    return JiraServiceManagementAdapter(console_url=base, credentials={"email": EMAIL, "api_token": token},
                                        config={"project_key": "SEC"})


def test_test_connection_ok_and_bad_token(jira):
    m = jira[0]
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "bad-tok").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-tok" not in bad.message


def test_push_paged_status_sync_and_close(jira):
    m, issues, comments = jira
    a = _a(m.base)
    keys = [a.create_ticket(TicketRequest(kind="vulnerability", summary=f"CVE-2026-{i}", description="Patch\nnow",
                                          severity="high", external_id=str(i))) for i in range(60)]
    st = a.fetch_statuses(keys + ["SEC-999"])  # one deleted key -> that batch falls back to per-key reads
    assert len(st) == 60 and {s.normalised_status for s in st} == {"new"}
    assert len(m.requests_to("/rest/api/3/search/jql")) >= 3  # nextPageToken followed within a 50-key batch
    assert a.close_ticket(keys[0], "fixed by patch")
    assert comments[0]["content"][0]["content"][0]["text"] == "fixed by patch"
    s = a.fetch_statuses([keys[0]])[0]
    assert s.normalised_status == "resolved" and s.resolution_note == "Done" and s.resolved_at.day == 29


def test_server_error_is_clean(jira):
    m = jira[0]
    m.route("POST", "/rest/api/3/issue", reply=(503, {"errorMessages": ["maintenance"]}))
    m.routes.insert(0, m.routes.pop())
    with pytest.raises(RuntimeError, match=r"create_ticket failed \(503\)"):
        _a(m.base).create_ticket(TicketRequest(kind="vulnerability", summary="s", description="d",
                                               severity="low", external_id="1"))
