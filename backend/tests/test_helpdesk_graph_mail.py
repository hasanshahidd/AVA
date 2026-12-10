"""Help Desk Microsoft 365 (Graph) mailbox: token cache, send payload, poll via the shared
ingest path with mark-read-after-success, secret never returned, smtp_imap unaffected.
The HTTP layer (httpx.request) is monkeypatched; no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-graph")

import base64
import json

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDEmailAccount, HDMailBlockedSender, HDMailIntakeLog, HDMailMessage, HDMailRule, HDTicket
from grc.modules.helpdesk_native import graph_mail, mail


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDEmailAccount, HDTicket, HDMailRule, HDMailBlockedSender, HDMailIntakeLog, HDMailMessage):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _fresh_tokens():
    graph_mail._tokens.clear()
    yield
    graph_mail._tokens.clear()


def _jwt(roles):
    part = base64.urlsafe_b64encode(json.dumps({"roles": roles}).encode()).decode().rstrip("=")
    return f"h.{part}.s"


class FakeHttp:
    """Records every call; `routes` maps (METHOD, url-substring) -> response(s)."""

    def __init__(self, token="tok-1", inbox=None, fail_patch=False, expires_in=3600):
        self.calls = []
        self.token, self.inbox, self.fail_patch, self.expires_in = token, inbox or [], fail_patch, expires_in

    def __call__(self, method, url, **kw):
        self.calls.append((method, url, kw))
        req = httpx.Request(method, url)
        if "oauth2/v2.0/token" in url:
            return httpx.Response(200, json={"access_token": self.token, "expires_in": self.expires_in}, request=req)
        if method == "GET" and url.endswith("/messages"):
            return httpx.Response(200, json={"value": self.inbox}, request=req)
        if method == "POST" and url.endswith("/messages"):  # draft: Exchange assigns the Message-ID
            return httpx.Response(201, json={"id": "D/1", "internetMessageId": "<AM0PR@eurprd.outlook.com>"}, request=req)
        if method == "PATCH" and self.fail_patch:
            return httpx.Response(500, json={"error": {"code": "x"}}, request=req)
        return httpx.Response(202 if method == "POST" else 200, json={}, request=req)

    def of(self, method, needle):
        return [c for c in self.calls if c[0] == method and needle in c[1]]


def _graph_acc(db, **kw):
    acc = HDEmailAccount(tenant_id=1, name="M365")
    db.add(acc); db.flush()
    mail._apply(db, 1, acc, {"account_type": "graph", "email_id": "helpdesk@bank.com",
                             "graph_tenant_id": "contoso.onmicrosoft.com", "graph_client_id": "abc-123",
                             "graph_client_secret": "s3cr3t-value", "enable_incoming": True,
                             "enable_outgoing": True, "default_outgoing": True, **kw})
    db.commit()
    return acc


def test_token_is_cached_and_refreshed_after_expiry(db, monkeypatch):
    acc = _graph_acc(db)
    http = FakeHttp()
    monkeypatch.setattr(graph_mail.httpx, "request", http)
    assert graph_mail._token(acc) == "tok-1" and graph_mail._token(acc) == "tok-1"
    assert len(http.of("POST", "oauth2")) == 1  # second call served from cache
    form = http.calls[0][2]["data"]
    assert form["client_secret"] == "s3cr3t-value" and form["scope"] == "https://graph.microsoft.com/.default"
    assert http.calls[0][2]["timeout"]

    # expiring within the 60 s margin -> a fresh token is fetched
    key = next(iter(graph_mail._tokens))
    graph_mail._tokens[key] = ("tok-1", 0)
    http.token = "tok-2"
    assert graph_mail._token(acc) == "tok-2"
    assert len(http.of("POST", "oauth2")) == 2


def test_send_builds_graph_payload_with_tag_and_headers(db, monkeypatch):
    _graph_acc(db)
    http = FakeHttp()
    monkeypatch.setattr(graph_mail.httpx, "request", http)
    res = mail.send(db, 1, ["req@corp.com"], "Ticket #7: received", "<p>hi</p>", ticket_id=7,
                    headers={"X-Auto-Generated": "hd-acknowledgement", "Reply-To": "dropped@x"})
    assert res == {"sent": True, "recipients": ["req@corp.com"], "message_id": "<AM0PR@eurprd.outlook.com>"}
    (method, url, kw), sent = http.of("POST", "/messages")
    assert url == "https://graph.microsoft.com/v1.0/users/helpdesk@bank.com/messages"
    assert sent[1] == "https://graph.microsoft.com/v1.0/users/helpdesk@bank.com/messages/D%2F1/send"
    assert kw["headers"]["Authorization"] == "Bearer tok-1"
    m = kw["json"]
    assert m["subject"] == "Ticket #7: received [#7]"
    assert m["toRecipients"] == [{"emailAddress": {"address": "req@corp.com"}}]
    assert m["body"] == {"contentType": "HTML", "content": "<p>hi</p>"}
    # Graph only allows X- custom headers
    assert m["internetMessageHeaders"] == [{"name": "X-Auto-Generated", "value": "hd-acknowledgement"}]
    # the id Exchange will send with is recorded against the ticket (reply threading)
    (row,) = db.query(HDMailMessage).all()
    assert (row.ticket_id, row.message_id, row.direction) == (7, "am0pr@eurprd.outlook.com", "out")


def test_send_failure_is_a_guarded_no_op(db, monkeypatch):
    _graph_acc(db)

    def down(*a, **k):
        raise httpx.ConnectError("blocked")
    monkeypatch.setattr(graph_mail.httpx, "request", down)
    res = mail.send(db, 1, ["req@corp.com"], "s", "b", ticket_id=1)
    assert res["sent"] is False and "blocked" in res["error"]


def _msg(mid, subject="Printer jammed", sender="req@corp.com", headers=()):
    return {"id": mid, "subject": subject, "from": {"emailAddress": {"address": sender}},
            "body": {"contentType": "text", "content": "it jams"},
            "internetMessageHeaders": [{"name": k, "value": v} for k, v in headers]}


def test_poll_ingests_via_shared_path_and_marks_read_after_success(db, monkeypatch):
    _graph_acc(db)
    http = FakeHttp(inbox=[_msg("A1"), _msg("B/2=", headers=[("X-Auto-Generated", "hd-ack")])])
    monkeypatch.setattr(graph_mail.httpx, "request", http)
    seen = []

    def fake_create(db_, tid, data, raised_by=None):
        seen.append((tid, data, raised_by))
        return {"name": None}
    monkeypatch.setattr(mail.tickets, "create_ticket", fake_create)

    res = mail.poll(db, 1)
    assert res == {"polled": 1, "created": 0}  # fake create returns no name
    # message 1 went through mail.ingest -> create_ticket; message 2 hit the loop guard
    assert seen == [(1, {"subject": "Printer jammed", "description": "it jams"}, "req@corp.com")]
    (_, list_url, list_kw), = http.of("GET", "/messages")
    assert list_url.endswith("/users/helpdesk@bank.com/mailFolders/inbox/messages")
    assert list_kw["params"]["$filter"] == "isRead eq false" and list_kw["params"]["$top"] == "25"
    patched = [(u.rsplit("/", 1)[1], kw["json"]) for _, u, kw in http.of("PATCH", "/messages/")]
    assert patched == [("A1", {"isRead": True}), ("B%2F2%3D", {"isRead": True})]
    assert db.query(HDEmailAccount).first().last_polled_at is not None


def test_failed_ingest_is_not_marked_read(db, monkeypatch):
    _graph_acc(db)
    http = FakeHttp(inbox=[_msg("BAD"), _msg("OK")])
    monkeypatch.setattr(graph_mail.httpx, "request", http)

    def flaky_ingest(db_, tid, headers, subject, sender, body, account=None):
        if not flaky_ingest.done:
            flaky_ingest.done = True
            raise RuntimeError("db hiccup")
        return "42"
    flaky_ingest.done = False
    monkeypatch.setattr(mail, "ingest", flaky_ingest)

    assert mail.poll(db, 1)["created"] == 1
    assert [u.rsplit("/", 1)[1] for _, u, _ in http.of("PATCH", "/messages/")] == ["OK"]


def test_secret_never_returned_and_encrypted_at_rest(db, monkeypatch):
    monkeypatch.setattr(mail, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(mail, "hd_audit", lambda *a, **k: None)
    body = mail.EmailAccountBody(name="M365", account_type="graph", email_id="hd@bank.com",
                                 graph_tenant_id="t-1", graph_client_id="c-1",
                                 graph_client_secret="very-secret")
    out = mail.create_account(body, request=None, db=db, actor="admin@x", _=True)
    assert "very-secret" not in json.dumps(out) and "graph_client_secret" not in out
    assert out["has_graph_client_secret"] is True and out["account_type"] == "graph"
    stored = db.query(HDEmailAccount).first().graph_client_secret
    assert stored != "very-secret" and stored.startswith("enc:")
    listed = mail.list_accounts(db=db, _=True)
    assert "very-secret" not in json.dumps(listed)
    # blank secret on update keeps the stored one
    mail.update_account(out["id"], body.model_copy(update={"graph_client_secret": None}),
                        request=None, db=db, actor="admin@x", _=True)
    assert db.query(HDEmailAccount).first().graph_client_secret == stored


def test_body_rejects_bad_account_type_and_tenant():
    with pytest.raises(Exception):
        mail.EmailAccountBody(name="x", account_type="pop3")
    with pytest.raises(Exception):
        mail.EmailAccountBody(name="x", graph_tenant_id="evil/../path")


def test_graph_test_reports_bad_secret_and_missing_permission(db, monkeypatch):
    acc = _graph_acc(db)

    def bad_secret(method, url, **kw):
        return httpx.Response(401, json={"error": "invalid_client",
                                         "error_description": "AADSTS7000215: Invalid client secret provided."},
                              request=httpx.Request(method, url))
    monkeypatch.setattr(graph_mail.httpx, "request", bad_secret)
    assert "secret VALUE" in graph_mail.test(acc)["error"]

    monkeypatch.setattr(graph_mail.httpx, "request", FakeHttp(token=_jwt(["Mail.ReadWrite"])))
    res = graph_mail.test(acc)
    assert res["ok"] is False and "Mail.Send" in res["error"]

    graph_mail._tokens.clear()
    monkeypatch.setattr(graph_mail.httpx, "request", FakeHttp(token=_jwt(["Mail.Send", "Mail.ReadWrite"])))
    assert graph_mail.test(acc) == {"ok": True}


def test_smtp_imap_accounts_unaffected(db, monkeypatch):
    acc = HDEmailAccount(tenant_id=1, name="Gmail", email_id="hd@x.com", smtp_host="smtp.x.com",
                         imap_host="imap.x.com", enable_outgoing=True, enable_incoming=True)
    db.add(acc); db.commit()
    assert mail.account_dict(acc)["account_type"] == "smtp_imap"

    def no_graph(*a, **k):
        raise AssertionError("Graph must not be called for an smtp_imap account")
    monkeypatch.setattr(graph_mail.httpx, "request", no_graph)

    sent = []

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): pass
        def has_extn(self, name): return name == "starttls"
        def starttls(self, **k): pass
        def login(self, *a): pass
        def sendmail(self, frm, to, raw): sent.append((frm, to, raw))
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    assert mail.send(db, 1, ["a@b.com"], "Hi", "<p>x</p>", ticket_id=3)["sent"] is True
    assert sent and "[#3]" in sent[0][2]

    polled = []
    monkeypatch.setattr(mail, "_poll_imap", lambda db_, tid, a: polled.append(a.id) or 2)
    assert mail.poll(db, 1) == {"polled": 1, "created": 2} and polled == [acc.id]
