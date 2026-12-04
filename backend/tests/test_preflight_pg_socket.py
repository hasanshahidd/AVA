"""A PostgreSQL Unix-socket login (peer auth) needs no password and no TCP probe; a TCP host still does."""
from grc.modules.compliance_plugins.services import preflight


def test_socket_host_skips_password_and_tcp_probe(monkeypatch):
    monkeypatch.setattr(preflight, "_tcp_open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("probed TCP")))
    r = preflight._preflight_postgres({"postgres_host": "/nonexistent-socket-dir", "postgres_username": "root"})
    assert r.code not in ("config_error", "network_unreachable") and not r.ok   # got to the real connect attempt


def test_tcp_host_still_needs_a_password():
    r = preflight._preflight_postgres({"postgres_host": "db.example", "postgres_username": "u"})
    assert not r.ok and r.code == "config_error"
