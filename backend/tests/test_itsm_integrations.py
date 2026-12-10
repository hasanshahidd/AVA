"""Help Desk integrations (P5): API keys, intake payloads, alert normalisation and dedup,
webhook payloads and signing. The Help Desk create/reply functions are replaced by
recording fakes so these tests cover this module's logic only."""
import hashlib
import hmac
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, ITAsset
from grc.models._60_helpdesk_native_models import HDTicket
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.helpdesk_native import replies as R
from grc.modules.helpdesk_native import tickets as T
from grc.modules.itsm_integrations import dispatch as D
from grc.modules.itsm_integrations import service as S
from grc.modules.itsm_integrations.models import ItsmAlertLink, ItsmApiKey, ItsmWebhook

TID = 1


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[ITAsset.__table__, HDTicket.__table__, HDConfigurationItem.__table__,
                                             ItsmApiKey.__table__, ItsmAlertLink.__table__, ItsmWebhook.__table__])
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture()
def hd(db, monkeypatch):
    """Fake Help Desk: create_ticket inserts a bare HDTicket, reply records the note."""
    calls = {"created": [], "notes": []}

    def create_ticket(db_, tid, payload, raised_by=None):
        t = HDTicket(tenant_id=tid, subject=payload["subject"], ci_id=payload.get("ci_id"), status_category="Open")
        db_.add(t)
        db_.commit()
        calls["created"].append(payload)
        return {"ok": True, "name": str(t.id)}

    def add_comment(db_, tid, ticket, content, author):
        calls["notes"].append((ticket.id, content, True, author))

    monkeypatch.setattr(T, "create_ticket", create_ticket)
    monkeypatch.setattr(R, "_add_comment", add_comment)
    return calls


def key(db, scopes=("tickets:create", "alerts:ingest")):
    row, raw = S.create_key(db, TID, "SIEM", list(scopes), "admin@x")
    return row, raw


# ── API keys ────────────────────────────────────────────────────────────────

def test_key_is_hashed_shown_once_and_scoped(db):
    row, raw = key(db, ["alerts:ingest"])
    assert raw.startswith("itsm_") and row.key_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in json.dumps(S.list_keys(db, TID))
    assert S.authenticate(db, raw, "alerts:ingest").id == row.id
    assert S.authenticate(db, raw, "tickets:create") is None
    assert S.authenticate(db, raw + "x", "alerts:ingest") is None
    assert S.authenticate(db, None, "alerts:ingest") is None


def test_revoked_key_rejected_and_bad_scopes_refused(db):
    row, raw = key(db)
    S.revoke_key(db, TID, row.id)
    assert S.authenticate(db, raw, "tickets:create") is None
    with pytest.raises(ValueError):
        S.create_key(db, TID, "x", ["admin:all"], None)
    with pytest.raises(ValueError):
        S.create_key(db, TID, "", ["alerts:ingest"], None)


# ── ticket intake ───────────────────────────────────────────────────────────

def test_ticket_payload_whitelists_validates_and_links_ci(db):
    a = ITAsset(tenant_id=TID, name="core-fw01", asset_type="infrastructure", ip_address="10.0.0.1")
    db.add(a)
    db.commit()
    db.add(HDConfigurationItem(tenant_id=TID, code="CI-9", name="core-fw01", ava_asset_id=a.id))
    db.commit()
    row, _ = key(db)
    p = S.ticket_payload(db, TID, row, {"subject": "Link down", "impact": "HIGH", "urgency": "medium",
                                        "ip": "10.0.0.1", "assigned_agent": "boss@x", "status_id": 99})
    assert p["impact"] == "high" and p["ci_id"] and p["raised_by"] == "api:SIEM"
    assert "assigned_agent" not in p and "status_id" not in p
    with pytest.raises(ValueError, match="subject"):
        S.ticket_payload(db, TID, row, {"subject": "  "})
    with pytest.raises(ValueError, match="process"):
        S.ticket_payload(db, TID, row, {"subject": "x", "process": "hack"})
    with pytest.raises(ValueError, match="impact"):
        S.ticket_payload(db, TID, row, {"subject": "x", "impact": "extreme"})


# ── alerts ──────────────────────────────────────────────────────────────────

def test_normalize_wazuh_splunk_generic():
    w = S.normalize_alert({"rule": {"id": "5710", "level": 12, "description": "SSH brute force"},
                           "agent": {"id": "007", "name": "web01", "ip": "10.1.1.5"}, "full_log": "log"})
    assert (w["source"], w["fingerprint"], w["severity"], w["host"]) == ("wazuh", "5710:007", "high", "web01")
    s = S.normalize_alert({"search_name": "Malware found", "result": {"host": "pc12", "severity": "Critical"}})
    assert (s["source"], s["fingerprint"], s["severity"]) == ("splunk", "Malware found:pc12", "critical")
    g = S.normalize_alert({"source": "PRTG", "alert_id": "42", "title": "Disk full", "status": "RESOLVED"})
    assert (g["source"], g["fingerprint"], g["status"]) == ("prtg", "42", "resolved")


def test_alert_dedup_creates_once_then_notes(db, hd):
    row, _ = key(db)
    body = {"source": "prtg", "alert_id": "A1", "title": "Disk full", "severity": "critical"}
    r1 = S.ingest_alert(db, TID, row, body)
    r2 = S.ingest_alert(db, TID, row, body)
    assert r1["action"] == "created" and r2 == {"action": "updated", "ticket_id": r1["ticket_id"], "occurrences": 2}
    assert len(hd["created"]) == 1 and hd["created"][0]["impact"] == "high" and hd["created"][0]["urgency"] == "high"
    assert hd["notes"][0][2] is True and "2 times" in hd["notes"][0][1]
    r3 = S.ingest_alert(db, TID, row, {**body, "status": "resolved"})
    assert r3["action"] == "updated" and "cleared" in hd["notes"][-1][1]


def test_alert_reopens_new_ticket_after_resolution_and_ignores_stray_resolved(db, hd):
    row, _ = key(db)
    assert S.ingest_alert(db, TID, row, {"alert_id": "Z", "title": "x", "status": "resolved"})["action"] == "ignored"
    first = S.ingest_alert(db, TID, row, {"alert_id": "B", "title": "CPU high"})
    db.get(HDTicket, first["ticket_id"]).status_category = "Resolved"
    db.commit()
    second = S.ingest_alert(db, TID, row, {"alert_id": "B", "title": "CPU high"})
    assert second["action"] == "created" and second["ticket_id"] != first["ticket_id"]
    assert db.query(ItsmAlertLink).count() == 1


def test_alert_requires_fingerprint_and_title(db, hd):
    row, _ = key(db)
    with pytest.raises(ValueError):
        S.ingest_alert(db, TID, row, {"title": "no id"})


# ── webhooks ────────────────────────────────────────────────────────────────

def test_webhook_create_validates_and_hides_url(db):
    with pytest.raises(ValueError, match="url"):
        D.create_webhook(db, TID, {"name": "x", "url": "ftp://h/x", "events": ["ticket_created"]}, None)
    with pytest.raises(ValueError, match="events"):
        D.create_webhook(db, TID, {"name": "x", "url": "https://h/x", "events": ["nope"]}, None)
    view, secret = D.create_webhook(db, TID, {"name": "Ops", "url": "https://hooks.example.com/abc?sig=SECRET",
                                              "events": ["ticket_created"]}, None)
    assert secret and view["target"] == "https://hooks.example.com" and "SECRET" not in json.dumps(view)
    tview, tsecret = D.create_webhook(db, TID, {"name": "Teams", "kind": "teams", "url": "https://x.webhook.office.com/a",
                                                "events": ["sla_breached"]}, None)
    assert tsecret is None and tview["kind"] == "teams"


def test_generic_payload_is_signed_and_teams_card_shape(db):
    view, secret = D.create_webhook(db, TID, {"name": "Ops", "url": "https://h.example/x", "events": ["ticket_created"]}, None)
    w = db.get(ItsmWebhook, view["id"])
    t = {"id": 5, "subject": "S", "priority": "High", "status": "Open", "url": "https://caiva/helpdesk/tickets/5"}
    url, body, headers = D.build_request(w, "ticket_created", t)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert headers["X-CAIVA-Signature"] == expected and json.loads(body)["ticket"]["id"] == 5
    card = D.teams_card("sla_breached", t)
    content = card["attachments"][0]["content"]
    assert content["type"] == "AdaptiveCard" and content["actions"][0]["url"].endswith("/5")


def test_delivery_uses_the_connector_url_guard_and_hides_the_remote_body(db, monkeypatch):
    from grc.modules.connectors import guarded_http
    monkeypatch.delenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", raising=False)
    sent = []

    def fake(session, method, url, **kw):
        sent.append(url)
        r = guarded_http.Response()
        r.status_code, r.reason, r._content = 500, "Internal Server Error", b"stack trace with secrets " * 50
        return r
    monkeypatch.setattr(guarded_http, "_dispatch", fake)
    for target in ("http://127.0.0.1:8080/x", "http://169.254.169.254/latest", "https://10.0.0.5/itsm"):
        view, _ = D.create_webhook(db, TID, {"name": "x", "url": target, "events": ["ticket_created"]}, None)
        status, error = D.deliver(db.get(ItsmWebhook, view["id"]), "test", {"id": 0})
        assert status == "blocked" and "ALLOW_PRIVATE_CONNECTOR_HOSTS" in error
    assert sent == []
    # an on-prem ITSM named in the allow-list is reached, like a connector; the error is a short status line
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "10.0.0.5")
    status, error = D.deliver(db.get(ItsmWebhook, view["id"]), "test", {"id": 0})
    assert sent == ["https://10.0.0.5/itsm"] and status == "HTTP 500"
    assert error == "the endpoint answered HTTP 500 Internal Server Error"
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "169.254.169.254")
    v2, _ = D.create_webhook(db, TID, {"name": "m", "url": "http://169.254.169.254/x", "events": ["ticket_created"]}, None)
    assert D.deliver(db.get(ItsmWebhook, v2["id"]), "test", {"id": 0})[0] == "blocked"  # metadata: never


def test_emit_only_for_subscribed_enabled_hooks(db, monkeypatch):
    started = []
    monkeypatch.setattr(D.threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.append(args[1])})())
    a, _ = D.create_webhook(db, TID, {"name": "A", "url": "https://a.example", "events": ["ticket_created"]}, None)
    D.create_webhook(db, TID, {"name": "B", "url": "https://b.example", "events": ["sla_breached"]}, None)
    c, _ = D.create_webhook(db, TID, {"name": "C", "url": "https://c.example", "events": ["ticket_created"]}, None)
    D.update_webhook(db, TID, c["id"], {"enabled": False})
    t = HDTicket(tenant_id=TID, subject="s")
    db.add(t)
    db.commit()
    assert D.emit(db, TID, "ticket_created", t) == 1 and started == [a["id"]]
