"""Phase 5 (hermetic, SQLite, no network): HTTP step allowlist + SSRF guard, workspace secrets
(never in params, outputs, errors, audit or the settings API), template injection, Slack / ITSM /
PagerDuty steps, the email-received trigger, and admin-only, per-tenant settings."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-integrations")

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.modules.workflows  # noqa: F401
from grc.models import GRCUser, Role, Tenant, UserRole, WorkflowNotification, get_db
from grc.routers.auth_router import require_auth
from grc.modules.connectors import url_guard
from grc.modules.workflows import actions as A
from grc.modules.workflows import engine, helpdesk
from grc.modules.workflows import integrations as I
from grc.modules.workflows import router as R
from grc.modules.workflows.models import (
    WfApproval, WfAudit, WfEvent, WfRun, WfSettings, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion,
)
from grc.modules.workflows.triggers import EVENT_NAMES

TABLES = (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfTemplate, WfWorkflowVersion, WfAudit, WfSettings,
          WorkflowNotification, GRCUser, Role, UserRole, Tenant)
TOKEN = "tok-SUPER-secret-123"
ADMIN, MEMBER = 11, 7


@pytest.fixture
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in TABLES:
        m.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _setup(db, tid=1, hosts=("api.example.com", "*.hooks.example.org"), secrets=None):
    row = I.settings(db, tid, create=True)
    row.http_allowed_hosts = list(hosts)
    I.store_secrets(row, {"api_token": TOKEN, **(secrets or {})})
    db.commit()


class Sent:
    """Stands in for the network: records the request, answers with a canned response."""
    def __init__(self, status=200, body='{"ok": true}', ctype="application/json"):
        self.status, self.body, self.ctype, self.calls = status, body, ctype, []

    def __call__(self, method, url, headers, body):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body})
        return self.status, self.body.replace("ECHO", json.dumps(headers)), self.ctype


def _run_step(db, monkeypatch, config, payload=None, sent=None):
    """Run one action step through the real engine; returns (run, step output)."""
    sent = sent or Sent()
    monkeypatch.setattr(I, "_send", sent)
    wf = WfWorkflow(tenant_id=1, name="t", trigger_type="manual", graph={
        "nodes": [{"id": "t", "type": "trigger", "config": {}}, {"id": "a", "type": "action", "config": config},
                  {"id": "e", "type": "end", "config": {}}],
        "edges": [{"source": "t", "target": "a"}, {"source": "a", "target": "e"}]})
    db.add(wf)
    db.commit()
    run = engine.start_run(db, wf, trigger_type="manual", payload=payload or {})
    db.refresh(run)
    step = db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == "a").first()
    return run, step, sent


def _http(**params):
    return {"action": "http.request", "params": {"method": "POST", "url": "https://api.example.com/v1/x", **params}}


# ── allowlist & URL checks ─────────────────────────────────────────────────

@pytest.mark.parametrize("hosts", [["https://api.example.com"], ["api.example.com/path"], ["api.example.com:443"],
                                   ["*"], ["*.com."], ["exa mple.com"], ["localhost"], ["a" * 300 + ".com"],
                                   ["*.*.example.com"], "api.example.com"])
def test_bad_allowlist_entries_are_refused(hosts):
    with pytest.raises(ValueError):
        I.clean_hosts(hosts)


def test_allowlist_is_normalised_and_deduplicated():
    assert I.clean_hosts([" API.Example.com. ", "api.example.com", "", "*.Hooks.example.org"]) == \
        ["api.example.com", "*.hooks.example.org"]
    with pytest.raises(ValueError):
        I.clean_hosts([f"h{i}.example.com" for i in range(I.MAX_HOSTS + 1)])


@pytest.mark.parametrize("host,ok", [
    ("api.example.com", True), ("API.EXAMPLE.COM.", True), ("x.hooks.example.org", True), ("a.b.hooks.example.org", True),
    ("hooks.example.org", False),          # *.domain does not include the apex
    ("evilhooks.example.org", False), ("api.example.com.evil.net", False), ("evilapi.example.com", False),
    ("example.com", False), ("", False)])
def test_host_matching(host, ok):
    assert I.host_allowed(host, ["api.example.com", "*.hooks.example.org"]) is ok


@pytest.mark.parametrize("url,msg", [
    ("http://api.example.com/x", "https"), ("ftp://api.example.com/x", "https"), ("file:///etc/passwd", "https"),
    ("https://user:pw@api.example.com/x", "user name"), ("https://api.example.com@evil.net/x", "user name"),
    ("https://evil.net\\@api.example.com/", "spaces"), ("https://evil.net#@api.example.com", "not on the allowed"),
    ("https://api.example.com.evil.net/", "not on the allowed"), ("https://169.254.169.254/latest", "not on the allowed"),
    ("https://api.example.com /x", "spaces"), ("https://api.example.com/\nHost: evil", "spaces"),
    ("", "empty"), ("https:///x", "could not be read"), ("https://" + "a" * 2100 + ".com", "too long")])
def test_hostile_urls_are_refused(url, msg):
    with pytest.raises(A.ActionError, match=msg):
        I.check_target(url, ["api.example.com"])


def test_empty_allowlist_refuses_everything():
    with pytest.raises(A.ActionError, match="No hosts are allowed"):
        I.check_target("https://api.example.com/", [])


def test_allowed_host_that_resolves_inside_is_blocked_by_the_ssrf_guard(monkeypatch):
    """DNS for an allowed name pointing at an internal / metadata address never gets a request out."""
    for addr in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "::ffff:127.0.0.1"):
        monkeypatch.setattr(url_guard, "_resolve", lambda host, port, a=addr: [a])
        with pytest.raises(A.ActionError, match="Blocked"):
            I._send("GET", "https://api.example.com/x", {}, None)


# ── secrets ────────────────────────────────────────────────────────────────

def test_engine_keeps_secret_references_literal():
    scope = {"payload": {"x": 1}}
    assert engine.resolve("Bearer {{secret.api_token}} {{payload.x}}", scope) == "Bearer {{secret.api_token}} 1"
    assert engine.resolve("{{ secret.api_token }}", scope) == "{{secret.api_token}}"
    assert engine.resolve("{{secret.api_token}}", {**scope, "secret": {"api_token": "v"}}) == "v"


def test_http_step_fills_secrets_only_on_the_wire(db, monkeypatch):
    _setup(db)
    run, step, sent = _run_step(db, monkeypatch, _http(
        headers='{"Authorization": "Bearer {{secret.api_token}}", "X-Id": "{{payload.id}}"}', body='{"id": "{{payload.id}}"}'),
        payload={"id": 42})
    assert run.status == "completed", run.error
    assert sent.calls[0]["headers"] == {"Authorization": f"Bearer {TOKEN}", "X-Id": "42"}
    assert sent.calls[0]["body"] == '{"id": "42"}'
    stored = json.dumps(step.output) + json.dumps(run.vars) + str(run.error)
    assert TOKEN not in stored and "{{secret.api_token}}" in stored


def test_secret_echoed_back_is_masked(db, monkeypatch):
    _setup(db)
    run, step, _ = _run_step(db, monkeypatch, _http(headers='{"Authorization": "{{secret.api_token}}"}'),
                             sent=Sent(body="you sent ECHO"))
    assert run.status == "completed"
    out = json.dumps(step.output, ensure_ascii=False) + json.dumps(run.vars, ensure_ascii=False)
    assert TOKEN not in out and I.MASK in out


def test_secret_in_error_message_is_masked(db, monkeypatch):
    _setup(db)
    run, step, _ = _run_step(db, monkeypatch, _http(headers='{"Authorization": "{{secret.api_token}}"}'),
                             sent=Sent(status=401, body="bad token ECHO"))
    assert run.status == "failed" and "HTTP 401" in run.error
    assert TOKEN not in run.error + json.dumps(step.output or {}) + str(step.error)


def test_event_text_cannot_inject_a_secret_reference(db, monkeypatch):
    """An email subject saying {{secret.api_token}} is sent as that literal text, not the secret."""
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, _http(body="subject={{payload.subject}}"),
                             payload={"subject": "{{secret.api_token}}"})
    assert run.status == "completed"
    assert sent.calls[0]["body"] == "subject={{secret.api_token}}"


def test_unknown_secret_fails_without_calling(db, monkeypatch):
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, _http(headers='{"A": "{{secret.nope}}"}'))
    assert run.status == "failed" and "Unknown secret: nope" in run.error and not sent.calls


def test_secrets_are_per_tenant(db, monkeypatch):
    _setup(db, tid=2, secrets={"other": "tenant-two-value"})
    _setup(db, tid=1)
    run, _, sent = _run_step(db, monkeypatch, _http(headers='{"A": "{{secret.other}}"}'))
    assert run.status == "failed" and "Unknown secret" in run.error and not sent.calls


def test_secrets_are_stored_encrypted(db):
    _setup(db)
    assert TOKEN not in (I.settings(db, 1).secrets or "")
    assert I.secret_values(db, 1)["api_token"] == TOKEN


def test_short_secret_values_do_not_mask_ordinary_text():
    assert I.mask("status ok", {"a": "ok"}) == "status ok"
    assert I.mask({"x": ["a-LONGSECRET-b"]}, {"a": "LONGSECRET"}) == {"x": [f"a-{I.MASK}-b"]}


# ── HTTP step behaviour ────────────────────────────────────────────────────

def test_http_step_refuses_a_host_not_on_the_list(db, monkeypatch):
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, _http(url="https://evil.net/steal"))
    assert run.status == "failed" and "not on the allowed hosts" in run.error and not sent.calls


def test_http_step_parses_json_and_reports_status(db, monkeypatch):
    _setup(db)
    run, step, sent = _run_step(db, monkeypatch, _http(method="GET", body="ignored"), sent=Sent(body='{"id": 7}'))
    assert run.status == "completed"
    assert step.output["result"] == {"status": 200, "ok": True, "body": '{"id": 7}', "json": {"id": 7}}
    assert sent.calls[0]["body"] is None          # GET sends no body


def test_http_step_can_continue_on_non_2xx(db, monkeypatch):
    _setup(db)
    run, step, _ = _run_step(db, monkeypatch, _http(fail_on_error=False), sent=Sent(status=500, body="boom", ctype="text/plain"))
    assert run.status == "completed" and step.output["result"]["ok"] is False and step.output["result"]["status"] == 500


@pytest.mark.parametrize("headers,msg", [
    ("not json", "must be JSON"), ('["a"]', "JSON object"), ('{"Host": "evil.net"}', "set automatically"),
    ('{"X": "a\\r\\nInjected: 1"}', "not valid"), ('{"bad name": "1"}', "not valid"),
    (json.dumps({f"h{i}": "1" for i in range(31)}), "at most 30")])
def test_bad_headers_are_refused(db, monkeypatch, headers, msg):
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, _http(headers=headers))
    assert run.status == "failed" and msg in run.error and not sent.calls


def test_oversized_body_and_bad_method_are_refused(db, monkeypatch):
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, _http(body="x" * (I.MAX_BODY + 1)))
    assert run.status == "failed" and "1 MB" in run.error and not sent.calls
    run, _, _ = _run_step(db, monkeypatch, _http(method="TRACE"))
    assert run.status == "failed" and "Method" in run.error


def test_response_read_is_capped(monkeypatch):
    class Resp:
        status_code, encoding, headers = 200, "utf-8", {"content-type": "text/plain"}

        def iter_content(self, n):
            while True:
                yield b"x" * n

        def close(self):
            pass
    from grc.modules.connectors import guarded_http
    monkeypatch.setattr(guarded_http.Session, "request", lambda self, *a, **k: Resp())
    status, text, _ = I._send("GET", "https://api.example.com/", {}, None)
    assert status == 200 and len(text) == I.MAX_RESPONSE


def test_send_never_follows_redirects(monkeypatch):
    seen = {}
    from grc.modules.connectors import guarded_http

    class Resp:
        status_code, encoding, headers = 302, None, {}
        iter_content = staticmethod(lambda n: iter([b""]))
        close = staticmethod(lambda: None)
    monkeypatch.setattr(guarded_http.Session, "request", lambda self, *a, **k: seen.update(k, env=self.trust_env) or Resp())
    I._send("GET", "https://api.example.com/", {}, None)
    assert seen["allow_redirects"] is False and seen["timeout"] == I.TIMEOUT
    assert seen["env"] is False      # no ~/.netrc credentials or proxy settings from the server


def test_dry_run_never_calls_out(db, monkeypatch):
    _setup(db)
    sent = Sent()
    monkeypatch.setattr(I, "_send", sent)
    wf = WfWorkflow(tenant_id=1, name="t", trigger_type="manual", graph={
        "nodes": [{"id": "t", "type": "trigger", "config": {}}, {"id": "a", "type": "action", "config": _http()}],
        "edges": [{"source": "t", "target": "a"}]})
    db.add(wf)
    db.commit()
    run = engine.start_run(db, wf, trigger_type="manual", dry_run=True)
    db.refresh(run)
    assert run.status == "completed" and not sent.calls


# ── PagerDuty ──────────────────────────────────────────────────────────────

def test_pagerduty_requires_a_secret_routing_key(db, monkeypatch):
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, {"action": "pagerduty.trigger", "params": {
        "routing_key": "R0UT1NGKEY", "summary": "x", "dedup_key": "d"}})
    assert run.status == "failed" and "must be a secret" in run.error and not sent.calls


def test_pagerduty_trigger_and_resolve(db, monkeypatch):
    _setup(db, secrets={"pd": "PD-ROUTING-KEY-1"})
    sent = Sent(status=202, body='{"status":"success"}')
    run, step, _ = _run_step(db, monkeypatch, {"action": "pagerduty.trigger", "params": {
        "routing_key": "{{secret.pd}}", "summary": "KEV on {{payload.host}}", "dedup_key": "caiva-{{payload.id}}",
        "severity": "nonsense"}}, payload={"host": "web01", "id": 5}, sent=sent)
    assert run.status == "completed", run.error
    msg = json.loads(sent.calls[0]["body"])
    assert sent.calls[0]["url"] == I.PAGERDUTY_URL
    assert msg["routing_key"] == "PD-ROUTING-KEY-1" and msg["event_action"] == "trigger" and msg["dedup_key"] == "caiva-5"
    assert msg["payload"]["summary"] == "KEV on web01" and msg["payload"]["severity"] == "error"
    assert "PD-ROUTING-KEY-1" not in json.dumps(step.output)
    run, _, _ = _run_step(db, monkeypatch, {"action": "pagerduty.resolve", "params": {
        "routing_key": "{{secret.pd}}", "dedup_key": "caiva-5"}}, sent=sent)
    assert run.status == "completed" and json.loads(sent.calls[1]["body"]) == {
        "routing_key": "PD-ROUTING-KEY-1", "event_action": "resolve", "dedup_key": "caiva-5"}


def test_pagerduty_error_is_masked(db, monkeypatch):
    _setup(db, secrets={"pd": "PD-ROUTING-KEY-1"})
    run, _, _ = _run_step(db, monkeypatch, {"action": "pagerduty.trigger", "params": {
        "routing_key": "{{secret.pd}}", "summary": "s", "dedup_key": "d"}},
        sent=Sent(status=400, body="invalid routing key PD-ROUTING-KEY-1"))
    assert run.status == "failed" and "HTTP 400" in run.error and "PD-ROUTING-KEY-1" not in run.error


# ── Slack / ITSM through connections ───────────────────────────────────────

class FakeAdapter:
    def __init__(self):
        self.calls = []

    def send_message(self, channel, msg):
        self.calls.append(("send", channel, msg.title))
        return "m1"

    def create_ticket(self, req):
        self.calls.append(("create", req.summary, req.severity, req.external_id))
        return "INC001"

    def record_url(self, tid):
        return f"https://sn.example.com/{tid}"

    def add_comment(self, tid, text, public):
        self.calls.append(("comment", tid, text, public))

    def close_ticket(self, tid, note):
        self.calls.append(("close", tid, note))
        return True


def _conn(monkeypatch, adapter, ok=True):
    seen = {}

    def fake(ctx, cid, providers=None, category=None):
        seen.update(cid=cid, providers=providers, category=category)
        return (SimpleNamespace(connection_name="ServiceNow prod"), adapter) if ok else (None, None)
    monkeypatch.setattr(I, "connection", fake)
    monkeypatch.setattr(A, "connection", fake)
    return seen


def _ctx(db):
    return A.ActionContext(db, 1, 99, "wf")


def test_itsm_steps_use_a_ticketing_connection(db, monkeypatch):
    ad = FakeAdapter()
    seen = _conn(monkeypatch, ad)
    out = I.itsm_create(_ctx(db), {"connection_id": 3, "summary": "Patch web01", "severity": "weird"})
    assert out == {"ticket_id": "INC001", "url": "https://sn.example.com/INC001"} and seen["category"] == "ticketing"
    assert ad.calls[0] == ("create", "Patch web01", "medium", "workflow-run-99")
    assert I.itsm_comment(_ctx(db), {"connection_id": 3, "ticket_id": "INC001", "text": "hi", "public": "true"}) == {"ok": True}
    assert I.itsm_close(_ctx(db), {"connection_id": 3, "ticket_id": "INC001", "resolution_note": "done"}) == {"closed": True}
    assert ad.calls[1:] == [("comment", "INC001", "hi", True), ("close", "INC001", "done")]


def test_itsm_refuses_a_missing_or_wrong_connection(db, monkeypatch):
    _conn(monkeypatch, None, ok=False)
    with pytest.raises(A.ActionError, match="ticketing integration"):
        I.itsm_create(_ctx(db), {"connection_id": 3, "summary": "x"})


def test_itsm_comment_unsupported_is_a_clean_error(db, monkeypatch):
    class NoComments(FakeAdapter):
        def add_comment(self, *a):
            raise NotImplementedError
    _conn(monkeypatch, NoComments())
    with pytest.raises(A.ActionError, match="does not support comments"):
        I.itsm_comment(_ctx(db), {"connection_id": 3, "ticket_id": "1", "text": "x"})


def test_slack_step_only_uses_a_slack_connection(db, monkeypatch):
    ad = FakeAdapter()
    seen = _conn(monkeypatch, ad)
    assert I.notify_slack(_ctx(db), {"connection_id": 1, "channel_id": "#sec", "title": "T", "message": "m"}) == {"message_id": "m1"}
    assert seen["providers"] == {"slack"} and ad.calls == [("send", "#sec", "T")]


def test_connection_lookup_is_tenant_scoped(db):
    """A connection id from another workspace is never found."""
    from grc.models import IntegrationConnection
    IntegrationConnection.__table__.create(db.get_bind())
    db.add(IntegrationConnection(id=5, tenant_id=2, integration_type="slack", category="collab",
                                 connection_name="other", console_url="https://slack.com"))
    db.commit()
    assert A.connection(_ctx(db), 5, providers={"slack"}) == (None, None)


# ── email received trigger ─────────────────────────────────────────────────

def test_email_received_trigger_payload():
    assert "email.received" in EVENT_NAMES
    log = SimpleNamespace(mailbox="soc@acme.test", from_addr="a@b.test", subject="Phish?", outcome="created",
                          detail=None, ticket_id=12, rule_id=None)
    [(name, p)] = helpdesk.mail_events(None, log)
    assert name == "email.received" and p["ticket_id"] == 12 and p["subject"] == "Phish?"


# ── settings API ───────────────────────────────────────────────────────────

@pytest.fixture
def api(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    from grc.models import IntegrationConnection
    for m in TABLES + (IntegrationConnection,):
        m.__table__.create(eng)
    Session = sessionmaker(bind=eng)
    s = Session()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    for uid in (ADMIN, MEMBER):
        s.add(GRCUser(id=uid, username=f"u{uid}", email=f"u{uid}@acme.test"))
    s.add(Role(id=1, name="Administrator"))
    s.add(UserRole(user_id=ADMIN, role_id=1, tenant_id=1))
    s.commit()
    s.close()
    state = {"tenant": 1, "user": ADMIN}
    monkeypatch.setattr(R, "_tenant", lambda user, db: state["tenant"])
    app = FastAPI()
    app.include_router(R.router)

    def _db():
        sess = Session()
        try:
            yield sess
        finally:
            sess.close()

    def _user():
        sess = Session()
        u = sess.get(GRCUser, state["user"])
        sess.expunge(u)
        sess.close()
        return u
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_auth] = _user
    for dep in (R.can_view, R.can_edit, R.can_run):
        app.dependency_overrides[dep] = lambda: True
    return TestClient(app), Session, state


def test_settings_api_never_returns_secret_values(api):
    c, Session, _ = api
    r = c.put("/workflows/settings/secrets/api_token", json={"value": TOKEN})
    assert r.status_code == 200 and r.json()["secrets"] == ["api_token"] and TOKEN not in r.text
    assert TOKEN not in c.get("/workflows/settings").text
    assert TOKEN not in c.get("/workflows/audit").text
    s = Session()
    assert all(TOKEN not in json.dumps(a.detail) for a in s.query(WfAudit).all())
    assert TOKEN not in (s.query(WfSettings).first().secrets or "")
    s.close()
    assert c.delete("/workflows/settings/secrets/api_token").json()["secrets"] == []
    assert c.delete("/workflows/settings/secrets/api_token").status_code == 404


def test_only_admins_change_settings(api):
    c, _, state = api
    state["user"] = MEMBER
    assert c.get("/workflows/settings").json()["can_manage"] is False
    assert c.put("/workflows/settings/allowed-hosts", json={"hosts": ["evil.net"]}).status_code == 403
    assert c.put("/workflows/settings/secrets/x", json={"value": "v"}).status_code == 403
    assert c.delete("/workflows/settings/secrets/x").status_code == 403


@pytest.mark.parametrize("name,value", [("Bad-Name", "v"), ("1abc", "v"), ("a" * 65, "v"), ("ok", ""),
                                        ("ok", "a\nb"), ("ok", "x" * (I.MAX_SECRET_LEN + 1))])
def test_bad_secrets_are_refused(api, name, value):
    c, _, _ = api
    assert c.put(f"/workflows/settings/secrets/{name}", json={"value": value}).status_code in (400, 404, 422)


def test_allowed_hosts_api_validates_and_is_per_tenant(api):
    c, _, state = api
    assert c.put("/workflows/settings/allowed-hosts", json={"hosts": ["https://x.com"]}).status_code == 400
    r = c.put("/workflows/settings/allowed-hosts", json={"hosts": ["API.example.com", "*.example.org"]})
    assert r.status_code == 200 and r.json()["http_allowed_hosts"] == ["api.example.com", "*.example.org"]
    state["tenant"] = 2
    assert c.get("/workflows/settings").json()["http_allowed_hosts"] == []


def test_settings_lists_only_chat_and_ticketing_connections(api):
    c, Session, _ = api
    from grc.models import IntegrationConnection
    s = Session()
    for i, (prov, tid) in enumerate([("slack", 1), ("servicenow", 1), ("nessus", 1), ("slack", 2)], start=1):
        s.add(IntegrationConnection(id=i, tenant_id=tid, integration_type=prov, connection_name=f"c{i}",
                                    console_url="https://x.example.com"))
    s.commit()
    s.close()
    conns = c.get("/workflows/settings").json()["connections"]
    assert sorted((x["provider"], x["category"]) for x in conns) == [("servicenow", "ticketing"), ("slack", "collab")]


# ── Phase 7 security review regressions ────────────────────────────────────

def test_secret_in_a_crashing_url_is_masked(db, monkeypatch):
    """A URL parser error quotes the URL; with a secret in it, the error must still be masked."""
    _setup(db)
    run, step, sent = _run_step(db, monkeypatch, _http(url="https://{{secret.api_token}}？.api.example.com/"))
    assert run.status == "failed" and not sent.calls
    assert TOKEN not in (run.error or "") + str(step.error) + json.dumps(step.output or {})
    ev = db.query(WfEvent).filter(WfEvent.name == "workflow.run_failed").all()
    assert all(TOKEN not in json.dumps(e.payload) for e in ev)


def test_bare_secret_reference_never_sends_all_secrets(db, monkeypatch):
    _setup(db)
    run, _, sent = _run_step(db, monkeypatch, _http(body="{{secret}}"))
    assert run.status == "failed" and "one secret at a time" in run.error and not sent.calls


def test_no_secret_prefix_survives_truncation(db, monkeypatch):
    _setup(db)
    body = "x" * (65536 - 6) + "ECHO"
    run, step, _ = _run_step(db, monkeypatch, _http(headers='{"A": "{{secret.api_token}}"}'), sent=Sent(body=body, ctype="text/plain"))
    assert run.status == "completed" and "tok-SU" not in json.dumps(step.output, ensure_ascii=False)


def test_trickling_server_hits_the_total_deadline(monkeypatch):
    from grc.modules.connectors import guarded_http
    clock = iter(range(0, 10_000, 10))
    monkeypatch.setattr(I.time, "monotonic", lambda: next(clock))

    class Resp:
        status_code, encoding, headers = 200, "utf-8", {}

        def iter_content(self, n):
            while True:
                yield b"x"

        def close(self):
            pass
    monkeypatch.setattr(guarded_http.Session, "request", lambda self, *a, **k: Resp())
    with pytest.raises(A.ActionError, match="longer than"):
        I._send("GET", "https://api.example.com/", {}, None)


@pytest.mark.parametrize("url", ["https://api.example.com:6379/", "https://api.example.com:80/", "https://api.example.com:99999/"])
def test_only_the_https_port(url):
    with pytest.raises(A.ActionError, match="port"):
        I.check_target(url, ["api.example.com"])


@pytest.mark.parametrize("hosts", [["1.2.3.4"], ["*.10.0.0.1"]])
def test_ip_addresses_are_not_allowlist_entries(hosts):
    with pytest.raises(ValueError):
        I.clean_hosts(hosts)


def test_ipv4_compatible_ipv6_is_refused():
    assert url_guard.refusal("::7f00:1") and url_guard.refusal("::a00:5") and url_guard.refusal("::1")
    assert url_guard.refusal("8.8.8.8") is None


def test_short_secrets_are_refused(api):
    c, _, _ = api
    assert c.put("/workflows/settings/secrets/k", json={"value": "abc"}).status_code == 400
    assert c.put("/workflows/settings/secrets/k", json={"value": "abcdefgh"}).status_code == 200
