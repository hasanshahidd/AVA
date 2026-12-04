"""Repair known-broken CIS rule rows in a tenant DB. Idempotent; touches only the rule rows below and the
PostgreSQL benchmark mappings; never deletes or rewrites run (results) history.

1. PostgreSQL (CIS PG 13-18, authored "cis-pg18"): an AI pass bolted a `sql` onto authored Linux shell checks
   and switched the rows to postgres_sql, so they "pass"/"fail" on unrelated queries (4.1 / 5.1 COUNT(*) on
   pg_user with an expect-zero, 1.3 "systemd unit enabled" from a rowcount, ...). The repo seed
   (seed_cis_pg18.AUTHORED) is the truth: restore its runner and check.
2. NGINX / Apache httpd rules whose PDF-ingest grep took audit prose as the file ("grep -E 'load_module'
   Evaluation:"): grep the server's real configuration instead, and pass when grep finds the pattern.
3. PostgreSQL 17 / 18 software keys map to their CIS benchmarks (inserted only when missing).
4. NGINX rules whose config-dir lookup lost its path in ingest (`sed '...;s//nginx.conf//'` is a sed error, so
   `find` got no directory and walked / from the agent's cwd): look the directory up from `nginx -V`'s
   --conf-path (fallback /etc/nginx), and pass only when find lists nothing (exit_zero passed every host).

usage: python scripts/repair_cis_rules.py --tenant ava [--dry-run]
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND / ".env")   # the grc package needs its settings at import time

from grc.modules.compliance_plugins.seed_cis_pg18 import AUTH_TAG, AUTHORED, merge_windows_variant  # noqa: E402

PG_BENCH = re.compile(r"^CIS_PostgreSQL_1[3-8]_")
# the config each server can dump, so a "pattern in its configuration" check reads the real thing
CONFIG_SOURCE = {
    "CIS_NGINX_": "nginx -T 2>/dev/null",
    "CIS_Apache_HTTP_Server_": "cat /etc/apache2/apache2.conf /etc/apache2/*/*.conf /etc/httpd/conf/httpd.conf /etc/httpd/conf.d/*.conf 2>/dev/null",
    "CIS_APACHE_HTTP_SERVER_": "cat /etc/apache2/apache2.conf /etc/apache2/*/*.conf /etc/httpd/conf/httpd.conf /etc/httpd/conf.d/*.conf 2>/dev/null",
}
PROSE_GREP = re.compile(r"^grep -E ('(?:[^']*)') (\S+)$")
PG_MAPPINGS = {"postgresql-17": "CIS_PostgreSQL_17_Benchmark_v1.0.0", "postgresql-18": "CIS_PostgreSQL_18_Benchmark_v1.0.0"}


def repair_pg(benchmark: str, rule_id: str, cd: Dict[str, Any]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(runner_type, check_definition) from the repo seed, or None when the row is already right / not ours."""
    src = AUTHORED.get(rule_id)
    if not PG_BENCH.match(benchmark or "") or src is None or src["runner_type"] != "linux_ssh":
        return None
    if cd.get("_authored") != AUTH_TAG or "sql" not in cd or "_synth" not in cd:
        return None
    return src["runner_type"], merge_windows_variant(rule_id, copy.deepcopy(src["check_definition"]))


def repair_grep(benchmark: str, cd: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The check rewritten to grep the server's configuration, or None when it does not have the prose-path bug."""
    source = next((cmd for prefix, cmd in CONFIG_SOURCE.items() if (benchmark or "").startswith(prefix)), None)
    m = PROSE_GREP.match(str(cd.get("command") or ""))
    if not source or not m or m.group(2).startswith("/"):
        return None
    pattern = m.group(1)
    out = dict(cd)
    out.update({
        "command": f"{source} | grep -E {pattern}",
        "expect": {"kind": "exit_zero"},   # grep exits 0 when the configuration has the pattern
        "pass_message": "Found in the server's configuration.",
        "fail_message": "Not found in the server's configuration.",
        "_repaired": "prose-path grep -> configuration grep (repair_cis_rules)",
    })
    return out


BROKEN_CONF_DIR = re.compile(r"\$\([^()]*s//nginx\.conf//[^()]*\)")
NGINX_CONF_DIR = ("\"$(nginx -V 2>&1 | grep -o -- '--conf-path=[^ ]*' | sed 's/^--conf-path=//;s#/[^/]*$##'"
                  " | grep . || echo /etc/nginx)\"")


def repair_conf_dir(benchmark: str, cd: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The check with its nginx config-dir lookup fixed, or None when it does not have the `s//nginx.conf//` bug."""
    cmd = str(cd.get("command") or "")
    if not (benchmark or "").startswith("CIS_NGINX_") or not BROKEN_CONF_DIR.search(cmd):
        return None
    out = dict(cd)
    out["command"] = BROKEN_CONF_DIR.sub(lambda _: NGINX_CONF_DIR, cmd)
    if cmd.startswith("find ") and (cd.get("expect") or {}).get("kind") == "exit_zero":
        out["expect"] = {"kind": "stdout_not_regex", "value": r"\S"}   # find lists offenders; none = compliant
    out["_repaired"] = "nginx conf-dir lookup (repair_cis_rules)"
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenant", required=True, help="tenant slug (TENANT_DB_URL_TEMPLATE {slug})")
    ap.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    args = ap.parse_args()
    import psycopg2
    from psycopg2.extras import Json
    dsn = os.environ["TENANT_DB_URL_TEMPLATE"].replace("{slug}", args.tenant).replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn)
    cur = conn.cursor()
    changed = 0
    cur.execute("SELECT id, benchmark, rule_id, runner_type, check_definition FROM grc_compliance_plugins "
                "WHERE (benchmark ~ '^CIS_PostgreSQL_1[3-8]_' AND check_definition::text LIKE '%%cis-pg18%%') "
                "OR (runner_type = 'linux_ssh' AND (benchmark LIKE 'CIS_NGINX_%%' OR benchmark ILIKE 'CIS_Apache_HTTP_Server_%%')) "
                "ORDER BY benchmark, id")
    for pid, bench, rid, runner, cd in cur.fetchall():
        cd = cd if isinstance(cd, dict) else json.loads(cd or "{}")
        pg = repair_pg(bench, rid, cd)
        new_runner, new_cd = pg if pg else (runner, repair_grep(bench, cd) or repair_conf_dir(bench, cd))
        if new_cd is None:
            continue
        changed += 1
        print(f"{'WOULD FIX' if args.dry_run else 'FIXED'} #{pid} {bench} {rid}: {runner} {str(cd.get('sql') or cd.get('command'))[:70]!r}"
              f" -> {new_runner} {str(new_cd.get('command'))[:70]!r}")
        if not args.dry_run:
            cur.execute("UPDATE grc_compliance_plugins SET runner_type = %s, check_definition = %s, "
                        "auto_generated_check = false, updated_at = now() WHERE id = %s", (new_runner, Json(new_cd), pid))
    for pattern, bench in PG_MAPPINGS.items():
        cur.execute("SELECT 1 FROM grc_compliance_plugins WHERE benchmark = %s LIMIT 1", (bench,))
        if cur.fetchone() is None:
            print(f"SKIP mapping {pattern}: benchmark {bench} is not in this library")
            continue
        cur.execute("SELECT id, benchmark_name, is_active FROM grc_benchmark_os_mappings WHERE os_pattern = %s AND tenant_id IS NULL", (pattern,))
        row = cur.fetchone()
        if row and row[1] == bench and row[2]:
            continue
        changed += 1
        print(f"{'WOULD MAP' if args.dry_run else 'MAPPED'} {pattern} -> {bench} (was {row[1:] if row else 'missing'})")
        if not args.dry_run:
            if row:
                cur.execute("UPDATE grc_benchmark_os_mappings SET benchmark_name = %s, is_active = true, updated_at = now() WHERE id = %s",
                            (bench, row[0]))
            else:
                cur.execute("INSERT INTO grc_benchmark_os_mappings (tenant_id, os_pattern, benchmark_name, notes, is_active, priority, "
                            "created_at, updated_at) VALUES (NULL, %s, %s, 'repair_cis_rules', true, 60, now(), now())", (pattern, bench))
    if args.dry_run:
        conn.rollback()
    else:
        conn.commit()
    print(f"{changed} change(s){' (dry run, nothing written)' if args.dry_run else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
