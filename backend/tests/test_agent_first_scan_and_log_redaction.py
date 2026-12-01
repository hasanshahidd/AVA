"""Agent auto-CIS on the first report logs every outcome (never silent), and agent tokens never reach a log line."""
import logging
import os
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "test-agent-first-scan")

from grc.routers import agents_router as ar  # noqa: E402
from grc.services import log_redact  # noqa: E402
import grc.modules.compliance_plugins.router as cr  # noqa: E402


class _Q:
    def __init__(self, first):
        self._first = first

    def filter(self, *a, **k):
        return self

    def order_by(self, *a, **k):
        return self

    def first(self):
        return self._first


class _DB:
    def __init__(self, asset, prior=None, actor=SimpleNamespace(id=1)):
        self.asset, self.prior, self.actor, self.n = asset, prior, actor, 0

    def get(self, model, _id):
        return self.asset

    def query(self, *cols):
        self.n += 1
        return _Q(self.prior if self.n == 1 else self.actor)


def _patch(monkeypatch, runs=None, boom=False, locked=False):
    calls = {}

    def scan(db, t, a, actor, **kw):
        calls["scan"] = a
        if boom:
            raise RuntimeError("db went away")
        return {"runs": runs or [], "hint": None if runs else "nothing runnable"}
    monkeypatch.setattr(cr, "_do_scan_all", scan)
    monkeypatch.setattr(cr, "_scan_lock_acquire", lambda t, a: not locked)
    monkeypatch.setattr(cr, "_scan_lock_release", lambda t, a: calls.setdefault("released", True))
    return calls


def test_first_scan_queues_and_logs(monkeypatch, caplog):
    calls = _patch(monkeypatch, runs=[1, 2, 3])
    with caplog.at_level(logging.INFO, logger=ar.__name__):
        assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized="postgresql-18")), 1, 7) == "queued:3"
    assert calls["scan"] == 7 and calls["released"]
    assert "first scan queued 3 rule(s)" in caplog.text


def test_every_skip_and_failure_is_logged(monkeypatch, caplog):
    _patch(monkeypatch)
    with caplog.at_level(logging.INFO, logger=ar.__name__):
        assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized=None)), 1, 7) == "no_benchmark_key"
        assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized="x"), prior=(5,)), 1, 7) == "already_scanned"
        assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized="x"), actor=None), 1, 7) == "no_actor"
        assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized="x")), 1, 7) == "queued:0"
    assert "no benchmark key" in caplog.text and "already scanned" in caplog.text
    assert "no active user" in caplog.text and "queued nothing (nothing runnable)" in caplog.text
    _patch(monkeypatch, locked=True)
    assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized="x")), 1, 7) == "locked"
    calls = _patch(monkeypatch, boom=True)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=ar.__name__):
        assert ar._first_cis_scan(_DB(SimpleNamespace(os_normalized="x")), 1, 7) == "error"
    assert "failed (non-fatal)" in caplog.text and "db went away" in caplog.text and calls["released"]


def test_tokens_are_masked_in_every_log_line(caplog):
    log_redact.install()
    tok = "enr_" + "Ab1-_" * 8
    api = "aak_" + "Zz9" * 10
    with caplog.at_level(logging.INFO):
        logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET",
                                                  f"/agents/software-agents/installer/postgresql/windows/{tok}?tenant_slug=ava", "1.1", 200)
        logging.getLogger("grc.anything").warning("report with Bearer %s and %s", api, tok)
    assert tok not in caplog.text and api not in caplog.text
    assert "/windows/enr_***?tenant_slug=ava" in caplog.text and "Bearer aak_***" in caplog.text
    assert log_redact.redact("no token here") == "no token here"


def test_uvicorn_access_formatter_still_formats_a_redacted_record():
    """The access log keeps working: its formatter reads record.args positionally, so redaction must not flatten them."""
    import io
    from uvicorn.logging import AccessFormatter
    log_redact.install()
    out = io.StringIO()
    h = logging.StreamHandler(out)
    h.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
    lg = logging.getLogger("uvicorn.access.test")
    lg.addHandler(h)
    lg.propagate = False
    lg.setLevel(logging.INFO)
    tok = "enr_" + "Qw3_-" * 8
    lg.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5", "GET", f"/agents/installer/windows/{tok}?tenant_slug=ava", "1.1", 200)
    text = out.getvalue()
    assert "GET /agents/installer/windows/enr_***?tenant_slug=ava HTTP/1.1" in text and tok not in text


def test_a_new_agent_scans_once_even_after_an_earlier_agentless_scan_and_says_why_not(monkeypatch):
    """Tracked agentless (runs exist), then given its agent: the agent's CIS still starts, once per agent, and the
    outcome (or the reason it could not start) is kept on the asset."""
    calls = _patch(monkeypatch, runs=[1, 2])
    asset = SimpleNamespace(os_normalized="postgresql-18", platform_properties={})
    db = _DB(asset, prior=SimpleNamespace(id=99))       # a run from the agentless path already exists
    db.commit = lambda: None
    db.n = 1                                           # the prior-run query is skipped for an agent: next query = actor
    assert ar._first_cis_scan(db, 1, 7, agent_id=55) == "queued:2" and calls["scan"] == 7
    assert asset.platform_properties["agent_first_scan"]["rules"] == 2
    assert ar._first_cis_scan(db, 1, 7, agent_id=55) == "already_scanned"
    nokey = SimpleNamespace(os_normalized=None, platform_properties={})
    d2 = _DB(nokey)
    d2.commit = lambda: None
    assert ar._first_cis_scan(d2, 1, 8, agent_id=56) == "no_benchmark_key"
    assert "does not know its version" in nokey.platform_properties["agent_first_scan"]["reason"]
