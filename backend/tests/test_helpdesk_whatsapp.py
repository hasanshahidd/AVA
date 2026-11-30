"""Help Desk WhatsApp channel: Meta + Twilio signatures, verify handshake, threading,
dedupe, no writes on a bad signature, outbound only for WhatsApp tickets (failures
become a note, never break the reply), secrets never returned, tenant isolation.
HTTP to the providers is monkeypatched (httpx.request); no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-whatsapp")

import hashlib
import hmac
import json
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.crypto import encrypt_secret
from grc.models import (
    AuditLog, HDChannelMessage, HDCommunication, HDContact, HDTicket, HDTicketActivity, HDTicketComment,
    HDSettings, HDTicketStatus, HDWhatsAppChannel, Tenant, get_db,
)
from grc.modules.helpdesk_native import channels, common, tickets, whatsapp

APP_SECRET, VERIFY, TW_TOKEN, SID = "meta-app-secret", "verify-me", "tw-auth-token", "AC" + "a" * 32


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDTicketStatus, HDTicket, HDTicketActivity, HDCommunication, HDTicketComment, HDContact,
              AuditLog, HDSettings, HDWhatsAppChannel, HDChannelMessage):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b"),
               HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", process="shared", enabled=True, order=1)])
    s.add(HDWhatsAppChannel(tenant_id=1, provider="meta", enabled=True, channel_key="KEY-A", phone_number_id="111",
                            app_secret=encrypt_secret(APP_SECRET), access_token=encrypt_secret("meta-access-token"),
                            verify_token=encrypt_secret(VERIFY)))
    s.add(HDWhatsAppChannel(tenant_id=2, provider="twilio", enabled=True, channel_key="KEY-B", twilio_account_sid=SID,
                            sender_number="+14155238886", twilio_auth_token=encrypt_secret(TW_TOKEN)))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def tenant(monkeypatch):
    """Which tenant the request's DB belongs to (prod: one tenant per DB)."""
    cur = {"tid": 1}
    monkeypatch.setattr(channels, "tenant_id", lambda db: cur["tid"])
    return cur


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    for name in ("_notify", "_event", "_emit"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    monkeypatch.setattr(tickets.assignment, "auto_assign", lambda *a, **k: None)
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)


@pytest.fixture
def client(db, tenant):
    app = FastAPI()
    app.include_router(channels.router)
    app.dependency_overrides[get_db] = lambda: db
    for gate in (common.require_settings_view, common.require_settings_manage):
        app.dependency_overrides[gate] = lambda: True
    app.dependency_overrides[common.current_user_email] = lambda: "admin@bank.local"
    return TestClient(app)


def _meta_body(msg_id="wamid.1", number="923001234567", text="VPN is down", pnid="111"):
    return json.dumps({"entry": [{"changes": [{"value": {
        "metadata": {"phone_number_id": pnid},
        "contacts": [{"wa_id": number, "profile": {"name": "Ali"}}],
        "messages": [{"id": msg_id, "from": number, "type": "text", "text": {"body": text}}],
    }}]}]}).encode()


def _meta_post(client, raw, secret=APP_SECRET, key="KEY-A"):
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(f"/helpdesk/channels/whatsapp/meta/{key}", content=raw,
                       headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})


def _counts(db):
    db.expire_all()
    return tuple(db.query(m).count() for m in (HDTicket, HDCommunication, HDChannelMessage))


# ─── signatures + handshake ──────────────────────────────────────────────────
def test_meta_signature_good_and_bad():
    raw = b'{"x":1}'
    good = "sha256=" + hmac.new(b"s3", raw, hashlib.sha256).hexdigest()
    assert whatsapp.meta_signature_ok("s3", raw, good)
    assert not whatsapp.meta_signature_ok("s3", raw + b" ", good)
    assert not whatsapp.meta_signature_ok("other", raw, good)
    assert not whatsapp.meta_signature_ok("s3", raw, None)


def test_twilio_signature_good_and_bad():
    # Twilio's documented example: URL + params sorted, key+value concatenated, HMAC-SHA1, base64
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    params = [("CallSid", "CA1234567890ABCDE"), ("Caller", "+12349013030"), ("Digits", "1234"),
              ("From", "+12349013030"), ("To", "+18005551212")]
    sig = "0/KCTR6DLpKmkAf8muzZqo1nDgQ="
    assert whatsapp.twilio_signature("12345", url, params) == sig
    assert whatsapp.twilio_signature_ok("12345", ["http://wrong/", url], params, sig)
    assert not whatsapp.twilio_signature_ok("wrong", [url], params, sig)
    assert not whatsapp.twilio_signature_ok("12345", [url], params + [("Body", "x")], sig)


def test_meta_verify_handshake(client):
    q = {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "12345"}
    r = client.get("/helpdesk/channels/whatsapp/meta/KEY-A", params=q)
    assert r.status_code == 200 and r.text == "12345"
    assert client.get("/helpdesk/channels/whatsapp/meta/KEY-A",
                      params={**q, "hub.verify_token": "nope"}).status_code == 403
    assert client.get("/helpdesk/channels/whatsapp/meta/NO-SUCH", params=q).status_code == 404


# ─── threading + dedupe ──────────────────────────────────────────────────────
def test_new_number_creates_ticket_then_open_ticket_gets_reply(client, db):
    db.add(HDContact(tenant_id=1, first_name="Ali", email_id="ali@bank.local", mobile_no="0300-1234567"))
    db.commit()
    assert _meta_post(client, _meta_body()).status_code == 200
    t = db.query(HDTicket).one()
    assert t.raised_by == "whatsapp:+923001234567" and t.contact == "ali@bank.local"
    assert t.subject == "WhatsApp: VPN is down" and "Ali (+923001234567)" in t.description
    assert tickets.ticket_channel(t, False, set()) == "WhatsApp"

    assert _meta_post(client, _meta_body(msg_id="wamid.2", text="still <b>down</b>")).status_code == 200
    db.expire_all()
    assert db.query(HDTicket).count() == 1
    comm = db.query(HDCommunication).one()
    assert comm.sent_or_received == "Received" and comm.content == "still &lt;b&gt;down&lt;/b&gt;"

    # once resolved, the same number opens a fresh ticket
    t.status_category = tickets.RESOLVED
    db.commit()
    _meta_post(client, _meta_body(msg_id="wamid.3", text="new issue"))
    assert db.query(HDTicket).count() == 2


def test_duplicate_message_id_is_ignored(client, db):
    _meta_post(client, _meta_body())
    before = _counts(db)
    assert _meta_post(client, _meta_body()).status_code == 200
    assert _counts(db) == before == (1, 0, 1)


def test_other_phone_number_id_is_ignored(client, db):
    assert _meta_post(client, _meta_body(pnid="999")).status_code == 200
    assert _counts(db) == (0, 0, 0)


def test_media_becomes_attachment_note():
    body = {"entry": [{"changes": [{"value": {"messages": [
        {"id": "m", "from": "92300", "type": "image", "image": {"id": "x", "caption": "screen"}}]}}]}]}
    assert whatsapp.parse_meta(body, None)[0][0]["text"] == "screen\n[attachment received: image]"
    assert whatsapp.parse_twilio({"From": "whatsapp:+1", "NumMedia": "1", "MediaContentType0": "image/jpeg"})["text"] \
        == "[attachment received: image/jpeg]"


# ─── bad signature: no writes ────────────────────────────────────────────────
def test_bad_meta_signature_writes_nothing(client, db):
    assert _meta_post(client, _meta_body(), secret="forged").status_code == 403
    r = client.post("/helpdesk/channels/whatsapp/meta/KEY-A", content=_meta_body())  # no header
    assert r.status_code == 403
    assert _counts(db) == (0, 0, 0)


def _twilio_post(client, params, token=TW_TOKEN, key="KEY-B"):
    path = f"/helpdesk/channels/whatsapp/twilio/{key}?tenant_slug=bank-b"
    public = f"https://bank-b.caiva.io/api{path}"  # what the admin pasted into Twilio
    sig = whatsapp.twilio_signature(token, public, list(params.items()))
    return client.post(path, content=urlencode(params),
                       headers={"X-Twilio-Signature": sig, "Content-Type": "application/x-www-form-urlencoded",
                                "X-Forwarded-Host": "bank-b.caiva.io", "X-Forwarded-Proto": "https"})


def test_twilio_inbound_good_and_bad(client, db, tenant):
    tenant["tid"] = 2
    p = {"MessageSid": "SM1", "AccountSid": SID, "From": "whatsapp:+447700900123", "Body": "Printer jam"}
    assert _twilio_post(client, p, token="forged").status_code == 403
    assert _counts(db) == (0, 0, 0)
    r = _twilio_post(client, p)
    assert r.status_code == 200 and "<Response>" in r.text
    t = db.query(HDTicket).one()
    assert (t.tenant_id, t.raised_by, t.contact) == (2, "whatsapp:+447700900123", "+447700900123")
    assert _twilio_post(client, {**p, "AccountSid": "AC" + "b" * 32}).status_code == 403  # signed, wrong account


# ─── tenant isolation ────────────────────────────────────────────────────────
def test_one_tenants_key_cannot_write_into_another(client, db, tenant):
    tenant["tid"] = 2  # tenant B's DB, tenant A's (validly signed) key
    assert _meta_post(client, _meta_body()).status_code == 404
    tenant["tid"] = 1  # and tenant A's DB with tenant B's Twilio key
    assert _twilio_post(client, {"MessageSid": "SM1", "AccountSid": SID, "From": "whatsapp:+1555", "Body": "x"}
                        ).status_code == 404
    assert _counts(db) == (0, 0, 0)


# ─── outbound ────────────────────────────────────────────────────────────────
class FakeHttp:
    def __init__(self, status=200, body=None):
        self.calls, self.status, self.body = [], status, body or {"messages": [{"id": "wamid.out1"}]}

    def __call__(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return httpx.Response(self.status, json=self.body, request=httpx.Request(method, url))


def _ticket(db, raised_by):
    t = HDTicket(tenant_id=1, subject="s", raised_by=raised_by, process="incident")
    db.add(t); db.commit()
    return t


def test_reply_goes_only_to_whatsapp_tickets(db, monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr(httpx, "request", fake)
    wa, mail_t = _ticket(db, "whatsapp:+923001234567"), _ticket(db, "req@bank.local")
    assert tickets.reply(db, 1, str(mail_t.id), {"content": "hi"}, sender="agent@x") == {"ok": True}
    assert tickets.reply(db, 1, str(wa.id), {"content": "note", "internal": True}, sender="agent@x") == {"ok": True}
    assert fake.calls == []
    assert tickets.reply(db, 1, str(wa.id), {"content": "<p>Reset done &amp; tested</p>"}, sender="agent@x") == {"ok": True}
    (method, url, kw), = fake.calls
    assert url.endswith("/111/messages") and kw["headers"]["Authorization"] == "Bearer meta-access-token"
    assert kw["json"]["to"] == "923001234567" and kw["json"]["text"]["body"] == "Reset done & tested"
    out = db.query(HDChannelMessage).filter_by(direction="out").one()
    assert (out.message_id, out.ticket_id) == ("wamid.out1", wa.id)


def test_provider_failure_never_breaks_the_reply(db, monkeypatch):
    monkeypatch.setattr(httpx, "request", FakeHttp(400, {"error": {"code": 131047, "message": "Re-engagement"}}))
    wa = _ticket(db, "whatsapp:+923001234567")
    assert tickets.reply(db, 1, str(wa.id), {"content": "hello"}, sender="agent@x") == {"ok": True}
    db.expire_all()
    assert db.query(HDCommunication).filter_by(sent_or_received="Sent").count() == 1
    note = db.query(HDTicketComment).one().content
    assert "not delivered" in note and "24 hours" in note


def test_async_failed_status_notes_the_ticket(client, db):
    wa = _ticket(db, "whatsapp:+923001234567")
    db.add(HDChannelMessage(tenant_id=1, provider="meta", direction="out", message_id="wamid.out1", ticket_id=wa.id))
    db.commit()
    raw = json.dumps({"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "111"}, "statuses": [
        {"id": "wamid.out1", "status": "failed", "errors": [{"code": 131047, "title": "Re-engagement message"}]}]}}]}]}
    ).encode()
    assert _meta_post(client, raw).status_code == 200
    assert _meta_post(client, raw).status_code == 200  # retried status: one note only
    assert "24 hours" in db.query(HDTicketComment).one().content


# ─── admin config ────────────────────────────────────────────────────────────
def test_secrets_are_never_returned(client, db):
    r = client.get("/helpdesk/channels/whatsapp").json()
    assert r["has_app_secret"] and r["has_access_token"] and r["has_verify_token"]
    assert r["webhook_path"] == "/api/helpdesk/channels/whatsapp/meta/KEY-A?tenant_slug=bank-a"
    r = client.put("/helpdesk/channels/whatsapp", json={
        "provider": "meta", "enabled": True, "phone_number_id": "111", "access_token": "new-token"}).json()
    text = json.dumps(r)
    for secret in (APP_SECRET, VERIFY, "meta-access-token", "new-token"):
        assert secret not in text
    db.expire_all()
    ch = db.query(HDWhatsAppChannel).filter_by(tenant_id=1).one()
    assert ch.access_token != "new-token" and channels.decrypt_secret(ch.access_token) == "new-token"
    assert channels.decrypt_secret(ch.app_secret) == APP_SECRET  # blank keeps the stored secret
    assert "new-token" not in json.dumps([a.changes for a in db.query(AuditLog).all()], default=str)


def test_enable_requires_complete_config(client, tenant):
    tenant["tid"] = 2
    r = client.put("/helpdesk/channels/whatsapp", json={"provider": "meta", "enabled": True, "phone_number_id": "1"})
    assert r.status_code == 400 and "access_token" in r.json()["detail"]
    assert client.put("/helpdesk/channels/whatsapp", json={"twilio_account_sid": "AC../../x"}).status_code == 422
