"""Per-tenant backup: ONE bank's database and the uploaded files ITS records point to, in one archive.

A bank's Administrator backs up only their own bank: never another bank's database, never the platform
catalogue, never a file that another bank's records (or nobody's) point to.

One archive = <BACKUP_DIR>/<tenant>/<id>.tar holding
  manifest.json          what is inside: sha256 of every member, and which database rows point at each file
  db/<database>.dump     pg_dump custom format (restore: backend/scripts/restore_platform_backup.py)
  files/<root>/<path>    the bank's uploaded files (<root> = folder relative to the repo root)
Each backup's progress and result sit beside it in <id>.json, so no database table is needed.
"""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[3]
REPO_DIR = BACKEND_DIR.parent
BACKUP_DIR = Path(os.environ.get("CAIVA_BACKUP_DIR") or REPO_DIR / "backups" / "tenants")
KEEP = max(2, int(os.environ.get("CAIVA_BACKUP_KEEP", "3")))   # never fewer than 2: one bad night can't leave none
DAILY_HOUR_UTC = int(os.environ.get("CAIVA_BACKUP_HOUR_UTC", "21"))   # 21:00 UTC = 02:00 in Pakistan
STALE_SECONDS = 3 * 3600          # a "running" backup older than this died with its worker
SPACE_MARGIN = 2 * 1024 ** 3      # keep 2 GB free on top of the backup's own size
DUMP_TIMEOUT = 45 * 60
LOCK = ".running.lock"

# Database columns that hold a stored file's path or key: used to say which record each file belongs to.
PATH_COLUMNS = ("file_path", "storage_key", "raw_file_path", "stored_path", "document_path",
                "evidence_path", "attachment_path", "file_url")
_SKIP_DIRS = {"venv", ".venv", "node_modules", "site-packages", ".git", "tests", "__pycache__"}
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


class BackupError(Exception):
    pass


class AlreadyRunning(BackupError):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ── what the data is: the app's areas, so a person picks "Help Desk" rather than 125 table names ──────
# First matching prefix wins (the activity log before audits, CIS before assets).
AREAS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("activity", "Activity & audit log", ("grc_audit_log", "grc_rich_audit", "grc_activity", "grc_login", "grc_notification", "grc_ldap_login")),
    ("cis", "CIS benchmarks, agents & compliance scans", ("grc_compliance", "grc_plugin", "grc_benchmark", "grc_agent", "grc_cis_")),
    ("assets", "IT assets, discovery & inventory", ("grc_it_", "grc_asset", "grc_discovery", "grc_license", "grc_normalized", "grc_criticality",
                                                 "grc_critical", "grc_db_", "grc_software", "grc_host", "grc_endpoint", "grc_sbp_asset",
                                                 "grc_os_versions", "grc_info_system_criticality", "grc_infra_asset_criticality",
                                                 "grc_scan_records", "grc_scanner_writeback")),
    ("vulns", "Vulnerabilities & advisories", ("grc_vuln", "grc_advisor", "grc_reachability", "grc_ctem", "grc_choke", "grc_cve", "grc_threat")),
    ("pentest", "Penetration testing", ("grc_pentest",)),
    ("risk", "Risk management & RCSA", ("grc_risk", "grc_rcsa", "grc_kri", "grc_metric", "grc_erm", "grc_loss", "grc_likelihood_impact")),
    ("controls", "Controls, frameworks & regulations", ("grc_control", "grc_framework", "grc_scf", "grc_internal", "grc_nca", "grc_regulat",
                                                        "grc_requirement", "grc_attestation", "grc_certification", "grc_common", "grc_obligation",
                                                        "grc_parsed_framework", "grc_uploaded_frameworks", "grc_clause", "grc_statement_control",
                                                        "grc_cwe_control")),
    ("policies", "Policies, documents & evidence", ("grc_policy", "grc_policies", "grc_document", "grc_doc", "grc_evidence", "grc_artifact",
                                                    "grc_curated_evidence", "grc_implementation_evidence", "grc_required_evidence")),
    ("audits", "Audits, assessments & issues", ("grc_audit", "grc_assessment", "grc_issue", "grc_finding", "grc_exception", "grc_action",
                                                "grc_outbound_exception")),
    ("helpdesk", "Help Desk & ITSM", ("grc_hd", "grc_itsm", "grc_incident", "grc_sla", "grc_ticket", "grc_escalation")),
    ("ai", "AI governance & AI usage", ("grc_ai", "ai_", "grc_llm", "grc_model")),
    ("vendors", "Third parties, vendors & contracts", ("grc_tpra", "grc_vendor", "grc_contract", "grc_third")),
    ("bcm", "Business continuity", ("grc_bcm", "grc_bia", "grc_bcp")),
    ("workflows", "Workflows & automation", ("grc_workflow", "wf_", "grc_automation", "grc_schedule")),
    ("network", "Network devices & configurations", ("grc_net",)),
    ("governance", "Governance, committees & meetings", ("grc_governance", "grc_committee", "grc_meeting", "grc_is_", "grc_board", "grc_oversight")),
    ("people", "Users, roles, teams & settings", ("grc_user", "grc_role", "grc_department", "grc_tenant", "grc_identity", "grc_access",
                                                  "grc_setting", "grc_integration", "grc_permission", "grc_api", "grc_session", "grc_org",
                                                  "grc_team", "grc_business_units", "grc_cloud_connectors", "grc_credential_profiles",
                                                  "grc_password_policies", "grc_ui_saved_views", "grc_report_definitions", "grc_scorecard",
                                                  "grc_sod_rules")),
)
OTHER_AREA = ("other", "Everything else")
AREA_LABELS = {k: label for k, label, _ in AREAS} | {OTHER_AREA[0]: OTHER_AREA[1]}


def area_of(table: str) -> str:
    for key, _label, prefixes in AREAS:
        if table.startswith(prefixes):
            return key
    return OTHER_AREA[0]


def _table_of(record: str) -> str:
    """'cyber_ava.grc_evidence.file_path#7' -> 'grc_evidence'."""
    parts = record.split(".")
    return parts[1] if len(parts) >= 3 else ""


def data_inventory(url: str) -> List[Dict[str, Any]]:
    """Every table of the bank's database with its area, approximate rows and size on disk."""
    eng = create_engine(url, poolclass=NullPool)
    try:
        with eng.connect() as c:
            rows = c.execute(text(
                "select c.relname, greatest(c.reltuples, 0)::bigint, pg_total_relation_size(c.oid) from pg_class c "
                "join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind in ('r', 'p') "
                "order by c.relname")).all()
    finally:
        eng.dispose()
    return [{"name": t, "area": area_of(t), "rows": int(r), "size": int(s)} for t, r, s in rows]


def _group(items: List[Dict[str, Any]], key: str, extra: Callable[[List[Dict[str, Any]]], Dict[str, Any]]) -> List[Dict[str, Any]]:
    by: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        by.setdefault(it[key], []).append(it)
    order = [k for k, _, _ in AREAS] + [OTHER_AREA[0]]
    return [{"key": k, "label": AREA_LABELS[k], **extra(by[k])} for k in order if k in by]


def tenant_dir(tenant: str) -> Path:
    """This bank's own backup folder; a slug that could climb out of BACKUP_DIR is refused."""
    if not _SLUG_RE.fullmatch(tenant or ""):
        raise BackupError("Bad tenant.")
    return BACKUP_DIR / tenant


# ── what gets backed up ─────────────────────────────────────────────────────

def upload_roots(bases: Optional[Iterable[Path]] = None) -> List[Path]:
    """Every folder uploads land in. Modules wrote their own relative paths, so on a server
    files sit under several "uploads" folders (relative to the backend folder, the process's
    working folder, or the grc package) plus the AI-risk evidence folder. Any folder named
    "uploads" up to three levels down is included, so a new module's folder is not missed."""
    bases = list(bases) if bases is not None else [BACKEND_DIR, Path.cwd()]
    found: List[Path] = []
    for base in bases:
        for pattern in ("uploads", "*/uploads", "*/*/uploads"):
            for p in base.glob(pattern):
                if p.is_dir() and not (set(p.relative_to(base).parts) & _SKIP_DIRS):
                    found.append(p)
        found.append(base / "evidence")
    for env in ("EVIDENCE_DIR", "HELPDESK_ATTACH_DIR"):
        if os.environ.get(env):
            found.append(Path(os.environ[env]))
    roots: List[Path] = []
    for p in sorted({p.resolve() for p in found if p.is_dir()}, key=lambda p: len(p.parts)):
        if not any(r == p or r in p.parents for r in roots):   # a folder inside another is already covered
            roots.append(p)
    return roots


def root_label(root: Path) -> str:
    """Where a root goes in the archive: its path under the repo, so a restore puts it back there."""
    try:
        return root.resolve().relative_to(REPO_DIR).as_posix()
    except ValueError:
        return "abs/" + root.resolve().as_posix().lstrip("/").replace(":", "")


def list_files(roots: Iterable[Path]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for root in roots:
        label = root_label(root)
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for name in filenames:
                p = Path(dirpath) / name
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(root).as_posix()
                out.append({"path": f"{label}/{rel}", "source": str(p), "size": p.stat().st_size})
    return out


def _tenants() -> List[Tuple[str, str]]:
    """(slug, name) of every active bank."""
    from ...db import MasterSession
    from ...models import Tenant

    master = MasterSession()
    try:
        rows = master.query(Tenant.slug, Tenant.name).filter(Tenant.is_active.is_(True)).order_by(Tenant.id).all()
    finally:
        master.close()
    return [(slug, name or slug) for slug, name in rows if slug]


def tenant_database(tenant: str) -> Tuple[str, str]:
    """(database name, connection URL) of this bank's own database."""
    from ...db import tenant_db_url
    url = tenant_db_url(tenant)
    return make_url(url).database, url


def other_databases(tenant: str) -> List[Tuple[str, str]]:
    """Every OTHER active bank's database: a file their records also name is never put in this bank's backup."""
    return [tenant_database(slug) for slug, _ in _tenants() if slug != tenant]


def tenant_files(tenant: str, files: List[Dict[str, Any]], own_refs: Dict[str, List[str]],
                 other_refs: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    """The uploaded files this bank's records point to, and no other bank's records do."""
    return [f for f in files if (n := os.path.basename(f["source"])) in own_refs and n not in other_refs]


def file_area(f: Dict[str, Any], own_refs: Dict[str, List[str]]) -> str:
    """The app area of the record a file belongs to (its first linking row)."""
    recs = own_refs.get(os.path.basename(f["source"])) or [""]
    return area_of(_table_of(recs[0]))


def backup_options(tenant: str) -> Dict[str, Any]:
    """Everything this bank can back up right now, in detail, for the "what to back up" picker:
    every area of the app with its tables (rows, size), and every uploaded file with the record it belongs to."""
    name, url = tenant_database(tenant)
    tables = data_inventory(url)
    own = file_references([(name, url)])
    files = tenant_files(tenant, list_files(upload_roots()), own, file_references(other_databases(tenant)))
    shown = [{"name": os.path.basename(f["source"]), "folder": f["path"].rsplit("/", 1)[0], "size": f["size"],
              "record": (own.get(os.path.basename(f["source"])) or [""])[0].split(".", 1)[-1],
              "area": file_area(f, own)} for f in files]
    return {
        "data": {"name": name, "size": _db_size(url), "tables": len(tables), "rows": sum(t["rows"] for t in tables),
                 "areas": _group(tables, "area", lambda ts: {
                     "count": len(ts), "rows": sum(t["rows"] for t in ts), "size": sum(t["size"] for t in ts),
                     "tables": sorted(({k: t[k] for k in ("name", "rows", "size")} for t in ts), key=lambda t: -t["size"])})},
        "files": {"count": len(files), "size": sum(f["size"] for f in files),
                  "areas": _group(shown, "area", lambda fs: {
                      "count": len(fs), "size": sum(f["size"] for f in fs),
                      "files": [{k: f[k] for k in ("name", "folder", "size", "record")} for f in fs]})},
    }


def _pg_dump(url: str, out_path: Path, exclude_data: Iterable[str] = ()) -> None:
    """The whole schema always; rows of every table except those in `exclude_data` (areas not chosen)."""
    exe = os.environ.get("CAIVA_PG_DUMP") or shutil.which("pg_dump")
    if not exe:
        raise BackupError("pg_dump is not installed on this server, so the data cannot be backed up.")
    u = make_url(url)
    cmd = [exe, "-Fc", "-f", str(out_path), "-h", u.host or "localhost", "-p", str(u.port or 5432),
           "-U", u.username or "postgres", "-d", u.database]
    cmd += [f'--exclude-table-data=public."{t}"' for t in exclude_data]
    env = {**os.environ, "PGPASSWORD": u.password or ""}   # not on the command line, where `ps` shows it
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=DUMP_TIMEOUT)
    if res.returncode != 0:
        logger.error("tenant backup: pg_dump of %s failed: %s", u.database, res.stderr)
        raise BackupError(f"pg_dump of {u.database} failed: {redact((res.stderr or '').strip()[-300:])}")


_SECRETISH = re.compile(r"(://)[^@\s/]+@|(password[=:]\s*)\S+|(at \")[^\"]+(\")", re.I)


def redact(text_: str) -> str:
    """Error text for the page: no credentials, and no server address."""
    return _SECRETISH.sub(lambda m: (m.group(1) or m.group(2) or m.group(3) or "") + "***" + (m.group(4) or "") + ("@" if m.group(1) else ""), text_)


def _db_size(url: str) -> int:
    eng = create_engine(url, poolclass=NullPool)
    try:
        with eng.connect() as c:
            return int(c.execute(text("select pg_database_size(current_database())")).scalar() or 0)
    finally:
        eng.dispose()


def file_references(dbs: List[Tuple[str, str]]) -> Dict[str, List[str]]:
    """file name -> ["<database>.<table>.<column>#<id>", ...] for every row whose path column names a file."""
    refs: Dict[str, List[str]] = {}
    for name, url in dbs:
        eng = create_engine(url, poolclass=NullPool)
        try:
            with eng.connect() as c:
                cols = c.execute(text(
                    "select table_name, column_name from information_schema.columns "
                    "where table_schema = 'public' and column_name = any(:cols) "
                    "and data_type in ('character varying', 'text')"), {"cols": list(PATH_COLUMNS)}).all()
                for table, col in cols:
                    has_id = c.execute(text(
                        "select 1 from information_schema.columns where table_schema='public' "
                        "and table_name=:t and column_name='id'"), {"t": table}).first() is not None
                    sel = f'select {"id, " if has_id else ""}"{col}" from "{table}" where "{col}" is not null limit 200000'
                    for row in c.execute(text(sel)):
                        rid, val = (row[0], row[1]) if has_id else (None, row[0])
                        base = os.path.basename(str(val).replace("\\", "/").rstrip("/"))
                        if base:
                            refs.setdefault(base, []).append(f"{name}.{table}.{col}" + (f"#{rid}" if rid is not None else ""))
        except Exception as exc:  # noqa: BLE001 — links are a convenience; never fail the backup over them
            logger.warning("tenant backup: could not read file links from %s: %s", name, exc)
        finally:
            eng.dispose()
    return refs


# ── status files ────────────────────────────────────────────────────────────

_ID_RE = re.compile(r"^caiva-backup-\d{8}T\d{6}Z-[0-9a-f]{4}$")


def _status_path(tenant: str, backup_id: str) -> Path:
    if not _ID_RE.fullmatch(backup_id or ""):
        raise BackupError("Bad backup id.")
    return tenant_dir(tenant) / f"{backup_id}.json"


def read_status(tenant: str, backup_id: str) -> Optional[Dict[str, Any]]:
    p = _status_path(tenant, backup_id)
    if not p.exists():
        return None
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return st if st.get("tenant") == tenant else None


def _private_dir(tenant: str) -> Path:
    """This bank's backup folder, readable by the server's own user only."""
    d = tenant_dir(tenant)
    d.mkdir(parents=True, exist_ok=True)
    for p in (BACKUP_DIR, d):
        try:
            os.chmod(p, 0o700)
        except OSError:
            pass
    return d


def _private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _write_status(st: Dict[str, Any]) -> Dict[str, Any]:
    _private_dir(st["tenant"])
    p = _status_path(st["tenant"], st["id"])
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    _private(tmp)
    os.replace(tmp, p)
    return st


def _update(st: Dict[str, Any], **changes: Any) -> Dict[str, Any]:
    return _write_status({**st, **changes, "updated_at": _iso(_now())})


def list_backups(tenant: str) -> List[Dict[str, Any]]:
    d = tenant_dir(tenant)
    if not d.exists():
        return []
    out = []
    for p in d.glob("*.json"):
        st = read_status(tenant, p.stem)
        if st:
            out.append(_with_liveness(st))
    return sorted(out, key=lambda s: (s.get("started_at") or "", s.get("seq") or 0), reverse=True)


def fail_stale(tenant: str) -> List[Dict[str, Any]]:
    """Store as failed every backup whose worker died (memory kill, reboot): until now it was only SHOWN as failed, so
    nobody was told. Returns the backups changed by this call (each is reported once)."""
    d = tenant_dir(tenant)
    out = []
    for p in (d.glob("*.json") if d.exists() else ()):
        st = read_status(tenant, p.stem)
        if st and st.get("status") in ("queued", "running") and _with_liveness(st)["status"] == "failed":
            out.append(_update(st, status="failed", step="Failed", finished_at=_iso(_now()), error=_STOPPED))
    return out


_STOPPED = "The backup stopped (its worker was restarted). Start a new one."


def _with_liveness(st: Dict[str, Any]) -> Dict[str, Any]:
    """A backup still "running" long after its last update died with its worker: show it as failed."""
    if st.get("status") in ("queued", "running"):
        last = dt.datetime.fromisoformat(st.get("updated_at") or st["started_at"])
        if (_now() - last).total_seconds() > STALE_SECONDS:
            return {**st, "status": "failed", "error": _STOPPED}
    return st


def archive_path(tenant: str, backup_id: str) -> Optional[Path]:
    st = read_status(tenant, backup_id)
    if not st or st.get("status") != "done" or not st.get("archive"):
        return None
    p = tenant_dir(tenant) / st["archive"]
    return p if p.is_file() else None


# ── start / run ─────────────────────────────────────────────────────────────

def _take_lock(tenant: str, owner: str) -> None:
    lock = _private_dir(tenant) / LOCK
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, owner.encode())
            os.close(fd)
            return
        except FileExistsError:
            age = _now().timestamp() - lock.stat().st_mtime
            if age < STALE_SECONDS:
                raise AlreadyRunning("A backup is already running. Wait for it to finish.")
            lock.unlink(missing_ok=True)   # left behind by a worker that died mid-backup
    raise AlreadyRunning("A backup is already running. Wait for it to finish.")


def release_lock(tenant: str, owner: str) -> None:
    """Free the slot, but only if this backup holds it (a late, redelivered run must not free a newer one's)."""
    lock = tenant_dir(tenant) / LOCK
    try:
        if lock.read_text().strip() == owner:
            lock.unlink()
    except OSError:
        pass


def _areas(chosen: Optional[Iterable[str]]) -> Optional[List[str]]:
    if chosen is None:
        return None   # every area
    keys = sorted(set(chosen))
    bad = [k for k in keys if k not in AREA_LABELS]
    if bad:
        raise BackupError(f"Unknown part of the app: {', '.join(bad)[:80]}.")
    return keys


def start_backup(tenant: str, *, trigger: str, by: Optional[str], data: bool = True, files: bool = True,
                 data_areas: Optional[Iterable[str]] = None, file_areas: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Reserve this bank's backup slot and record a queued backup; the caller runs run_backup(tenant, id).
    `data` / `files` = include the bank's database / uploaded files; `data_areas` / `file_areas` narrow them to
    some parts of the app (None = all). The database's schema is always complete; unchosen areas keep no rows."""
    data_areas, file_areas = _areas(data_areas), _areas(file_areas)
    data = data and data_areas != []
    files = files and file_areas != []
    if not data and not files:
        raise BackupError("Choose the data, the uploaded files, or both.")
    now = _now()
    backup_id = f"caiva-backup-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:4]}"
    _take_lock(tenant, backup_id)
    try:
        return _write_status({"id": backup_id, "tenant": tenant, "status": "queued", "trigger": trigger, "by": by,
                              "started_at": _iso(now), "updated_at": _iso(now), "seq": time.time_ns(),
                              "step": "Waiting for the worker", "progress": 0,
                              "selection": {"data": data, "files": files,
                                            "data_areas": data_areas if data else None,
                                            "file_areas": file_areas if files else None},
                              "scope": "full" if data and files and data_areas is None and file_areas is None else "partial"})
    except Exception:
        release_lock(tenant, backup_id)
        raise


def run_backup(tenant: str, backup_id: str, *, dump: Callable[[str, Path], None] = _pg_dump,
               db: Optional[Tuple[str, str]] = None, others: Optional[List[Tuple[str, str]]] = None,
               roots: Optional[List[Path]] = None, sizes: Optional[Callable[[str], int]] = None,
               refs: Optional[Callable[[List[Tuple[str, str]]], Dict[str, List[str]]]] = None,
               inventory: Optional[Callable[[str], List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """Make the archive for a queued backup of ONE bank. The keyword arguments exist for tests."""
    st = read_status(tenant, backup_id)
    if not st or st.get("status") != "queued":
        return st or {}   # already done, or a redelivered task message
    home = tenant_dir(tenant)
    work = home / f".{backup_id}.work"
    part = home / f"{backup_id}.tar.part"
    try:
        st = _update(st, status="running", step="Listing the data and files", progress=1)
        sel = st.get("selection") or {}
        own_db = tenant_database(tenant) if db is None else db
        dbs = [own_db] if sel.get("data", True) else []
        ref_fn = refs or file_references
        own_refs = ref_fn([own_db])
        files: List[Dict[str, Any]] = []
        if sel.get("files", True):
            roots = upload_roots() if roots is None else roots
            others = other_databases(tenant) if others is None else others
            every = [f for f in list_files(roots) if BACKUP_DIR.resolve() not in Path(f["source"]).resolve().parents]
            files = tenant_files(tenant, every, own_refs, ref_fn(others) if others else {})
            if sel.get("file_areas") is not None:
                files = [f for f in files if file_area(f, own_refs) in sel["file_areas"]]
        skip: List[str] = []   # tables whose rows are left out (their area not chosen); their schema stays
        if dbs and sel.get("data_areas") is not None:
            skip = [t["name"] for t in (inventory or data_inventory)(own_db[1]) if t["area"] not in sel["data_areas"]]
        dumper = functools.partial(dump, exclude_data=skip) if skip else dump
        units = len(dbs) + 3   # the database, the files, writing, checking
        pct = lambda done: min(99, max(1, round(100 * done / units)))
        db_bytes = sum((sizes or _db_size)(url) for _, url in dbs)
        files_bytes = sum(f["size"] for f in files)
        need = db_bytes + 2 * files_bytes + SPACE_MARGIN
        free = shutil.disk_usage(home).free
        if free < need:
            raise BackupError(f"Not enough disk space: {free // 1024 ** 2} MB free, about {need // 1024 ** 2} MB needed.")
        work.mkdir(parents=True, exist_ok=True)
        os.chmod(work, 0o700)
        db_entries = []
        for name, url in dbs:
            st = _update(st, step="Backing up the data", progress=pct(0))
            out = work / f"{name}.dump"
            t0 = time.monotonic()
            dumper(url, out)
            db_entries.append({"name": name, "path": f"db/{name}.dump", "size": out.stat().st_size, "sha256": _sha256(out),
                               "seconds": round(time.monotonic() - t0, 1), "schema": "complete",
                               "areas": sel.get("data_areas"), "tables_without_rows": skip})
        st = _update(st, step=f"Copying {len(files)} files", progress=pct(len(dbs)))
        t_files = time.monotonic()
        file_entries = []
        copies = work / "files"
        for i, f in enumerate(files):
            src = Path(f["source"])
            copy = copies / str(i)   # hash and archive the copy, so a file changing mid-backup cannot break it
            copy.parent.mkdir(exist_ok=True)
            try:
                shutil.copyfile(src, copy)
            except FileNotFoundError:
                continue   # deleted while the backup ran
            file_entries.append({"path": f["path"], "size": copy.stat().st_size, "sha256": _sha256(copy),
                                 "records": own_refs.get(src.name, [])[:20], "_copy": str(copy)})
        manifest = {
            "format": "caiva-platform-backup/1", "id": backup_id, "tenant": tenant, "created_at": st["started_at"],
            "app_version": _app_version(), "databases": db_entries,
            "upload_roots": sorted({f["path"].rsplit("/", 1)[0] for f in file_entries}),
            "files": [{k: v for k, v in f.items() if k != "_copy"} for f in file_entries],
            "note": "One bank only: its database and the uploaded files its records point to. "
                    "The database schema (every table, index, constraint, sequence) is always complete; "
                    "tables listed under tables_without_rows were left empty because their area was not chosen. "
                    "Files stored inside the database (e.g. artifact originals, generated PDFs) are in the dump. "
                    "The server's .env (secrets and the encryption key) is NOT included: keep it safe separately.",
        }
        files_seconds = round(time.monotonic() - t_files, 1)
        st = _update(st, step="Writing the archive", progress=pct(len(dbs) + 1))
        with tarfile.open(part, "w") as tar:
            mf = work / "manifest.json"
            mf.write_bytes(json.dumps(manifest, indent=1).encode("utf-8"))
            tar.add(mf, arcname="manifest.json")
            for d in db_entries:
                tar.add(work / Path(d["path"]).name, arcname=d["path"])
            for f in file_entries:
                tar.add(f["_copy"], arcname=f"files/{f['path']}")
        _private(part)
        st = _update(st, step="Checking the archive", progress=pct(len(dbs) + 2))
        verify_archive(part)   # a damaged archive must never replace the older good ones
        os.replace(part, home / f"{backup_id}.tar")
        st = _update(st, status="done", step="Done", finished_at=_iso(_now()), archive=f"{backup_id}.tar",
                     size_bytes=(home / f"{backup_id}.tar").stat().st_size,
                     progress=100, files_seconds=files_seconds,
                     databases=[{"name": d["name"], "size": d["size"], "seconds": d["seconds"],
                                 "empty_tables": len(d["tables_without_rows"])} for d in db_entries],
                     file_count=len(file_entries), files_bytes=sum(f["size"] for f in file_entries),
                     linked_files=sum(1 for f in file_entries if f["records"]))
        prune(tenant)
        return st
    except Exception as exc:  # noqa: BLE001 — every failure is recorded on the backup, never silent
        logger.exception("tenant backup %s/%s failed", tenant, backup_id)
        part.unlink(missing_ok=True)
        msg = str(exc) if isinstance(exc, BackupError) else f"Unexpected error ({type(exc).__name__}); see the server log."
        st = _update(st, status="failed", step="Failed", finished_at=_iso(_now()), error=redact(msg)[:600])
        prune(tenant)
        return st
    finally:
        shutil.rmtree(work, ignore_errors=True)
        release_lock(tenant, backup_id)


def verify_archive(path: Path) -> None:
    """Re-read the whole archive: every member the manifest lists is there with its checksum."""
    with tarfile.open(path, "r") as tar:
        m = json.load(tar.extractfile("manifest.json"))
        items = [(d["path"], d["sha256"]) for d in m["databases"]] + [("files/" + f["path"], f["sha256"]) for f in m["files"]]
        for name, want in items:
            h = hashlib.sha256()
            src = tar.extractfile(name)
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                h.update(chunk)
            if h.hexdigest() != want:
                raise BackupError(f"The new archive failed its own check ({name}); the older backups were kept.")


def _app_version() -> Optional[str]:
    try:
        res = subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return res.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def prune(tenant: str) -> List[str]:
    """Keep this bank's newest KEEP full backups and, separately, its newest KEEP partial ones (so a
    files-only backup never pushes out the last full one), plus the last 10 failed records."""
    removed: List[str] = []
    home = tenant_dir(tenant)
    done = [s for s in list_backups(tenant) if s.get("status") == "done" and archive_path(tenant, s["id"])]
    full = [s for s in done if s.get("scope", "full") == "full"]
    partial = [s for s in done if s.get("scope", "full") != "full"]
    failed = [s for s in list_backups(tenant) if s.get("status") == "failed"]
    for st in full[KEEP:] + partial[KEEP:] + failed[10:]:
        for name in (st.get("archive"), f"{st['id']}.json"):
            if name and (home / name).exists():
                (home / name).unlink()
                removed.append(name)
    return removed


def daily_due(tenant: str, now: Optional[dt.datetime] = None) -> bool:
    """True when this bank has no backup started since the most recent daily time (a missed day catches up
    once). A failed one counts too: the daily run tries once a day, it does not retry all day."""
    now = now or _now()
    slot = now.replace(hour=DAILY_HOUR_UTC, minute=0, second=0, microsecond=0)
    if now < slot:
        slot -= dt.timedelta(days=1)
    for st in list_backups(tenant):
        if dt.datetime.fromisoformat(st["started_at"]) >= slot:
            return False
    return True


def active_tenants() -> List[str]:
    return [slug for slug, _ in _tenants() if _SLUG_RE.fullmatch(slug)]


def settings_view(tenant: str) -> Dict[str, Any]:
    d = _private_dir(tenant)
    return {"keep": KEEP, "daily_hour_utc": DAILY_HOUR_UTC, "free_bytes": shutil.disk_usage(d).free}
