"""AI network watch: the service list, the agent push (idempotent minutes, day buckets, dns/ip match, bad input), the
approved-services rule and its finding, the read view, retention, and the agentless parsers / scripts (same listing
formats as agent/ai_net.go). Synthetic data only; nothing leaves the process."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ai-net-usage")

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import ITAsset, Tenant, Vulnerability, VulnerabilityAssetLink
from grc.modules.ai_observability import keys as K, net_usage as NU, retention
from grc.modules.ai_observability.models import (AiObsMetricPoint, AiObsNetUsage, AiObsRuleHit, AiObsSession,
                                                 AiObsSource, AiObsTurn, AiObsPayload, AiObsSpan, AiObsEvalJob)
from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe as ssh_safe
from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe as ps_safe
from grc.modules.compliance_plugins.services import ai_net_agentless as A

from tests.ai_inventory_db import stub_pentest

TABLES = [Tenant, ITAsset, Vulnerability, VulnerabilityAssetLink, AiObsSource, AiObsSession, AiObsTurn, AiObsSpan,
          AiObsPayload, AiObsMetricPoint, AiObsRuleHit, AiObsEvalJob, AiObsNetUsage]


@pytest.fixture
def db(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _connect(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None

    @event.listens_for(eng, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    ITAsset.metadata.create_all(eng, tables=[m.__table__ for m in TABLES])
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    s.add(Tenant(id=1, name="Acme", slug="acme", primary_contact_email="a@acme.test", settings={}))
    s.add(ITAsset(id=7, tenant_id=1, name="pc7", host_name="pc7", asset_type="workstation", ip_address="10.0.0.7"))
    s.commit()
    stub_pentest(monkeypatch)
    yield s
    s.close()


def _now_minute():
    return NU.minute_of(datetime.utcnow().replace(second=0, microsecond=0))


def _push(db, rows, origin="agent"):
    return NU.store_push(db, 1, db.get(ITAsset, 7), {"rows": rows}, origin)


def _approve(db, approved, enabled=True):
    t = K.tenant_row(db)
    cur = K.settings_of(t)
    K.save_settings(t, {**cur, "rules": {**cur["rules"], "ai_service": {"enabled": enabled, "approved": approved}}})
    db.commit()


def test_service_list_matches_suffixes_and_feeds_the_agent():
    assert NU.service_of("chatgpt.com") == "openai"
    assert NU.service_of("API.OpenAI.com.") == "openai"
    assert NU.service_of("myres.openai.azure.com") == "azure-openai"
    assert NU.service_of("api.githubcopilot.com") == "github-copilot"
    assert NU.service_of("notclaude.ai") is None and NU.service_of("claude.ai.evil.example") is None
    spec = NU.agent_spec()
    assert spec["services"]["anthropic"] == NU.AI_SERVICES["anthropic"]["domains"]
    assert "api.openai.com" in spec["resolve"] and len(spec["resolve"]) == len(set(spec["resolve"]))
    for key, s in NU.AI_SERVICES.items():           # every resolve host belongs to its own service
        for n in s.get("resolve", []):
            assert NU.service_of(n) == key, n


def test_push_counts_each_minute_once_and_keeps_dns_match(db):
    m = _now_minute()
    rows = [{"user": "alice", "process": "chrome", "path": r"C:\chrome.exe", "service": "openai", "match": "ip",
             "samples": [[m - 2, 3], [m - 1, 1]]},
            {"user": "alice", "process": "chrome", "service": "anthropic", "match": "dns", "samples": [[m - 1, 2]]}]
    assert _push(db, rows)["minutes"] == 3
    again = _push(db, rows)                       # a resent push (lost reply): nothing counted twice
    assert again["minutes"] == 0
    _push(db, [{**rows[0], "match": "dns", "samples": [[m - 1, 9], [m, 2]]}])
    r = db.query(AiObsNetUsage).filter_by(service="openai").all()
    assert sum(x.minutes for x in r) == 3 and sum(x.connections for x in r) == 6
    assert any(x.match == "dns" for x in r) and r[-1].process_path == r"C:\chrome.exe" and r[0].origin == "agent"


def test_push_drops_bad_rows(db):
    m = _now_minute()
    out = _push(db, [{"service": "not-a-service", "samples": [[m, 1]]},
                     {"service": "openai", "samples": [[m - 10 * 24 * 60, 1], ["x", 1], [m, -1], [True, 1]]},
                     {"service": "openai", "samples": "nope"}, "junk"])
    assert out == {"rows": 0, "minutes": 0, "rule_hits": 0}
    assert NU.store_push(db, 1, db.get(ITAsset, 7), ["not", "a", "dict"])["rows"] == 0


def test_days_split_and_view_filters_by_range(db):
    day = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    m = NU.minute_of(day)
    _push(db, [{"user": "bob", "process": "ChatGPT", "service": "openai", "match": "dns", "samples": [[m - 1, 1], [m, 1]]}])
    assert db.query(AiObsNetUsage).count() == 2                  # yesterday's and today's bucket
    v = NU.usage(db, 1, 7, day, None)
    assert v["has_data"] and v["total_rows"] == 1 and v["rows"][0]["minutes"] == 1
    assert v["rows"][0]["host_name"] == "pc7" and v["rows"][0]["service_name"].startswith("OpenAI")
    assert v["services"][0]["users"] == 1 and v["services"][0]["programs"] == 1
    whole = NU.usage(db, 1, None, day - timedelta(days=1), None)  # every host
    assert whole["rows"][0]["minutes"] == 2
    assert NU.usage(db, 1, 999, None, None)["has_data"] is False


def test_unapproved_service_rule_raises_one_finding_per_day(db):
    m = _now_minute()
    row = {"user": "alice", "process": "chrome", "service": "deepseek", "match": "dns", "samples": [[m, 1]]}
    assert _push(db, [row])["rule_hits"] == 0                     # empty approved list: the rule is off
    _approve(db, ["openai", "anthropic", "bogus"])
    assert K.settings_of(K.tenant_row(db))["rules"]["ai_service"]["approved"] == ["openai", "anthropic"]
    out = _push(db, [{**row, "samples": [[m + 1, 1]]}, {**row, "service": "openai", "samples": [[m + 1, 1]]}])
    assert out["rule_hits"] == 1
    h = db.query(AiObsRuleHit).one()
    assert h.rule == "ai_service" and h.subject == "DeepSeek" and "chrome (alice)" in h.detail and h.vuln_id
    assert db.query(AiObsSource).one().host_asset_id == 7
    assert _push(db, [{**row, "samples": [[m + 2, 1]]}])["rule_hits"] == 0   # once per host and service per day
    _approve(db, ["openai"], enabled=False)
    assert _push(db, [{**row, "user": "carol", "samples": [[m + 3, 1]]}])["rule_hits"] == 0


def test_settings_keep_the_rule_default_and_retention_purges(db):
    assert K.default_rules()["ai_service"] == {"enabled": True, "approved": []}
    m = _now_minute()
    _push(db, [{"service": "openai", "samples": [[m, 1]]}])
    out = retention.purge(db, 1, now=datetime.utcnow() + timedelta(days=91))
    assert out["net_rows_deleted"] == 1 and db.query(AiObsNetUsage).count() == 0


# ─── agentless ───────────────────────────────────────────────────────────────

NETSTAT = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1452
  TCP    10.0.0.5:50422         104.18.32.47:443       ESTABLISHED     6120
  TCP    10.0.0.5:50430         160.79.104.10:443      HERGESTELLT     7001
  TCP    10.0.0.5:50431         160.79.104.10:443      TIME_WAIT       0
  TCP    127.0.0.1:5939         127.0.0.1:50000        ESTABLISHED     88
  TCP    [2001:db8::5]:50500    [2606:4700::6810:84e5]:443  ESTABLISHED  6120
"""
IPCONFIG = ("\r\nWindows IP Configuration\r\n\r\n    chatgpt.com\r\n    ----------------------------------------\r\n"
            "    Record Name . . . . . : chatgpt.com\r\n    A (Host) Record . . . : 104.18.32.47\r\n\r\n"
            "    Record Name . . . . . : chatgpt.com\r\n    A (Host) Record . . . : 104.18.33.47\r\n\r\n"
            "    api.anthropic.com\r\n    ----------------------------------------\r\n"
            "    Eintragsname . . . . : api.anthropic.com\r\n    CNAME-Eintrag  . . . : x.cdn.cloudflare.net\r\n"
            "    AAAA-Eintrag . . . . : 2607:6bc0::10\r\n    A-Eintrag  . . . . . : 160.79.104.10\r\n\r\n"
            "    shared.example\r\n    ----------------------------------------\r\n"
            "    Record Name . . . . . : shared.example\r\n    A (Host) Record . . . : 104.18.33.47\r\n")
SS = """Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
0      0      10.0.0.7:41234      104.18.32.47:443  users:(("chrome",pid=2211,fd=31),("chrome",pid=2212,fd=9))
0      0      10.0.0.7:41236      [::ffff:160.79.104.10]:443 users:(("node",pid=900,fd=22))
0      0      127.0.0.1:5432      127.0.0.1:41000   users:(("postgres",pid=12,fd=5))
"""
LSOF = """COMMAND            PID  USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
ChatGPT            501  alice  23u  IPv4 0x1234567890abcdef      0t0  TCP 10.0.0.8:50111->104.18.32.47:443 (ESTABLISHED)
rapportd           300  alice  5u   IPv4 0x3234567890abcdef      0t0  TCP 127.0.0.1:49152->127.0.0.1:49153 (ESTABLISHED)
"""


def test_agentless_parsers_mirror_the_agent():
    assert A.parse_netstat(NETSTAT) == [{"ip": "104.18.32.47", "pid": 6120, "proc": "", "user": ""},
                                        {"ip": "160.79.104.10", "pid": 7001, "proc": "", "user": ""},
                                        {"ip": "2606:4700::6810:84e5", "pid": 6120, "proc": "", "user": ""}]
    blocks = A.parse_ipconfig(IPCONFIG)
    assert [b[0][0] for b in blocks] == ["chatgpt.com", "api.anthropic.com", "shared.example"]
    assert A.classify(blocks, "dns") == {"104.18.32.47": ("openai", "dns"), "104.18.33.47": ("openai", "ip"),
                                         "2607:6bc0::10": ("anthropic", "dns"), "160.79.104.10": ("anthropic", "dns")}
    assert A.parse_ss(SS) == [{"ip": "104.18.32.47", "pid": 2211, "proc": "chrome", "user": ""},
                              {"ip": "160.79.104.10", "pid": 900, "proc": "node", "user": ""}]
    assert A.parse_lsof(LSOF) == [{"ip": "104.18.32.47", "pid": 501, "proc": "ChatGPT", "user": "alice"}]


def test_agentless_sample_windows_and_linux():
    m = 29_000_000
    win = (f"@netstat\n{NETSTAT}\n@dns\n{IPCONFIG}\n@procs\n6120|chrome|CORP\\alice|C:\\chrome.exe\n"
           "7001|claude|CORP\\bob|C:\\claude.exe\n")
    rows = sorted(A.sample(win, True, m, {"104.18.32.47": ("openai", "ip")}), key=lambda r: r["service"])
    assert rows == [{"user": "bob", "process": "claude", "path": "C:\\claude.exe", "service": "anthropic", "match": "dns",
                     "samples": [[m, 1]]},
                    {"user": "alice", "process": "chrome", "path": "C:\\chrome.exe", "service": "openai", "match": "dns",
                     "samples": [[m, 1]]}]
    lin = f"@conns\n{SS}\n@procs\n 2211 alice\n  900 svc\n"
    rows = A.sample(lin, False, m, {"104.18.32.47": ("openai", "ip"), "160.79.104.10": ("anthropic", "ip")})
    assert sorted((r["user"], r["process"], r["service"], r["match"]) for r in rows) == [
        ("alice", "chrome", "openai", "ip"), ("svc", "node", "anthropic", "ip")]
    lin_exe = lin + "@exes\n2211|/opt/google/chrome/chrome\n"      # Linux: the program path, as the agent gives it
    assert {r["process"]: r["path"] for r in A.sample(lin_exe, False, m, {"104.18.32.47": ("openai", "ip")})} == {
        "chrome": "/opt/google/chrome/chrome"}
    mac = f"@conns\n{LSOF}\n@procs\n"
    assert A.sample(mac, False, m, {"104.18.32.47": ("openai", "ip")})[0]["user"] == "alice"


def test_agentless_linux_uses_the_hosts_own_lookups_like_the_agent():
    m = 29_000_000
    lin = f"@conns\n{SS}\n@procs\n 2211 alice\n  900 svc\n@resolve\napi.openai.com 104.18.32.47\n"
    server = {"104.18.32.47": ("openai", "ip"), "160.79.104.10": ("anthropic", "ip")}
    # the host resolved the names itself: only its own addresses count (the server's 160.79.104.10 is not the host's)
    assert [(r["process"], r["service"]) for r in A.sample(lin, False, m, server)] == [("chrome", "openai")]
    # no getent on the host (an empty @resolve): the server's lookups stand in
    assert len(A.sample(lin.split("@resolve")[0], False, m, server)) == 2
    sh = A.unix_script(["api.openai.com", "bad name;rm -rf /", "claude.ai"])
    assert ssh_safe(sh) == (True, "") and "getent ahosts" in sh and "rm -rf" not in sh and "claude.ai" in sh


def test_agentless_scripts_pass_the_read_only_filters():
    assert ps_safe(A.WIN_SCRIPT) == (True, "")
    assert ssh_safe(A.UNIX_SCRIPT) == (True, "")
    assert len(A.WIN_SCRIPT) < 2200                               # the WinRM command-line budget
