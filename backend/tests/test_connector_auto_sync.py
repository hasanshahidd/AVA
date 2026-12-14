"""Connector auto-sync timers (connectors/auto_sync.py): interval resolution, due computation with
back-off, the one-minute tick (only due, not-running connections; no overlapping ticks) and the
Administrator-only, validated timer API."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, GRCUser, IntegrationConnection, Role, SyncHistory, Tenant, UserRole
from grc.modules.connectors import auto_sync as A
from grc.modules.connectors import router as R

TID = 1
NOW = datetime(2026, 12, 12, 11, 30)


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    Tenant.__table__.metadata.create_all(eng, tables=[
        Tenant.__table__, GRCUser.__table__, Role.__table__, UserRole.__table__, IntegrationConnection.__table__,
        SyncHistory.__table__, AuditLog.__table__])
    s = sessionmaker(bind=eng)()
    s.add(Tenant(id=TID, name="Bank", slug="bank", settings={}))
    s.commit()
    yield s
    s.close()


def _conn(db, name, category="siem", status="connected", last=None, failures=0, own=None, active=True):
    c = IntegrationConnection(tenant_id=TID, integration_type="splunk", category=category, connection_name=name,
                              console_url="https://x", status=status, is_active=active, last_sync_at=last,
                              consecutive_failures=failures,
                              provider_config={A.CONFIG_KEY: own} if own is not None else {})
    db.add(c)
    db.commit()
    return c


def _settings(db, **cfg):
    t = db.query(Tenant).get(TID)
    t.settings = {A.SETTINGS_KEY: cfg}
    db.commit()


# ── resolution ───────────────────────────────────────────────────────────────

def test_interval_connection_beats_category_beats_default(db):
    cfg = A.config_from_settings({A.SETTINGS_KEY: {"default": 240, "categories": {"siem": 15}}})
    assert A.resolve(SimpleNamespace(category="siem", provider_config={A.CONFIG_KEY: 5}), cfg) == (5, "connection")
    assert A.resolve(SimpleNamespace(category="siem", provider_config={}), cfg) == (15, "category")
    assert A.resolve(SimpleNamespace(category="edr", provider_config={}), cfg) == (240, "default")
    assert A.resolve(SimpleNamespace(category="edr", provider_config={A.CONFIG_KEY: 0}), cfg) == (0, "connection")
    assert A.resolve(SimpleNamespace(category="easm_source", provider_config={}), cfg) == (None, None)


def test_default_is_hourly_and_bad_stored_values_are_ignored():
    assert A.config_from_settings({}) == {"default": 60, "categories": {}}
    assert A.config_from_settings({A.SETTINGS_KEY: {"default": 7, "categories": {"siem": 3, "bogus": 5}}}) == \
        {"default": 60, "categories": {}}


def test_validate_config():
    assert A.validate_config({"default": 0, "categories": {"siem": 5, "edr": None}}) == \
        {"default": 0, "categories": {"siem": 5}}
    for bad in ({"default": 10}, {"default": 60, "categories": {"siem": 2}}, {"default": 60, "categories": {"x": 5}},
                {"default": True}, {"default": 60, "extra": 1}):
        with pytest.raises(ValueError):
            A.validate_config(bad)


# ── due ──────────────────────────────────────────────────────────────────────

def test_due_computation_and_backoff():
    c = SimpleNamespace(last_sync_at=NOW - timedelta(minutes=14), consecutive_failures=0)
    assert A.next_sync_at(c, 15, None) == NOW + timedelta(minutes=1)
    assert A.next_sync_at(c, 0, None) is None                                   # Off
    assert A.next_sync_at(SimpleNamespace(last_sync_at=None, consecutive_failures=0), 60, None) <= datetime.utcnow()
    # a crashed attempt (history row only) counts as the last attempt
    assert A.next_sync_at(c, 15, NOW) == NOW + timedelta(minutes=15)
    assert [A.wait_minutes(15, f) for f in (0, 2, 3, 4, 10)] == [15, 15, 30, 60, 1440]
    assert A.wait_minutes(1440, 9) == 1440


def test_due_connections_only_due_active_and_retryable(db):
    due = _conn(db, "due", last=NOW - timedelta(minutes=61))
    _conn(db, "fresh", last=NOW - timedelta(minutes=30))
    _conn(db, "off", last=None, own=0)
    _conn(db, "inactive", last=None, active=False)
    _conn(db, "deactivated", status="deactivated", last=None)
    _conn(db, "scanner", category="vuln_scanner", last=None)
    _conn(db, "backing-off", status="error", failures=5, last=NOW - timedelta(hours=2))      # waits 8 h
    retry = _conn(db, "retry", status="error", failures=1, last=NOW - timedelta(hours=2))
    fast = _conn(db, "fast-category", category="edr", last=NOW - timedelta(minutes=6))
    _settings(db, default=60, categories={"edr": 5})
    assert sorted(A.due_connections(db, TID, NOW)) == sorted([due.id, retry.id, fast.id])


class FakeRedis:
    def __init__(self):
        self.keys = {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.keys:
            return None
        self.keys[k] = v
        return True

    def delete(self, k):
        self.keys.pop(k, None)


def test_tick_dispatches_due_connections_once_and_skips_running(db):
    a = _conn(db, "a", last=NOW - timedelta(hours=2))
    b = _conn(db, "b", last=NOW - timedelta(hours=2))
    r, sent = FakeRedis(), []
    A.mark_running(r, "bank", b.id)                       # b is mid-sync (manual Sync or a previous tick)
    assert A.dispatch_due(db, "bank", TID, NOW, r, lambda slug, cid: sent.append(cid)) == 1
    assert sent == [a.id]
    assert A.dispatch_due(db, "bank", TID, NOW, r, lambda slug, cid: sent.append(cid)) == 0   # a now queued
    A.release(r, "bank", a.id)
    A.release(r, "bank", b.id)
    assert A.dispatch_due(db, "bank", TID, NOW, r, lambda slug, cid: sent.append(cid)) == 2


def test_failed_dispatch_releases_the_flag(db):
    a = _conn(db, "a", last=None)
    r = FakeRedis()

    def boom(slug, cid):
        raise RuntimeError("broker down")
    assert A.dispatch_due(db, "bank", TID, NOW, r, boom) == 0 and not r.keys


def test_tick_lock_prevents_overlap(monkeypatch):
    from grc.tasks import connectors as T

    class Held:
        def acquire(self, blocking=False):
            return False
    monkeypatch.setattr(T, "_beat_lock", lambda name, timeout: Held())
    assert T.sync_all_active() == {"skipped": "previous auto-sync tick still running"}


def test_beat_ticks_every_minute():
    from grc.celery_app import celery_app
    sched = celery_app.conf.beat_schedule
    assert "connectors-hourly-sync" not in sched
    e = sched["connectors-auto-sync"]
    assert (e["task"], e["schedule"]) == ("connectors.sync_all_active", 60) and e["options"]["expires"] < 60
    assert sched["helpdesk-directory-sync"]["schedule"] == 60


def test_run_connector_sync_flags_running_and_clears(monkeypatch, db):
    from grc.modules.connectors import sync_runner
    from grc.tasks import connectors as T
    c = _conn(db, "a")
    r, seen = FakeRedis(), []
    monkeypatch.setattr(A, "redis_client", lambda: r)
    monkeypatch.setattr(sync_runner, "run_inline_sync",
                        lambda conn, _db, actor=None, sync_type="manual":
                        seen.append((dict(r.keys), actor, sync_type)) or {"success": True})
    T.run_connector_sync.run("bank", c.id, 7, db=db)
    assert seen == [({A._key("bank", c.id): "1"}, 7, "manual")] and not r.keys


def test_timer_started_sync_is_recorded_as_scheduled(monkeypatch, db):
    from grc.modules.connectors import sync_runner
    from grc.tasks import connectors as T
    queued = []
    monkeypatch.setattr(T.run_connector_sync, "delay", lambda *a, **kw: queued.append((a, kw)))
    T._send_scheduled("bank", 5)
    assert queued == [(("bank", 5), {"sync_type": "scheduled"})]
    # ...and run_inline_sync writes that type on the history row (manual stays the default)
    c = _conn(db, "a")
    monkeypatch.setattr(sync_runner, "build_adapter", lambda **kw: (_ for _ in ()).throw(RuntimeError("no creds")))
    sync_runner.run_inline_sync(c, db, None, sync_type="scheduled")
    sync_runner.run_inline_sync(c, db)
    assert [h.sync_type for h in db.query(SyncHistory).order_by(SyncHistory.id)] == ["scheduled", "manual"]


# ── API ──────────────────────────────────────────────────────────────────────

def _user(db, name, admin):
    u = GRCUser(username=name, email=f"{name}@bank.com", is_active=True)
    db.add(u)
    db.flush()
    if admin:
        role = db.query(Role).filter_by(name="Administrator").first() or Role(name="Administrator")
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=u.id, role_id=role.id, tenant_id=TID))
    db.commit()
    return u


def _req():
    return SimpleNamespace(state=SimpleNamespace(), client=None)


@pytest.fixture()
def api(db, monkeypatch):
    monkeypatch.setattr(R, "get_user_primary_tenant", lambda user, _db: TID)
    monkeypatch.setattr(R, "_get_connector", lambda cid, _db, user: _db.query(IntegrationConnection).get(cid))
    return SimpleNamespace(admin=_user(db, "admin", True), analyst=_user(db, "analyst", False))


def test_timer_api_admin_only_validated_and_audited(db, api):
    with pytest.raises(HTTPException) as e:
        R.put_auto_sync(R.AutoSyncBody(default=15), _req(), db, api.analyst)
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        R.put_auto_sync(R.AutoSyncBody(default=10), _req(), db, api.admin)
    assert e.value.status_code == 422
    out = R.put_auto_sync(R.AutoSyncBody(default=240, categories={"siem": 15}), _req(), db, api.admin)
    assert (out["default"], out["categories"]) == (240, {"siem": 15})
    got = R.get_auto_sync(db, api.analyst)
    assert (got["default"], got["categories"], got["can_edit"]) == (240, {"siem": 15}, False)
    assert db.query(AuditLog).filter_by(resource_type="connector_sync_timers").count() == 1


def test_connection_timer_override_admin_only_and_listed(db, api):
    c = _conn(db, "splunk-prod", last=datetime.utcnow() - timedelta(minutes=10))
    with pytest.raises(HTTPException) as e:
        R.update_connector(c.id, R.ConnectorUpdate(sync_interval_minutes=5), _req(), db, api.analyst)
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        R.update_connector(c.id, R.ConnectorUpdate(sync_interval_minutes=7), _req(), db, api.admin)
    assert e.value.status_code == 422
    row = R.update_connector(c.id, R.ConnectorUpdate(sync_interval_minutes=5), _req(), db, api.admin)["connection"]
    assert (row["effective_interval_minutes"], row["sync_interval_minutes"], row["interval_source"]) == (5, 5, "connection")
    assert row["next_sync_at"]
    # an unrelated edit by anyone keeps the timer; null clears it back to inherited
    R.update_connector(c.id, R.ConnectorUpdate(connection_name="splunk-main"), _req(), db, api.analyst)
    assert A.override(db.query(IntegrationConnection).get(c.id)) == 5
    row = R.update_connector(c.id, R.ConnectorUpdate(sync_interval_minutes=None), _req(), db, api.admin)["connection"]
    assert (row["effective_interval_minutes"], row["sync_interval_minutes"]) == (60, None)
    assert db.query(AuditLog).filter_by(resource_type="connector_sync_timer").count() == 2


def test_asset_page_connection_carries_auto_sync(db):
    c = _conn(db, "a", last=datetime(2026, 12, 12, 11, 15))
    c.last_sync_status = "success"
    db.commit()
    v = A.views(db, TID, [c])[c.id]
    assert v == {"interval_minutes": 60, "source": "default", "override_minutes": None,
                 "next_sync_at": "2026-12-12T12:15:00", "last_sync_at": "2026-12-12T11:15:00",
                 "last_status": "success", "last_ok": True}


def test_refused_optional_reads_are_named_as_a_missing_permission():
    from grc.modules.connectors.sync_runner import skipped_reads
    notes = {"software inventory": "not read: Client error '403 Forbidden' for url ...", "vulnerabilities": "12 rows",
             "certificates": "not read: 403", "browser extensions": "not read: timed out", "hardware": "empty: kept what the assets hold"}
    assert skipped_reads(notes) == ["Partly read: missing permission for software inventory, certificates",
                                    "browser extensions not read: timed out"]
    assert skipped_reads({"vulnerabilities": "3 rows"}) == []
