"""repair_cis_rules: the PG 4.1/5.1 rows go back to the repo seed, prose-path greps read the real config."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("repair", Path(__file__).resolve().parents[1] / "scripts" / "repair_cis_rules.py")
repair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repair)


def test_pg_rule_restored_from_seed_and_idempotent():
    broken = {"sql": "SELECT COUNT(*) FROM pg_catalog.pg_user WHERE usename = 'postgres' AND passwd IS NOT NULL;",
              "expect": {"kind": "row_count_zero"}, "_authored": "cis-pg18", "applicable_host_families": ["linux"],
              "_synth": "ai_synth+validated:FAIL"}
    runner, cd = repair.repair_pg("CIS_PostgreSQL_18_Benchmark_v1.0.0", "5.1", broken)
    assert runner == "linux_ssh" and "sql" not in cd and cd["command"].startswith("sh -c 'ps -eww")
    assert repair.repair_pg("CIS_PostgreSQL_18_Benchmark_v1.0.0", "5.1", cd) is None          # second run: no-op
    assert repair.repair_pg("CIS_PostgreSQL_18_Benchmark_v1.0.0", "1.3", broken)[0] == "linux_ssh"   # same AI-synth defect
    sql_rule = next(r for r, v in repair.AUTHORED.items() if v["runner_type"] == "postgres_sql")
    assert repair.repair_pg("CIS_PostgreSQL_18_Benchmark_v1.0.0", sql_rule, broken) is None   # authored SQL rules untouched
    assert repair.repair_pg("CIS_PostgreSQL_10_Benchmark_v1.0.0_ARCHIVE", "5.1", broken) is None


def test_prose_grep_reads_the_nginx_config():
    cd = {"command": "grep -E 'load_module' Evaluation:", "expect": {"kind": "stdout_contains", "value": "load_module"}}
    out = repair.repair_grep("CIS_NGINX_Benchmark_v3.0.0", cd)
    assert out["command"] == "nginx -T 2>/dev/null | grep -E 'load_module'" and out["expect"] == {"kind": "exit_zero"}
    assert repair.repair_grep("CIS_NGINX_Benchmark_v3.0.0", out) is None                       # idempotent
    assert repair.repair_grep("CIS_NGINX_Benchmark_v3.0.0", {"command": "grep -E 'x' /etc/nginx/nginx.conf"}) is None
    assert repair.repair_grep("CIS_Ubuntu_24.04", cd) is None                                  # other benchmarks untouched
    from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe
    assert _is_command_safe(out["command"])[0]
    ap = repair.repair_grep("CIS_Apache_HTTP_Server_2.4_Benchmark_V2.3.0", {"command": "grep -E 'dav_[[:print:]]+module' Note:"})
    assert ap["command"].endswith("| grep -E 'dav_[[:print:]]+module'") and _is_command_safe(ap["command"])[0]


def test_nginx_find_is_rooted_at_the_config_dir():
    """CIS NGINX 2.3.1 (prod #9298): `s//nginx.conf//` is a sed error, so find got no path and walked /."""
    broken = {"command": "find $(nginx -V 2>&1 | grep -- '--conf-path=' | sed 's/.*--conf-path=//;s//nginx.conf//')"
                         " -name '*' \\( -not -user root -o -not -group root \\) -exec ls -ld {} \\;",
              "expect": {"kind": "exit_zero", "value": "", "field": "", "expected": "0"}}
    out = repair.repair_conf_dir("CIS_NGINX_Benchmark_v3.0.0", broken)
    assert out["command"].startswith("find \"$(nginx -V 2>&1 | grep -o -- '--conf-path=[^ ]*'")
    assert "|| echo /etc/nginx)\" -name '*'" in out["command"] and "s//nginx.conf//" not in out["command"]
    assert out["expect"] == {"kind": "stdout_not_regex", "value": r"\S"}
    assert repair.repair_conf_dir("CIS_NGINX_Benchmark_v3.0.0", out) is None                  # idempotent
    assert repair.repair_grep("CIS_NGINX_Benchmark_v3.0.0", broken) is None                   # not a prose grep
    assert repair.repair_conf_dir("CIS_Ubuntu_24.04", broken) is None
    from grc.modules.compliance_plugins.runners.ssh_runner import _evaluate_ssh, _is_command_safe
    assert _is_command_safe(out["command"])[0]
    assert _evaluate_ssh("", 0, out["expect"])[0] and not _evaluate_ssh("drwxr-xr-x www /etc/nginx/x\n", 0, out["expect"])[0]
