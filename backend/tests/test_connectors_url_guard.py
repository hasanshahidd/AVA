"""Security-review fixes (night-h): the SSRF guard on operator-supplied connector / webhook URLs
(http/https only, no internal addresses unless allow-listed, no redirects, no response bodies in
errors), the collab channel-post hardening, and the portal CSAT input bounds. No network: DNS is
faked through url_guard._resolve."""
import os

os.environ.setdefault("SESSION_SECRET", "test-url-guard")

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from grc.modules.connectors import url_guard
from grc.modules.connectors.providers import _saas_http
from tests._connector_fakes import FakeHTTP, FakeResp


@pytest.fixture
def dns(monkeypatch):
    table = {}
    monkeypatch.setattr(url_guard, "_resolve", lambda host, port: table.get(host, [host]))
    monkeypatch.delenv(url_guard.ALLOW_ENV, raising=False)
    return table


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://[fc00::1]/",
    "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.1/", "http://0.0.0.0/", "http://224.0.0.1/",
    "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/", "http://100.64.0.1/",
    "file:///etc/passwd", "gopher://x/", "https:///nohost",
])
def test_internal_and_non_http_urls_are_refused(dns, url):
    with pytest.raises(url_guard.UnsafeURL):
        url_guard.check_url(url)


def test_a_name_resolving_to_an_internal_address_is_refused(dns):
    dns["jira.bank.example"] = ["93.184.216.34", "10.1.2.3"]  # every address must be public
    with pytest.raises(url_guard.UnsafeURL, match="private"):
        url_guard.check_url("https://jira.bank.example/rest")
    dns["ok.example"] = ["93.184.216.34"]
    assert url_guard.check_url("https://ok.example/x") == "https://ok.example/x"


def test_allow_list_opens_named_on_prem_hosts_but_never_metadata(dns, monkeypatch):
    dns["jira.corp.local"] = ["10.1.2.3"]
    dns["evil.corp.local"] = ["169.254.169.254"]
    dns["other.corp.local"] = ["10.1.2.4"]
    monkeypatch.setenv(url_guard.ALLOW_ENV, "jira.corp.local, evil.corp.local,10.9.9.9")
    assert url_guard.check_url("https://JIRA.corp.local/x")
    assert url_guard.check_url("http://10.9.9.9:8080/")
    with pytest.raises(url_guard.UnsafeURL):
        url_guard.check_url("https://evil.corp.local/")
    with pytest.raises(url_guard.UnsafeURL):
        url_guard.check_url("https://other.corp.local/")  # private, and not listed


def test_unresolvable_host_is_refused(monkeypatch):
    def boom(host, port):
        raise OSError("no such host")
    monkeypatch.setattr(url_guard, "_resolve", boom)
    with pytest.raises(url_guard.UnsafeURL, match="resolved"):
        url_guard.check_url("https://nowhere.example/")


def test_saas_http_guards_base_url_disables_redirects_and_never_echoes_the_body(monkeypatch):
    fake = FakeHTTP(monkeypatch)
    with pytest.raises(RuntimeError):
        _saas_http.base_url("http://169.254.169.254", "X")
    fake.add("GET", "/api", FakeResp(500, text="SECRET-BODY stack trace"))
    resp = _saas_http.http("GET", f"{_saas_http.base_url('https://svc.example', 'X')}/api", label="X")
    assert fake.calls[-1][2]["allow_redirects"] is False
    with pytest.raises(RuntimeError) as e:
        _saas_http.check(resp, "X", "list")
    assert "500" in str(e.value) and "SECRET-BODY" not in str(e.value)


def test_connector_save_refuses_an_internal_url(dns):
    from grc.modules.connectors import router as conn_router
    meta = conn_router.PROVIDER_REGISTRY["jira_service_management"]
    with pytest.raises(HTTPException) as e:
        conn_router._check_urls(meta, {}, "http://169.254.169.254/")
    assert e.value.status_code == 400 and url_guard.ALLOW_ENV in e.value.detail
    dns["acme.atlassian.net"] = ["93.184.216.34"]
    conn_router._check_urls(meta, {}, "https://acme.atlassian.net")


def test_servicenow_requests_are_guarded_and_not_redirected(monkeypatch, dns):
    from grc.modules.connectors.providers import servicenow
    fake = FakeHTTP(monkeypatch)
    monkeypatch.setattr(url_guard, "_resolve", lambda host, port: {"snow.example": ["93.184.216.34"]}.get(host, [host]))
    fake.add("GET", "/api/now", FakeResp(200, json={"result": []}))
    a = servicenow.ServiceNowAdapter(console_url="https://snow.example", credentials={"username": "u", "password": "p"},
                                     config={})
    a._request("GET", "/api/now/table/incident")
    assert fake.calls[-1][2]["allow_redirects"] is False
    a.console_url = "http://127.0.0.1:8080"
    with pytest.raises(url_guard.UnsafeURL):
        a._request("GET", "/api/now/table/incident")


# ─── collab channel posts ───────────────────────────────────────────────────
def test_post_errors_keep_only_the_status_code():
    from grc.modules.helpdesk_native import collab_posts
    assert collab_posts.safe_error(RuntimeError("send_message failed (403): {\"secret\": \"SECRET-BODY\"}")) == \
        "the channel answered HTTP 403"
    assert "SECRET" not in collab_posts.safe_error(RuntimeError("Slack chat.postMessage failed: SECRET-BODY"))
    assert collab_posts.safe_error(LookupError("the connection is missing")) == "the connection is missing"


def test_channel_id_rejects_dot_dot_and_slash():
    from grc.modules.helpdesk_native import collab_posts
    for bad in ("..", "a..b", "a/b", "../x"):
        with pytest.raises(ValidationError):
            collab_posts.PostBody(connection_id=1, events=["sla_breached"], channel_id=bad)
    assert collab_posts.PostBody(connection_id=1, events=["sla_breached"], channel_id="19:a.b@thread.tacv2")


def test_posts_run_on_a_small_bounded_pool():
    from grc.modules.helpdesk_native import collab_posts
    assert collab_posts._POOL._max_workers <= 4
    done = []
    collab_posts._spawn(done.append, 1)
    collab_posts._POOL.submit(lambda: None).result(timeout=5)
    assert done == [1]


# ─── portal CSAT bounds ─────────────────────────────────────────────────────
@pytest.mark.parametrize("rating", [0, -0.2, 1.01, 5, float("nan"), float("inf")])
def test_portal_feedback_rating_is_on_the_email_scale(rating):
    from grc.modules.helpdesk_native import portal
    with pytest.raises(ValidationError):
        portal.FeedbackSubmit(rating=rating)


def test_portal_feedback_comment_is_capped():
    from grc.modules.helpdesk_native import portal
    assert portal.FeedbackSubmit(rating=0.2, comment="x" * 2000).rating == 0.2
    with pytest.raises(ValidationError):
        portal.FeedbackSubmit(rating=1, comment="x" * 2001)
