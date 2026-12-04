"""Remediation actions (guard rails) and alert channels (email / Slack / Teams / webhook / in-app)."""
from types import SimpleNamespace

import pytest

from grc.modules.db_health import actions, alerts
from tests.pg_scratch import scratch_session


class FakePg:
    def __init__(self):
        self.sql = []

    def set_session(self, **kw):
        pass

    def cursor(self):
        outer = self

        class C:
            def execute(self, sql, params=None):
                outer.sql.append((sql, params))

            def fetchone(self):
                return (True,)
        return C()

    def close(self):
        pass


def _conn(enabled=True, name="Prod PG", itype="postgres_sql"):
    return SimpleNamespace(id=1, tenant_id=1, connection_name=name, integration_type=itype, console_url="db.invalid",
                           provider_config={"db_health": {"actions_enabled": enabled}})


def test_action_guard_rails(monkeypatch):
    from grc.modules.db_health import service
    fake = FakePg()
    monkeypatch.setitem(service.ENGINES, "postgres_sql", SimpleNamespace(connect=lambda c: fake))
    monkeypatch.setattr("grc.modules.compliance_plugins.services.credentials.resolve_credentials_for_connection", lambda c: {})
    db = SimpleNamespace(commit=lambda: None)
    with pytest.raises(ValueError, match="switched off"):
        actions.perform(db, _conn(enabled=False), "cancel_query", "42", "Prod PG", "a@b")
    with pytest.raises(ValueError, match="confirm"):
        actions.perform(db, _conn(), "cancel_query", "42", "prod pg", "a@b")
    with pytest.raises(ValueError, match="not available"):
        actions.perform(db, _conn(), "drop_database", "42", "Prod PG", "a@b")
    with pytest.raises(ValueError, match="number"):
        actions.perform(db, _conn(), "cancel_query", "42; DROP TABLE x", "Prod PG", "a@b")
    c = _conn()
    entry = actions.perform(db, c, "cancel_query", "42", "Prod PG", "a@b")
    assert entry["ok"] and fake.sql == [("SELECT pg_cancel_backend(%s)", (42,))]
    assert c.provider_config["db_health"]["action_log"][0]["action"] == "cancel_query"


def test_oracle_and_mssql_targets_are_validated():
    with pytest.raises(ValueError):
        actions._oracle_kill(SimpleNamespace(raw=None), "1,2' ; drop")
    with pytest.raises(ValueError):
        actions._mssql_start_job(lambda *a: [], "job'; EXEC xp_cmdshell 'x")


def test_suggestions():
    check = {"key": "blocking", "detail": {"sessions": [{"pid": 77, "waiting_s": 400}]}}
    assert actions.suggest("postgres_sql", check) == [
        {"action": "cancel_query", "target": "77", "why": "the longest-waiting / longest-running session in the evidence"}]
    assert actions.suggest("postgres_sql", {"key": "connections", "detail": {}}) == []
    assert {a["action"] for a in actions.available("mssql_sql")} == {"kill_session", "start_job"}


def test_alert_channel_validation(monkeypatch):
    monkeypatch.setattr("grc.modules.db_health.netguard.check_host", lambda host, allow_private: None)
    ok = alerts.validate({"slack": "https://hooks.slack.com/services/T/B/x", "teams": "https://acme.webhook.office.com/x",
                          "in_app_user_ids": ["3", 2, 3], "on": "warn"})
    assert ok["slack"].startswith("https://hooks.slack.com") and ok["in_app_user_ids"] == [2, 3]
    for bad in ({"slack": "https://evil.example/x"}, {"teams": "https://evil.example/x"}, {"in_app_user_ids": ["x"]}):
        with pytest.raises(ValueError):
            alerts.validate(bad)


def test_alerts_go_to_every_channel(monkeypatch):
    from grc.models import GRCUser, Tenant
    from grc.models import WorkflowNotification
    posted = []
    monkeypatch.setattr(alerts, "_post", lambda url, payload: posted.append((url, payload)))
    import importlib
    monkeypatch.setattr(importlib.import_module("grc.routers.auth_router"), "get_user_tenants", lambda u, db: [1])
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        u = GRCUser(username="dba", email="dba@x.com", is_active=True)
        db.add(u)
        db.commit()
        conn = SimpleNamespace(id=5, tenant_id=1, connection_name="pg", integration_type="postgres_sql", console_url="db")
        run = SimpleNamespace(id=9, status="crit", error=None, results=[{"key": "connections", "label": "Connections", "status": "crit", "value": 95, "unit": "%"}])
        cfg = {"slack": "https://hooks.slack.com/x", "teams": "https://a.webhook.office.com/x", "webhook": "https://h.example/x",
               "in_app_user_ids": [u.id], "on": "crit"}
        assert alerts.notify_if_worse(db, conn, run, SimpleNamespace(status="ok"), cfg) == "alert"
        urls = [p[0] for p in posted]
        assert urls == ["https://h.example/x", "https://hooks.slack.com/x", "https://a.webhook.office.com/x"]
        assert "blocks" in posted[1][1] and posted[2][1]["attachments"][0]["contentType"].endswith("adaptive")
        n = db.query(WorkflowNotification).one()
        assert n.user_id == u.id and n.notification_type == "error" and n.message.endswith("Open: /db-health?conn=5")
