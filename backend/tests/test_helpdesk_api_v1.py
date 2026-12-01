"""Help Desk REST API v1 (r18-api): REST keys (hashed, shown once, revocable, expiring, IP allow-list, acting
service user), scope + permission enforcement per object and method, tenant isolation, business gates still
enforced through the agent-console functions, Idempotency-Key replay, the per-key rate limit, cursor paging,
the JSON error shape, and the new signed webhook events. SQLite + StaticPool, no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-api-v1")

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, Base, GRCUser, HDAgent, HDArticle, HDArticleCategory, HDCommunication, HDSettings, HDStateTransition,
    HDTicketActivity, HDTicketComment, HDTicketPriority, HDTicketStatus, HDTicketType, Permission, Role,
    RolePermission, Team, TeamMember, Tenant, UserRole, get_db,
)
from grc.models._60_helpdesk_native_models import HDDepartment, HDTicket
from grc.models._62_helpdesk_itsm_models import HDBusinessService, HDCIType, HDConfigurationItem
from grc.models._79_helpdesk_ai_kb_models import HDKBCapture, HDKBCaptureSettings
from grc.modules.helpdesk_native import tickets
from grc.modules.itsm_integrations import dispatch as D
from grc.modules.itsm_integrations import public_api as P
from grc.modules.itsm_integrations import router as R
from grc.modules.itsm_integrations import service as S
from grc.modules.itsm_integrations.models import ItsmApiIdempotency, ItsmApiKey, ItsmWebhook

ADMIN, CLERK = "admin@bank.test", "clerk@bank.test"
TABLES = (Tenant, GRCUser, Role, Permission, RolePermission, UserRole, AuditLog, ItsmApiKey, ItsmApiIdempotency,
          ItsmWebhook, HDTicket, HDTicketStatus, HDTicketPriority, HDTicketType, HDDepartment, Team, TeamMember,
          HDTicketActivity, HDTicketComment, HDCommunication, HDStateTransition, HDSettings, HDAgent, HDArticle,
          HDArticleCategory, HDConfigurationItem, HDCIType, HDBusinessService, HDKBCapture, HDKBCaptureSettings)
STATUSES = [("New", "Open", 0), ("In Progress", "Open", 2), ("Resolved", "Resolved", 4), ("Closed", "Resolved", 5)]
MOVES = [("New", "In Progress"), ("In Progress", "Resolved"), ("Resolved", "Closed")]


def _tenant_db(tid: int, slug: str):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in TABLES:
        m.__table__.create(engine)
    for t in list(Base.metadata.tables.values()):  # every other Help Desk table the agent-console functions touch
        if t.name.startswith(("grc_hd_", "grc_itsm_")) and t.name not in {m.__table__.name for m in TABLES}:
            try:
                t.create(engine)
            except Exception:  # noqa: BLE001 — a Postgres-only table no test here reaches
                pass
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=tid, name=slug, slug=slug, primary_contact_email=ADMIN))  # the admin bypasses RBAC
    s.add_all([GRCUser(username="admin", email=ADMIN, is_active=True),
               GRCUser(username="clerk", email=CLERK, is_active=True)])  # clerk: no roles at all
    s.add_all([HDTicketStatus(tenant_id=tid, label_agent=l, category=c, process="shared", order=o, enabled=True)
               for l, c, o in STATUSES])
    s.flush()
    ids = {st.label_agent: st.id for st in s.query(HDTicketStatus)}
    s.add_all([HDStateTransition(tenant_id=tid, process="incident", from_status_id=ids[a], to_status_id=ids[b])
               for a, b in MOVES])
    for i in range(1, 6):
        s.add(HDTicket(tenant_id=tid, subject=f"VPN down {i}", process="incident", status_id=ids["In Progress"],
                       status_category="Open", raised_by="req@bank.test", created_at=datetime(2026, 11, i, 9),
                       updated_at=datetime(2026, 11, i, 9)))
    s.commit()
    return s


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)          # no SLA policy tables here
    monkeypatch.setattr(tickets.sla, "compute_sla_block", lambda *a, **k: {})
    for name in ("_notify", "_emit", "_event", "_emit_status", "_watchers"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    R._hits.clear()
    s = _tenant_db(1, "acme")
    yield s
    s.close()


def client_for(session):
    P.api.dependency_overrides[get_db] = lambda: session
    return TestClient(P.api, raise_server_exceptions=False)


@pytest.fixture
def client(db):
    yield client_for(db)
    P.api.dependency_overrides.clear()


def make_key(db, scopes, tid=1, **kw):
    kw.setdefault("acting_as", ADMIN)
    return S.create_key(db, tid, "Core banking", list(scopes), ADMIN, **kw)


def hdr(raw, **extra):
    return {"X-API-Key": raw, **extra}


# ── keys: create, hash, show once, revoke, expiry, IP allow-list ───────────

def test_key_is_hashed_listed_without_secret_and_revocable(db, client):
    row, raw = make_key(db, ["tickets:read"], ip_allow=["10.0.0.0/8"], expires_at=datetime.utcnow() + timedelta(days=30))
    assert row.key_hash == hashlib.sha256(raw.encode()).hexdigest() and raw not in json.dumps(S.list_keys(db, 1))
    view = S.list_keys(db, 1)[0]
    assert view["acting_as"] == ADMIN and view["ip_allow"] == ["10.0.0.0/8"] and not view["expired"]
    assert S.lookup(db, raw, "10.1.2.3")[0].id == row.id
    db.refresh(row)
    assert row.last_used_ip == "10.1.2.3" and row.last_used_at
    S.revoke_key(db, 1, row.id)
    assert S.lookup(db, raw, "10.1.2.3") == (None, "invalid_key")


def test_key_validation(db):
    with pytest.raises(ValueError, match="service user"):
        make_key(db, ["tickets:read"], acting_as=None)
    with pytest.raises(ValueError, match="can't"):                   # the service user lacks the permission
        make_key(db, ["tickets:write"], acting_as=CLERK)
    with pytest.raises(ValueError, match="IP address"):
        make_key(db, ["tickets:read"], ip_allow=["not-an-ip"])
    with pytest.raises(ValueError, match="future"):
        make_key(db, ["tickets:read"], expires_at=datetime.utcnow() - timedelta(minutes=1))
    with pytest.raises(ValueError, match="yourself"):                # no one hands out more than they have
        S.create_key(db, 1, "x", ["tickets:read"], CLERK, acting_as=ADMIN)
    with pytest.raises(ValueError, match="scopes"):
        make_key(db, ["kb:read"])                                     # KB reads need no scope; not a scope


def test_expired_key_and_ip_allow_list(db, client):
    row, raw = make_key(db, ["tickets:read"])
    row.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    r = client.get("/tickets", headers=hdr(raw))
    assert r.status_code == 401 and r.json()["error"]["code"] == "expired"
    _, raw2 = make_key(db, ["tickets:read"], ip_allow=["10.0.0.0/8"])
    r = client.get("/tickets", headers=hdr(raw2))                    # the test client isn't in 10/8
    assert r.status_code == 403 and r.json()["error"]["code"] == "ip_not_allowed"


def test_client_ip_trusts_forwarded_for_only_from_our_proxy():
    req = lambda peer, xff: SimpleNamespace(client=SimpleNamespace(host=peer), headers={"x-forwarded-for": xff})  # noqa: E731
    assert S.client_ip(req("127.0.0.1", "203.0.113.9, 127.0.0.1")) == "203.0.113.9"
    assert S.client_ip(req("198.51.100.7", "10.0.0.1")) == "198.51.100.7"  # a direct caller can't spoof


def test_missing_wrong_and_intake_only_keys(db, client):
    assert client.get("/tickets").json()["error"]["code"] == "invalid_key"
    assert client.get("/tickets", headers=hdr("itsm_nope")).status_code == 401
    _, intake = S.create_key(db, 1, "SIEM", ["alerts:ingest"], ADMIN)
    assert client.get("/tickets", headers=hdr(intake)).status_code == 403


# ── scopes per object and method; the service user's own permissions ────────

def test_scope_enforced_per_object_and_method(db, client):
    _, raw = make_key(db, ["tickets:read"])
    assert client.get("/tickets", headers=hdr(raw)).status_code == 200
    r = client.patch("/tickets/1", json={"priority": "High"}, headers=hdr(raw))
    assert r.status_code == 403 and r.json()["error"]["code"] == "insufficient_scope"
    for path in ("/cmdb/cis", "/catalogue/items", "/changes/1", "/problems/1", "/tickets/1/comments"):
        assert client.get(path, headers=hdr(raw)).status_code == 403, path
    _, cmdb = make_key(db, ["cmdb:read"])
    assert client.get("/cmdb/cis", headers=hdr(cmdb)).status_code == 200
    assert client.get("/tickets", headers=hdr(cmdb)).status_code == 403
    assert client.post("/cmdb/cis", json={"code": "CI-1", "name": "core"}, headers=hdr(cmdb)).status_code == 403


def test_key_stops_when_its_service_user_loses_access(db, client):
    _, raw = make_key(db, ["tickets:read"])
    db.query(Tenant).update({"primary_contact_email": None})         # the admin is no longer privileged
    db.commit()
    r = client.get("/tickets", headers=hdr(raw))
    assert r.status_code == 403 and "no longer has" in r.json()["error"]["message"]
    db.query(GRCUser).filter_by(email=ADMIN).update({"is_active": False})
    db.commit()
    assert "no longer active" in client.get("/tickets", headers=hdr(raw)).json()["error"]["message"]


def test_tenant_isolation(db):
    other = _tenant_db(2, "globex")
    try:
        _, raw = make_key(db, ["tickets:read"])                     # tenant 1's key
        r = client_for(other).get("/tickets", headers=hdr(raw))     # tenant 2's database: the hash isn't there
        assert r.status_code == 401
        # same database, another tenant's key row: refused too
        row, raw2 = make_key(other, ["tickets:read"], tid=2)
        row.tenant_id = 1
        other.commit()
        assert client_for(other).get("/tickets", headers=hdr(raw2)).status_code == 401
    finally:
        P.api.dependency_overrides.clear()
        other.close()


# ── reads, paging, errors ───────────────────────────────────────────────────

def test_list_pages_with_cursor_filters_and_sort(db, client):
    _, raw = make_key(db, ["tickets:read"])
    seen, cursor = [], None
    while True:
        r = client.get("/tickets", params={"limit": 2, "sort": "created", **({"cursor": cursor} if cursor else {})},
                       headers=hdr(raw)).json()
        seen += [t["id"] for t in r["data"]]
        cursor = r["next_cursor"]
        if not r["has_more"]:
            break
    assert seen == [1, 2, 3, 4, 5]
    got = client.get("/tickets", params={"q": "down 3", "status": "In Progress"}, headers=hdr(raw)).json()["data"]
    assert [t["id"] for t in got] == [3] and got[0]["status"] == "In Progress" and got[0]["process"] == "incident"
    bad = client.get("/tickets", params={"cursor": "garbage"}, headers=hdr(raw))
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_request"
    assert client.get("/tickets", params={"sort": "subject"}, headers=hdr(raw)).status_code == 400


def test_errors_are_consistent_json(db, client):
    _, raw = make_key(db, ["tickets:read", "tickets:write"])
    nf = client.get("/tickets/999", headers=hdr(raw))
    assert nf.status_code == 404 and nf.json()["error"]["code"] == "not_found"
    bad = client.post("/tickets/1/resolve", json={"notes": "x"}, headers=hdr(raw))
    assert bad.status_code == 422 and bad.json()["error"]["details"][0]["field"] == "resolution_code"


# ── gates still enforced ────────────────────────────────────────────────────

def test_resolve_needs_a_code_and_goes_through_the_gate(db, client):
    _, raw = make_key(db, ["tickets:read", "tickets:write"])
    r = client.patch("/tickets/1", json={"status": "Resolved"}, headers=hdr(raw))
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    r = client.post("/tickets/1/resolve", json={"resolution_code": "Made up", "notes": "Done"}, headers=hdr(raw))
    assert r.status_code == 409 and "resolution code" in r.json()["error"]["message"]
    assert db.get(HDTicket, 1).status_category == "Open"
    r = client.post("/tickets/1/resolve", json={"resolution_code": "Solved (permanently)",
                                                "notes": "Restarted the VPN concentrator."}, headers=hdr(raw))
    assert r.status_code == 200 and r.json()["status"] == "Resolved"
    audit = db.query(AuditLog).all()
    assert any("Core banking" in json.dumps(a.changes, default=str) for a in audit)   # the key name is on record


# ── idempotency, rate limit ─────────────────────────────────────────────────

def test_idempotency_key_replays_instead_of_repeating(db, client):
    _, raw = make_key(db, ["comments:write", "comments:read"])
    body = {"content": "Checked the logs.", "internal": True}
    a = client.post("/tickets/2/comments", json=body, headers=hdr(raw, **{"Idempotency-Key": "abc-1"}))
    b = client.post("/tickets/2/comments", json=body, headers=hdr(raw, **{"Idempotency-Key": "abc-1"}))
    assert a.status_code == b.status_code == 201 and b.headers.get("Idempotent-Replayed") == "true"
    assert db.query(HDTicketComment).filter_by(reference_ticket_id=2).count() == 1
    c = client.post("/tickets/2/comments", json={**body, "content": "Other"}, headers=hdr(raw, **{"Idempotency-Key": "abc-1"}))
    assert c.status_code == 422 and c.json()["error"]["code"] == "idempotency_key_reused"
    notes = client.get("/tickets/2/comments", headers=hdr(raw)).json()["data"]
    assert [n["kind"] for n in notes] == ["note"]


def test_failed_post_frees_its_idempotency_key(db, client):
    _, raw = make_key(db, ["tickets:write"])
    h = hdr(raw, **{"Idempotency-Key": "k2"})
    assert client.post("/tickets/1/resolve", json={"resolution_code": "x", "notes": "y"}, headers=h).status_code == 409
    assert db.query(ItsmApiIdempotency).count() == 0


def test_rate_limit_per_key(db, client, monkeypatch):
    monkeypatch.setattr(R, "RATE_PER_MIN", 2)
    _, raw = make_key(db, ["tickets:read"])
    codes = [client.get("/tickets", headers=hdr(raw)).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = client.get("/tickets", headers=hdr(raw))
    assert r.json()["error"]["code"] == "rate_limited" and int(r.headers["Retry-After"]) >= 1


# ── KB and CMDB writes keep their rules ─────────────────────────────────────

def test_kb_reads_published_for_any_key_and_publish_rule_applies(db, client):
    db.add_all([HDArticle(tenant_id=1, title="Reset VPN", status="Published", content="<p>Steps</p>"),
                HDArticle(tenant_id=1, title="Secret draft", status="Draft", content="x")])
    db.commit()
    _, reader = make_key(db, ["tickets:read"])
    titles = [a["title"] for a in client.get("/kb/articles", headers=hdr(reader)).json()["data"]]
    assert titles == ["Reset VPN"]
    assert client.get("/kb/articles", params={"status": "Draft"}, headers=hdr(reader)).status_code == 403
    assert client.post("/kb/articles", json={"title": "x"}, headers=hdr(reader)).status_code == 403
    _, author = make_key(db, ["kb:write"])
    r = client.post("/kb/articles", json={"title": "Empty", "status": "Published", "content": ""}, headers=hdr(author))
    assert r.status_code == 400 and "content" in r.json()["error"]["message"]
    r = client.post("/kb/articles", json={"title": "New", "content": "<p>Body</p>"}, headers=hdr(author))
    assert r.status_code == 201 and r.json()["status"] == "Draft"


def test_cmdb_write_and_duplicate_code(db, client):
    _, raw = make_key(db, ["cmdb:read", "cmdb:write"])
    r = client.post("/cmdb/cis", json={"code": "CI-1", "name": "Core switch"}, headers=hdr(raw))
    assert r.status_code == 201 and r.json()["name"] == "Core switch"
    assert client.post("/cmdb/cis", json={"code": "CI-1", "name": "Dup"}, headers=hdr(raw)).status_code == 409
    assert client.patch(f"/cmdb/cis/{r.json()['id']}", json={"owner": "net@bank.test"},
                        headers=hdr(raw)).json()["owner"] == "net@bank.test"


# ── webhooks ────────────────────────────────────────────────────────────────

def test_new_webhook_events_are_signed_and_emitted(db, monkeypatch):
    sent = []
    monkeypatch.setattr(tickets, "_emit", lambda event, db_, tid, t: sent.append((event, t.id)))
    w, secret = D.create_webhook(db, 1, {"name": "SOC", "url": "https://soc.bank.test/hook",
                                          "events": ["change_approved", "problem_known_error", "ticket_updated"]}, ADMIN)
    url, body, headers = D.build_request(db.get(ItsmWebhook, w["id"]), "change_approved", {"id": 7})
    assert headers["X-CAIVA-Signature"] == "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    ch = HDTicket(tenant_id=1, subject="Patch core", process="change", approval_state="pending_approval")
    pb = HDTicket(tenant_id=1, subject="VPN flaps", process="problem")
    db.add_all([ch, pb])
    db.commit()
    tickets.update_ticket(db, 1, ch.id, {"approval_state": "approved"})
    tickets.update_ticket(db, 1, ch.id, {"approval_state": "approved"})   # no second event
    tickets.update_ticket(db, 1, pb.id, {"known_error": True})
    assert sent == [("change_approved", ch.id), ("problem_known_error", pb.id)]


def test_create_ticket_through_the_console_path_once(db, client):
    _, raw = make_key(db, ["tickets:read", "tickets:write"])
    body = {"subject": "Card switch time-outs", "process": "incident", "raised_by": "ops@bank.test"}
    h = hdr(raw, **{"Idempotency-Key": "core-4711"})
    a, b = client.post("/tickets", json=body, headers=h), client.post("/tickets", json=body, headers=h)
    assert a.status_code == b.status_code == 201, a.text
    assert a.json()["id"] == b.json()["id"] and a.json()["raised_by"] == "ops@bank.test"
    assert db.query(HDTicket).filter_by(subject="Card switch time-outs").count() == 1
    assert client.post("/tickets", json={"process": "incident"}, headers=hdr(raw)).status_code == 422


def test_change_approval_keeps_segregation_of_duties(db, client):
    _, raw = make_key(db, ["changes:read", "changes:write"])
    own = HDTicket(tenant_id=1, subject="Patch core", process="change", approval_state="pending_approval", raised_by=ADMIN)
    other = HDTicket(tenant_id=1, subject="Patch edge", process="change", approval_state="pending_approval",
                     raised_by="eng@bank.test")
    db.add_all([own, other])
    db.commit()
    r = client.post(f"/changes/{own.id}/approve", json={}, headers=hdr(raw))
    assert r.status_code == 400 and "segregation" in r.json()["error"]["message"]
    r = client.post(f"/changes/{other.id}/approve", json={"comment": "Low risk"}, headers=hdr(raw))
    assert r.status_code == 200 and r.json()["approval_state"] == "approved"
    assert client.get("/changes/1", headers=hdr(raw)).status_code == 404       # an incident is not a change


def test_openapi_document_names_scopes_and_webhooks():
    doc = P.openapi_document()
    assert doc["paths"]["/tickets"]["get"]["x-scope"] == "tickets:read"
    assert doc["paths"]["/kb/articles"]["get"]["x-scope"] == "any REST key"
    assert {"change_approved", "problem_known_error", "ticket_updated"} <= set(doc["webhooks"])
    assert "/openapi.json" not in doc["paths"] and doc["servers"][0]["url"] == "/api/helpdesk/v1"
