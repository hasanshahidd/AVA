"""Data protection (AI Governance > Data protection): the page's settings call the gateway's and AI Observability's own
saves (other rules and every default untouched), permissions, the test box (nothing stored, no text in the audit row),
browser protection's policy and key-authenticated extension calls (policy, events, revoke, raw text refused), the
extension zip, the counts never breaking the page, and the shared detection vectors the extension tests against.
Two sqlite tenant databases; nothing leaves the process."""
import os

os.environ.setdefault("SESSION_SECRET", "test-data-protection-throwaway")

import io
import json
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from grc.ai_gateway.customer import keys as GK, limits
from grc.ai_gateway.customer.models import AiGatewayPayload, AiGatewayRequest
from grc.models import AuditLog, GRCUser, Permission, Role, RolePermission, Tenant, UserRole, get_db
from grc.modules.ai_observability import keys as OK
from grc.modules.ai_observability import router as OR
from grc.modules.ai_observability import router_ingest as RI
from grc.modules.ai_observability.models import AiObsRuleHit
from grc.modules.data_protection import detect, events
from grc.modules.data_protection import router as R
from grc.modules.data_protection import router_ext as X
from grc.modules.data_protection.models import DpBrowserEvent, DpBrowserKey
from grc.modules.workflows.models import WfEvent
from grc.routers.admin_router import get_current_tenant_user, get_tenant_db

ADMIN = "admin@acme.test"
CARD = "4111 1111 1111 1111"
TABLES = [Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, WfEvent, AiGatewayRequest,
          AiGatewayPayload, AiObsRuleHit, DpBrowserKey, DpBrowserEvent]
VECTORS = Path(__file__).resolve().parents[2] / "browser-extension" / "caiva-data-guard" / "test" / "vectors.json"


# ─── fixtures ────────────────────────────────────────────────────────────────

def _tenant_db(slug, tid):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _connect(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None

    @event.listens_for(eng, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    Tenant.metadata.create_all(eng, tables=[m.__table__ for m in TABLES])
    make = sessionmaker(bind=eng, expire_on_commit=False)
    with make() as s:
        s.add(Tenant(id=tid, name=slug.title(), slug=slug, primary_contact_email=ADMIN, settings={}))
        s.add_all([GRCUser(id=1, username="admin", email=ADMIN), GRCUser(id=2, username="viewer", email="v@acme.test")])
        s.commit()
    return make


@pytest.fixture
def env(monkeypatch):
    dbs = {"acme": _tenant_db("acme", 1), "beta": _tenant_db("beta", 2)}
    monkeypatch.setattr(GK, "open_session", lambda slug: dbs[slug]() if slug in dbs else None)
    monkeypatch.setattr(limits, "_redis", lambda: None)
    RI._local_windows.clear()
    events._last_purge.clear()
    app = FastAPI()
    app.include_router(R.router)
    app.include_router(X.router)
    app.include_router(OR.router)
    state = {"dbs": dbs, "app": app}
    use(state, "acme", 1)
    yield state


def use(state, slug, user_id):
    make, app = state["dbs"][slug], state["app"]

    def _db():
        s = make()
        try:
            yield s
        finally:
            s.close()

    def _tdb(db: Session = Depends(get_db)):
        return db

    def _user():
        with make() as s:
            return s.get(GRCUser, user_id)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_tenant_db] = _tdb
    app.dependency_overrides[get_current_tenant_user] = _user
    state["slug"] = slug
    state["client"] = TestClient(app)
    return state["client"]


def q(state, fn, slug=None):
    with state["dbs"][slug or state["slug"]]() as s:
        return fn(s)


def grant_view(state, user_id=2):
    def go(db):
        perm, role = Permission(name=R.VIEW, resource="assets", action="view"), Role(name="AI viewer")
        db.add_all([perm, role])
        db.flush()
        db.add_all([RolePermission(role_id=role.id, permission_id=perm.id),
                    UserRole(user_id=user_id, role_id=role.id, tenant_id=1)])
        db.commit()
    q(state, go)


def browser_body(**changes):
    body = {"enabled": True, "rules": {"secret": "block", "card": "block", "cnic": "block", "iban": "block",
                                       "ntn": "warn", "passport": "warn", "ssn": "warn", "email": "off"},
            "allow_send_anyway": True, "mask_option": True, "message": "Ask the IT desk.", "sites": "all_ai",
            "extra_sites": [], "skip_sites": []}
    return {**body, **changes}


def new_key(state):
    r = state["client"].post("/data-protection/browser/keys", json={"name": "All browsers"})
    assert r.status_code == 201, r.text
    return r.json()["key"]


def ext(state, key):
    return {"Authorization": f"Bearer {key}"}


def an_event(**changes):
    return {"at": datetime.utcnow().isoformat() + "Z", "site": "chatgpt.com", "kinds": {"card": 1}, "action": "blocked",
            "trigger": "paste", "device": "WS01", "user": "jane@acme.test", "browser": "Chrome 131",
            "ext_version": "1.0.0", **changes}


# ─── the page and the moved settings ─────────────────────────────────────────

def test_page_shows_defaults_unchanged(env):
    r = env["client"].get("/data-protection")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["can_edit"] is True
    p = d["places"]
    t = q(env, lambda s: s.query(Tenant).first())
    assert {k: p["gateway"][k] for k in GK.settings_of(t)} == GK.settings_of(t)            # the gateway's own defaults
    assert p["gateway"]["capture"] is True
    assert p["observability"]["capture_text"] is False                                       # text capture stays OFF
    assert p["observability"]["pii_mask"] is OK.settings_of(t)["pii_mask"]
    assert p["observability"]["data_leak_rule"] is True
    assert p["helpdesk"]["always_on"] is True and p["helpdesk"]["kinds"] == ["secret", "email", "card", "iban"]
    assert "Names stay" in p["helpdesk"]["note"] and "Luhn" not in p["helpdesk"]["note"]
    b = p["browser"]
    assert b["enabled"] is False and b["rules"]["card"] == "block" and b["rules"]["ntn"] == "warn"
    assert b["rules"]["email"] == "off" and b["sites"] == "all_ai" and b["active_keys"] == 0
    assert b["ai_sites_count"] > 50
    kinds = {k["key"]: k for k in d["kinds"]}
    assert kinds["card"]["masked"] == "Card <CREDIT_CARD>" and kinds["secret"]["always_on"] is True
    assert kinds["person"]["browser"] is False
    assert set(d["counts_7d"]) == {"gateway", "observability", "browser"}
    assert d["counts_7d"]["browser"] == {"warned": 0, "blocked": 0, "masked": 0, "sent_anyway": 0}
    assert q(env, lambda s: s.query(Tenant).first().settings) == {}                        # reading stores nothing


def test_observability_put_keeps_other_rules(env):
    c = env["client"]
    cur = c.get("/ai-observability/settings").json()
    body = {k: cur[k] for k in ("capture_text", "pii_mask", "retention_days", "payload_retention_days", "rules")}
    body["rules"] = {**body["rules"], "model_allowlist": {"enabled": True, "models": ["claude-*"]},
                     "risky_tools": {"enabled": True, "tools": ["Bash"]}}
    assert c.put("/ai-observability/settings", json=body).status_code == 200
    r = c.put("/data-protection/observability", json={"capture_text": True, "pii_mask": True, "retention_days": 30,
                                                       "payload_retention_days": 7, "data_leak_rule": False})
    assert r.status_code == 200, r.text
    assert r.json()["places"]["observability"]["data_leak_rule"] is False
    after = c.get("/ai-observability/settings").json()
    assert after["capture_text"] is True and after["pii_mask"] is True and after["retention_days"] == 30
    assert after["rules"]["data_leak"] == {"enabled": False}
    assert after["rules"]["model_allowlist"] == {"enabled": True, "models": ["claude-*"]}
    assert after["rules"]["risky_tools"] == {"enabled": True, "tools": ["Bash"]}
    assert after["rules"]["budget"] == cur["rules"]["budget"] and after["rules"]["ai_service"] == cur["rules"]["ai_service"]
    rows = q(env, lambda s: s.query(AuditLog).filter(AuditLog.resource_type == "ai_observability_settings").count())
    assert rows == 2


def test_gateway_put_uses_gateway_save_and_keeps_alerts(env):
    c = env["client"]
    r = c.put("/data-protection/gateway", json={"capture": False, "pii_mask": True, "retention_days": 60,
                                                "payload_retention_days": 14})
    assert r.status_code == 200, r.text
    t = q(env, lambda s: s.query(Tenant).first())
    assert GK.settings_of(t) == {"capture": False, "pii_mask": True, "retention_days": 60, "payload_retention_days": 14}
    assert GK.ALERTS_KEY not in t.settings and GK.alerts_of(t) == GK.ALERT_DEFAULTS
    assert set(t.settings) == {GK.SETTINGS_KEY}
    assert c.put("/data-protection/gateway", json={"capture": True, "pii_mask": True, "retention_days": 1,
                                                   "payload_retention_days": 14}).status_code == 422
    assert c.put("/data-protection/gateway", json={"capture": "yes", "pii_mask": True, "retention_days": 60,
                                                   "payload_retention_days": 14}).status_code == 422


def test_permissions(env):
    grant_view(env)
    viewer = use(env, "acme", 2)
    d = viewer.get("/data-protection")
    assert d.status_code == 200 and d.json()["can_edit"] is False
    assert viewer.post("/data-protection/test", json={"text": "hello"}).status_code == 200
    assert viewer.get("/data-protection/browser/keys").status_code == 200
    for path, body in [("/data-protection/gateway", {}), ("/data-protection/observability", {}),
                       ("/data-protection/browser", browser_body())]:
        assert viewer.put(path, json=body).status_code in (403, 422)
    assert viewer.post("/data-protection/browser/keys", json={"name": "x"}).status_code == 403
    q(env, lambda s: (s.query(UserRole).delete(), s.commit()))
    assert use(env, "acme", 2).get("/data-protection").status_code == 403


# ─── the test box ────────────────────────────────────────────────────────────

def test_test_box_finds_masks_and_stores_nothing(env):
    c = env["client"]
    text = f"Card {CARD}, CNIC 35202-1234567-1, password=Winter2024!x, mail jane.roe@example.com"
    r = c.post("/data-protection/test", json={"text": text})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["counts"] == {"card": 1, "cnic": 1, "secret": 1, "email": 1}
    assert d["browser_action"] == "block"
    for h in d["hits"]:
        assert h["label"] == detect.KINDS[h["kind"]][0]
    assert text[d["hits"][0]["start"]:d["hits"][0]["end"]] == CARD
    assert CARD not in d["masked"] and "Winter2024" not in d["masked"] and "<CNIC>" in d["masked"]
    assert c.post("/data-protection/test", json={"text": "write me a poem"}).json()["browser_action"] == "allow"
    assert c.post("/data-protection/test", json={"text": "NTN 1234567-8"}).json()["browser_action"] == "warn"
    assert c.post("/data-protection/test", json={"text": "x" * (R.TEST_MAX_CHARS + 1)}).status_code == 422
    rows = q(env, lambda s: s.query(AuditLog).filter(AuditLog.resource_type == "data_protection_test").all())
    assert len(rows) == 3
    dump = json.dumps([{c.name: getattr(r, c.name) for c in AuditLog.__table__.columns} for r in rows], default=str)
    assert CARD not in dump and "Winter2024" not in dump and "jane.roe" not in dump
    assert q(env, lambda s: s.query(DpBrowserEvent).count()) == 0


def test_counts_never_break_the_page(env, monkeypatch):
    def boom(*a):
        raise RuntimeError("table missing")
    monkeypatch.setattr(events, "_gateway", boom)
    r = env["client"].get("/data-protection")
    assert r.status_code == 200
    assert r.json()["counts_7d"]["gateway"] is None and r.json()["counts_7d"]["observability"] == {"rule_hits": 0}


def test_counts_are_seven_days(env):
    now = datetime.utcnow()

    def go(s):
        for i, (dec, days) in enumerate([("redacted", 1), ("blocked", 2), ("blocked", 9), (None, 1)]):
            s.add(AiGatewayRequest(tenant_id=1, request_id=f"r{i}", created_at=now - timedelta(days=days),
                                   endpoint="chat", status_code=200, outcome="ok", guardrail_decision=dec))
        s.flush()
        plain = s.query(AiGatewayRequest).filter_by(request_id="r3").one()
        s.add(AiGatewayPayload(tenant_id=1, request_pk=plain.id, created_at=plain.created_at, secrets_masked=2))
        s.add(AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=1, created_at=now))
        s.add(AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=1, created_at=now - timedelta(days=8)))
        s.add(DpBrowserEvent(tenant_id=1, at=now, site="chatgpt.com", kinds={"card": 1}, action="warned", trigger="send"))
        s.commit()
    q(env, go)
    c7 = env["client"].get("/data-protection").json()["counts_7d"]
    assert c7["gateway"] == {"masked": 2, "blocked": 1}
    assert c7["observability"] == {"rule_hits": 1}
    assert c7["browser"]["warned"] == 1


# ─── browser protection ──────────────────────────────────────────────────────

def test_browser_put_validates_and_round_trips(env):
    c = env["client"]
    assert c.put("/data-protection/browser", json=browser_body(extra_sites=["not a site"])).status_code == 422
    assert c.put("/data-protection/browser", json=browser_body(rules={"card": "block"})).status_code == 422
    assert c.put("/data-protection/browser", json=browser_body(message="x" * 301)).status_code == 422
    assert c.put("/data-protection/browser", json={**browser_body(), "colour": "red"}).status_code == 422
    r = c.put("/data-protection/browser", json=browser_body(extra_sites=["AI.Example.com"], skip_sites=["chatgpt.com"]))
    assert r.status_code == 200, r.text
    b = r.json()["places"]["browser"]
    assert b["enabled"] is True and b["extra_sites"] == ["ai.example.com"] and b["skip_sites"] == ["chatgpt.com"]
    assert b["message"] == "Ask the IT desk."
    rows = q(env, lambda s: s.query(AuditLog).filter(AuditLog.resource_type == "data_protection_browser").count())
    assert rows == 1


def test_extension_policy_with_key(env):
    c = env["client"]
    key = new_key(env)
    assert key.startswith("cdp_acme.")
    assert c.get("/data-protection/browser/keys").json()["keys"][0]["state"] == "active"
    r = c.get("/data-protection/browser/policy", headers=ext(env, key))
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["enabled"] is False and p["refresh_minutes"] == 15 and "chatgpt.com" in p["sites"]
    assert len(p["sites"]) == c.get("/data-protection").json()["places"]["browser"]["ai_sites_count"]
    v1 = p["version"]
    c.put("/data-protection/browser", json=browser_body(extra_sites=["ai.example.com"], skip_sites=["chatgpt.com"]))
    p = c.get("/data-protection/browser/policy", headers=ext(env, key)).json()
    assert p["enabled"] is True and "ai.example.com" in p["sites"] and "chatgpt.com" not in p["sites"]
    assert p["version"] != v1 and p["message"] == "Ask the IT desk."
    c.put("/data-protection/browser", json=browser_body(sites="listed", extra_sites=["ai.example.com"]))
    assert c.get("/data-protection/browser/policy", headers=ext(env, key)).json()["sites"] == ["ai.example.com"]
    assert q(env, lambda s: s.query(DpBrowserKey).one().last_used_at) is not None
    assert c.get("/data-protection/browser/policy").status_code == 401
    assert c.get("/data-protection/browser/policy", headers=ext(env, key[:-2] + "zz")).status_code == 401
    assert c.get("/data-protection/browser/policy", headers=ext(env, key.replace("acme", "nope", 1))).status_code == 401


def test_extension_events_store_list_and_refuse_text(env):
    c = env["client"]
    key = new_key(env)
    h = ext(env, key)
    batch = [an_event(), an_event(action="warned", kinds={"ntn": 1}, site="claude.ai", user="ali@acme.test"),
             an_event(at=(datetime.utcnow() - timedelta(days=200)).isoformat())]
    r = c.post("/data-protection/browser/events", headers=h, json={"events": batch})
    assert r.status_code == 200, r.text
    assert r.json() == {"stored": 2, "skipped": 1}                          # past the 180-day retention: dropped
    for bad in [{**an_event(), "text": CARD}, {**an_event(), "value": CARD}, {**an_event(), "content": CARD},
                {**an_event(), CARD: 1}]:                                     # an unknown field refuses the whole batch
        r = c.post("/data-protection/browser/events", headers=h, json={"events": [an_event(), bad]})
        assert r.status_code == 422, bad
        assert CARD not in r.text
    for body in [{"events": [an_event()] * 101}, {"events": [an_event()], "text": CARD}, [an_event()], {"events": "x"}]:
        assert c.post("/data-protection/browser/events", headers=h, json=body).status_code == 422
    assert c.post("/data-protection/browser/events", headers=h, content=b"{not json").status_code == 422
    assert q(env, lambda s: s.query(DpBrowserEvent).count()) == 2
    mixed = [an_event(kinds={CARD: 1}), an_event(site=f"see {CARD}"), an_event(site="https://chatgpt.com/c"),
             an_event(action="pasted"), an_event(kinds={"card": 0, "iban": 0})]
    r = c.post("/data-protection/browser/events", headers=h, json={"events": mixed})
    assert r.json() == {"stored": 1, "skipped": 4}                          # bad events skipped, the batch kept
    assert q(env, lambda s: s.query(DpBrowserEvent).order_by(DpBrowserEvent.id.desc()).first().kinds) == {}
    q(env, lambda s: (s.query(DpBrowserEvent).filter(DpBrowserEvent.kinds == {}).delete(), s.commit()))
    assert c.post("/data-protection/browser/events", json={"events": [an_event()]}).status_code == 401
    assert q(env, lambda s: s.query(DpBrowserEvent).count()) == 2
    long_device = c.post("/data-protection/browser/events", headers=h, json={"events": [an_event(device="D" * 500)]})
    assert long_device.status_code == 200
    assert len(q(env, lambda s: s.query(DpBrowserEvent).order_by(DpBrowserEvent.id.desc()).first().device)) == 120
    hosts = [an_event(site=x, kinds={}) for x in ("10.0.0.5", "localhost", "intranet", "[::1]", "ChatGPT.com.")]
    assert c.post("/data-protection/browser/events", headers=h, json={"events": hosts}).json() == {"stored": 5, "skipped": 0}
    assert {"10.0.0.5", "localhost", "intranet", "::1"} <= set(q(env, lambda s: [e.site for e in s.query(DpBrowserEvent)]))
    q(env, lambda s: (s.query(DpBrowserEvent).filter(DpBrowserEvent.kinds == {}).delete(), s.commit()))

    big = c.post("/data-protection/browser/events", headers=h, json={"events": [an_event(kinds={}, too_large=True)]})
    assert big.json() == {"stored": 1, "skipped": 0}
    assert c.post("/data-protection/browser/events", headers=h,
                  json={"events": [an_event(too_large="yes")]}).json() == {"stored": 0, "skipped": 1}
    rows = c.get("/data-protection/browser/events").json()["rows"]
    assert rows[0]["too_large"] is True and rows[0]["kinds"] == {} and rows[1]["too_large"] is False
    q(env, lambda s: (s.query(DpBrowserEvent).filter(DpBrowserEvent.too_large.is_(True)).delete(), s.commit()))

    d = c.get("/data-protection/browser/events?days=7").json()
    assert d["total"] == 3 and d["capped"] is False
    assert d["summary"]["by_action"]["blocked"] == 2 and d["summary"]["by_action"]["warned"] == 1
    assert d["summary"]["by_kind"] == {"card": 2, "ntn": 1}
    assert d["summary"]["by_site"][0] == {"site": "chatgpt.com", "n": 2}
    assert {"user": "ali@acme.test", "n": 1} in d["summary"]["by_person"]
    assert len(d["summary"]["per_day"]) == 8 and sum(x["blocked"] for x in d["summary"]["per_day"]) == 2
    assert c.get("/data-protection/browser/events?kind=ntn").json()["total"] == 1
    assert c.get("/data-protection/browser/events?action=warned").json()["rows"][0]["site"] == "claude.ai"
    assert c.get("/data-protection/browser/events?q=ali").json()["total"] == 1
    assert c.get("/data-protection/browser/events?days=5").status_code == 422
    assert c.get("/data-protection/browser/events?size=1&page=2").json()["rows"][0]["id"]
    assert use(env, "beta", 1).get("/data-protection/browser/events").json()["total"] == 0      # tenant isolation


def test_revoked_key_is_refused(env):
    c = env["client"]
    key = new_key(env)
    kid = c.get("/data-protection/browser/keys").json()["keys"][0]["id"]
    r = c.post(f"/data-protection/browser/keys/{kid}/revoke")
    assert r.status_code == 200 and r.json()["state"] == "revoked"
    assert c.get("/data-protection/browser/policy", headers=ext(env, key)).status_code == 401
    assert c.post("/data-protection/browser/events", headers=ext(env, key), json={"events": [an_event()]}).status_code == 401
    assert c.post("/data-protection/browser/keys/999/revoke").status_code == 404


def test_failed_keys_are_limited_but_never_a_valid_key(env, monkeypatch):
    monkeypatch.setattr(X, "FAILS_PER_SOURCE", 3)
    c = env["client"]
    good = new_key(env)
    bad = {"Authorization": "Bearer cdp_acme." + "x" * 43}
    assert [c.get("/data-protection/browser/policy", headers=bad).status_code for _ in range(4)] == [401, 401, 401, 429]
    assert c.get("/data-protection/browser/policy", headers=ext(env, good)).status_code == 200    # same IP, same tenant
    other = {"Authorization": "Bearer cdp_beta." + "x" * 43}
    assert c.get("/data-protection/browser/policy", headers=other).status_code == 401           # counted per tenant


def test_events_per_key_are_capped(env, monkeypatch):
    monkeypatch.setattr(X, "EVENTS_PER_KEY_PER_MINUTE", 3)
    c, h = env["client"], ext(env, new_key(env))
    assert c.post("/data-protection/browser/events", headers=h, json={"events": [an_event()] * 2}).status_code == 200
    r = c.post("/data-protection/browser/events", headers=h, json={"events": [an_event()] * 2})
    assert r.status_code == 429 and r.headers["Retry-After"]
    assert q(env, lambda s: s.query(DpBrowserEvent).count()) == 2


def test_rows_per_tenant_are_capped_by_the_purge(env, monkeypatch):
    monkeypatch.setattr(events, "MAX_ROWS_PER_TENANT", 3)
    now = datetime.utcnow()
    q(env, lambda s: (s.add_all([DpBrowserEvent(tenant_id=1, at=now - timedelta(hours=i), site="chatgpt.com",
                                                kinds={"card": 1}, action="blocked", trigger="paste") for i in range(5)]),
                      s.commit()))
    env["client"].post("/data-protection/browser/events", headers=ext(env, new_key(env)), json={"events": [an_event()]})
    ats = q(env, lambda s: sorted(e.at for e in s.query(DpBrowserEvent)))
    assert len(ats) == 3 and min(ats) > now - timedelta(hours=2, minutes=1)                      # the oldest went


def test_old_events_are_purged(env):
    key = new_key(env)
    q(env, lambda s: (s.add(DpBrowserEvent(tenant_id=1, at=datetime.utcnow() - timedelta(days=181), site="chatgpt.com",
                                            kinds={"card": 1}, action="blocked", trigger="paste")), s.commit()))
    env["client"].post("/data-protection/browser/events", headers=ext(env, key), json={"events": [an_event()]})
    assert q(env, lambda s: s.query(DpBrowserEvent).count()) == 1


def test_saves_over_someone_elses_change_are_refused(env):
    c = env["client"]
    places = c.get("/data-protection").json()["places"]
    gw = {"capture": False, "pii_mask": True, "retention_days": 60, "payload_retention_days": 14}
    ob = {"capture_text": True, "pii_mask": True, "retention_days": 30, "payload_retention_days": 7, "data_leak_rule": True}
    for path, body, place in [("gateway", gw, "gateway"), ("observability", ob, "observability"),
                              ("browser", browser_body(), "browser")]:
        old = places[place]["version"]
        r = c.put(f"/data-protection/{path}", json={**body, "base_version": old})
        assert r.status_code == 200, r.text
        assert r.json()["places"][place]["version"] != old
        r = c.put(f"/data-protection/{path}", json={**body, "base_version": old})                # stale: refused
        assert r.status_code == 409 and r.json() == R.CHANGED
        assert c.put(f"/data-protection/{path}", json=body).status_code == 200                 # no version: saved
    # a change to another observability rule elsewhere does not make this page's version stale
    v = c.get("/data-protection").json()["places"]["observability"]["version"]
    cur = c.get("/ai-observability/settings").json()
    body = {k: cur[k] for k in ("capture_text", "pii_mask", "retention_days", "payload_retention_days", "rules")}
    body["rules"]["budget"] = {"enabled": True, "usd_per_month": 50}
    assert c.put("/ai-observability/settings", json=body).status_code == 200
    assert c.put("/data-protection/observability", json={**ob, "base_version": v}).status_code == 200


def test_skip_sites_remove_subdomains(env):
    c, key = env["client"], new_key(env)
    c.put("/data-protection/browser", json=browser_body(sites="listed", extra_sites=["copilot.microsoft.com", "a.example.com",
                                                                                     "example.com", "chatgpt.com"],
                                                        skip_sites=["example.com"]))
    p = c.get("/data-protection/browser/policy", headers=ext(env, key)).json()
    assert p["sites"] == ["copilot.microsoft.com", "chatgpt.com"] and p["skip_sites"] == ["example.com"]
    c.put("/data-protection/browser", json=browser_body(skip_sites=["copilot.microsoft.com"]))
    p = c.get("/data-protection/browser/policy", headers=ext(env, key)).json()
    assert "copilot.microsoft.com" not in p["sites"] and "microsoft.com" not in p["skip_sites"]
    assert c.put("/data-protection/browser", json=browser_body(extra_sites=["intranet", "10.1.2.3"])).status_code == 200
    for bad in ["https://chatgpt.com", "chatgpt.com/c", "chat gpt.com"]:
        assert c.put("/data-protection/browser", json=browser_body(extra_sites=[bad])).status_code == 422


def test_extension_zip_takes_only_extension_files(env, monkeypatch, tmp_path):
    for name in ("manifest.json", "content.js", "popup.html", "a.css", "README.md", "icons/i.png", "x.pem", "x.crx",
                 "x.key", ".env", "test/t.js", "node_modules/m/index.js", ".git/config.json", "notes.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    monkeypatch.setenv("DP_EXTENSION_DIR", str(tmp_path))
    names = zipfile.ZipFile(io.BytesIO(env["client"].get("/data-protection/browser/extension.zip").content)).namelist()
    assert sorted(names) == sorted(f"caiva-data-guard/{n}" for n in ("manifest.json", "content.js", "popup.html",
                                                                     "a.css", "README.md", "icons/i.png"))
    monkeypatch.setenv("DP_EXTENSION_DIR", str(tmp_path / "missing"))
    r = env["client"].get("/data-protection/browser/extension.zip")
    assert r.status_code == 404 and "not on this server" in r.json()["detail"]


def test_extension_zip_and_setup(env, monkeypatch):
    c = env["client"]
    r = c.get("/data-protection/browser/extension.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert names and all(n.startswith("caiva-data-guard/") for n in names)
    assert not any(n.startswith("caiva-data-guard/test/") for n in names)
    s = c.get("/data-protection/browser/setup").json()
    policy = json.loads(s["chrome_policy_json"])
    assert policy["3rdparty"]["extensions"]["<extension id>"]["key"] == "<paste key>"
    assert s["server_url_hint"].endswith("/api") and json.loads(s["edge_policy_json"]) == policy
    assert c.get("/data-protection/browser/setup", headers={"X-Forwarded-Host": "evil.example"}).json()[
        "server_url_hint"] == "http://testserver/api"                                           # not trusted
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://caiva.bank.example/")
    assert c.get("/data-protection/browser/setup").json()["server_url_hint"] == "https://caiva.bank.example/api"


# ─── shared detection vectors ────────────────────────────────────────────────

def test_shared_vectors_match_the_server_detectors():
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert len(vectors) >= 25 and any(not v["kinds"] for v in vectors)
    for v in vectors:
        assert set(v["kinds"]) <= set(detect.BROWSER_KINDS)
        assert detect.counts(detect.find(v["text"], detect.BROWSER_KINDS)) == v["kinds"], v["text"]
