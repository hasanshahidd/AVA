"""AI workflow events (F11): ai.tool_detected, ai.runtime_exposed, ai.model_added, recorded by ingest without
committing, deduplicated across re-ingests."""
from datetime import datetime, timedelta

import pytest

from grc.modules.ai_inventory.service import ingest_ai_items
from grc.modules.workflows.models import WfEvent
from tests.ai_inventory_db import collect, host, make_db, stub_pentest

T0 = datetime(2026, 12, 7, 10, 0, 0)
EXPOSED = {"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}], "models": [{"name": "llama3:8b"}],
           "user": "alice"}
LOOPBACK = {**EXPOSED, "listen": [{"port": 11434, "bind": "127.0.0.1"}]}
AI_EVENTS = ("ai.tool_detected", "ai.runtime_exposed", "ai.model_added")


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def _events(db):
    return [(e.name, e.dedupe_key, e.payload) for e in
            db.query(WfEvent).filter(WfEvent.name.in_(AI_EVENTS)).order_by(WfEvent.id).all()]


def _at(n):
    return T0 + timedelta(hours=n)


def test_first_sighting_fires_each_event_once(db):
    a = host(db)
    collect(db, a, [EXPOSED], now=_at(0))
    ev = _events(db)
    assert [(n, k) for n, k, _ in ev] == [
        ("ai.tool_detected", f"{a.id}:ollama"),
        ("ai.runtime_exposed", f"{a.id}:ollama:exposed:{_at(0).isoformat()}")]   # models seen at first sighting: no model_added
    p = ev[0][2]
    assert p == {"host_asset_id": a.id, "host_name": "ws01", "key": "ollama", "name": "Ollama", "category":
                 "local_model_server", "version": None, "exposed": True, "port": 11434, "users": ["alice"]}
    # re-ingesting the same state adds nothing
    collect(db, a, [EXPOSED], now=_at(1))
    collect(db, a, [EXPOSED], now=_at(2))
    assert len(_events(db)) == 2


def test_runtime_exposed_fires_again_only_for_a_new_exposure_episode(db):
    a = host(db)
    collect(db, a, [LOOPBACK], now=_at(0))
    assert [n for n, _, _ in _events(db)] == ["ai.tool_detected"]
    collect(db, a, [EXPOSED], now=_at(1))                       # false -> true
    collect(db, a, [EXPOSED], now=_at(2))                       # still exposed: nothing
    collect(db, a, [LOOPBACK], now=_at(3))                      # closed again
    collect(db, a, [EXPOSED], now=_at(4))                       # new episode
    exp = [(k, p["port"]) for n, k, p in _events(db) if n == "ai.runtime_exposed"]
    assert exp == [(f"{a.id}:ollama:exposed:{_at(1).isoformat()}", 11434),
                   (f"{a.id}:ollama:exposed:{_at(4).isoformat()}", 11434)]


def test_model_added_names_only_the_new_model(db):
    a = host(db)
    collect(db, a, [LOOPBACK], now=_at(0))
    collect(db, a, [{**LOOPBACK, "models": [{"name": "llama3:8b"}, {"name": "qwen2.5:7b", "size_bytes": 4}]}],
            now=_at(1))
    added = [p["model"] for n, _, p in _events(db) if n == "ai.model_added"]
    assert added == ["qwen2.5:7b"]                               # llama3 was there at first sighting
    # a model that leaves and comes back is not "new" again
    collect(db, a, [LOOPBACK], now=_at(2))
    collect(db, a, [{**LOOPBACK, "models": [{"name": "llama3:8b"}, {"name": "qwen2.5:7b"}]}], now=_at(3))
    assert len([1 for n, _, _ in _events(db) if n == "ai.model_added"]) == 1


def test_events_are_per_host_and_hold_no_config_values(db):
    a, b = host(db), host(db, name="ws02", host_name="ws02", ip_address="10.0.0.6")
    mcp = {"key": "claude", "mcp_servers": [{"name": "fs", "command": "npx", "args": ["--token", "s3cr3t"],
                                             "env": {"API_KEY": "s3cr3t"}}]}
    collect(db, a, [mcp], now=_at(0))
    collect(db, b, [mcp], now=_at(0))
    ev = _events(db)
    assert [k for _, k, _ in ev] == [f"{a.id}:claude", f"{b.id}:claude"]
    assert "s3cr3t" not in repr(ev) and "mcp_servers" not in ev[0][2]


def test_events_ride_the_callers_transaction(db):
    a = host(db)
    with pytest.raises(RuntimeError):
        with db.begin_nested():
            ingest_ai_items(db, a, [EXPOSED], "agent", now=_at(0))
            assert len(_events(db)) == 2                        # recorded, not committed
            raise RuntimeError("caller's batch failed")
    db.commit()
    assert _events(db) == []                                    # rolled back with the caller's savepoint
    collect(db, a, [EXPOSED], now=_at(1))
    assert len(_events(db)) == 2                                # and fire when the collection really lands


def test_missing_outbox_never_breaks_ingest(db):
    a = host(db)
    WfEvent.__table__.drop(db.get_bind())
    out = collect(db, a, [EXPOSED], now=_at(0))
    assert out["ids"] == [f"{a.id}:ollama"] and a.platform_properties["ai_items"][0]["exposed"] is True
