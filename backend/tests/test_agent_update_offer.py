"""Heartbeat update offer: agents older than the safe updater are never told to self-update.

5 Dec 2026: 1.3.2 agents read at most 1 MiB of the downloaded binary, swapped in the truncated file and crash-looped."""
import importlib

r = importlib.import_module("grc.routers.agents_router")


def test_old_agents_are_never_offered_an_update(monkeypatch):
    monkeypatch.setattr(r, "AGENT_VERSION", "1.4.0")
    for old in ("1.1.0", "1.3.2", "1.3.3"):
        assert r.offered_version(old) == old          # same as running = no self-update
    assert r.offered_version(None) == ""               # unknown version: the agent ignores an empty offer
    assert r.offered_version("1.3.4") == "1.4.0"       # safe updater gets the fleet version
    assert r.offered_version("1.10.0") == "1.4.0"      # numeric, not string, compare
