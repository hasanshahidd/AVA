"""Whole-platform backup: every database (master + each tenant) and every uploaded file, in one archive.

One archive = <id>.tar holding
  manifest.json          what is inside: sha256 of every member, and which database rows point at each file
  db/<database>.dump     pg_dump custom format (restore: backend/scripts/restore_platform_backup.py)
  files/<root>/<path>    every file under each upload folder (<root> = folder relative to the repo root)
Each backup's progress and result sit beside it in <id>.json, so no database table is needed.
"""
from __future__ import annotations

import datetime as dt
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
BACKUP_DIR = Path(os.environ.get("CAIVA_BACKUP_DIR") or REPO_DIR / "backups" / "platform")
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


MASTER_LABEL = "Platform catalogue (the list of banks and their settings)"


def _catalog() -> List[Tuple[str, str, str]]:
    """(database name, connection URL, label) for the master catalog and every active tenant."""
    from ...db import MASTER_DATABASE_URL, MasterSession, tenant_db_url
    from ...models import Tenant

    out = [(make_url(MASTER_DATABASE_URL).database, MASTER_DATABASE_URL, MASTER_LABEL)]
    master = MasterSession()
    try:
        rows = master.query(Tenant.slug, Tenant.name).filter(Tenant.is_active.is_(True)).order_by(Tenant.id).all()
    finally:
        master.close()
    for slug, name in rows:
        if slug:
            url = tenant_db_url(slug)
            out.append((make_url(url).database, url, name or slug))
    return out


def databases() -> List[Tuple[str, str]]:
    """(database name, connection URL) for the master catalog and every active tenant."""
    return [(n, u) for n, u, _ in _catalog()]


def backup_options() -> Dict[str, Any]:
    """What can be backed up right now, with today's sizes, for the "what to back up" picker."""
    dbs = [{"name": n, "label": label, "size": _db_size(u)} for n, u, label in _catalog()]
    files = list_files(upload_roots())
    return {"databases": dbs, "files": {"count": len(files), "size": sum(f["size"] for f in files)}}


def operator_tenant_slug() -> Optional[str]:
    """The tenant whose Administrators run platform backups: CAIVA_OPERATOR_TENANT, else tenant #1 while it
    is active. Never "the lowest id": if tenant #1 is gone, nobody gets every bank's data (fails closed)."""
    if os.environ.get("CAIVA_OPERATOR_TENANT"):
        return os.environ["CAIVA_OPERATOR_TENANT"]
    from ...db import MasterSession
    from ...models import Tenant
    master = MasterSession()
    try:
        row = master.query(Tenant.slug).filter(Tenant.id == 1, Tenant.is_active.is_(True)).first()
        return row[0] if row else None
    finally:
        master.close()


def _pg_dump(url: str, out_path: Path) -> None:
    exe = os.environ.get("CAIVA_PG_DUMP") or shutil.which("pg_dump")
    if not exe:
        raise BackupError("pg_dump is not installed on this server, so the databases cannot be backed up.")
    u = make_url(url)
    cmd = [exe, "-Fc", "-f", str(out_path), "-h", u.host or "localhost", "-p", str(u.port or 5432),
           "-U", u.username or "postgres", "-d", u.database]
    env = {**os.environ, "PGPASSWORD": u.password or ""}   # not on the command line, where `ps` shows it
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=DUMP_TIMEOUT)
    if res.returncode != 0:
        logger.error("platform backup: pg_dump of %s failed: %s", u.database, res.stderr)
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
            logger.warning("platform backup: could not read file links from %s: %s", name, exc)
        finally:
            eng.dispose()
    return refs


# ── status files ────────────────────────────────────────────────────────────

_ID_RE = re.compile(r"^caiva-backup-\d{8}T\d{6}Z-[0-9a-f]{4}$")


def _status_path(backup_id: str) -> Path:
    if not _ID_RE.fullmatch(backup_id or ""):
        raise BackupError("Bad backup id.")
    return BACKUP_DIR / f"{backup_id}.json"


def read_status(backup_id: str) -> Optional[Dict[str, Any]]:
    p = _status_path(backup_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _private_dir() -> Path:
    """The backup folder, readable by the server's own user only (archives hold every bank's data)."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(BACKUP_DIR, 0o700)
    except OSError:
        pass
    return BACKUP_DIR


def _private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _write_status(st: Dict[str, Any]) -> Dict[str, Any]:
    _private_dir()
    p = _status_path(st["id"])
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    _private(tmp)
    os.replace(tmp, p)
    return st


def _update(st: Dict[str, Any], **changes: Any) -> Dict[str, Any]:
    return _write_status({**st, **changes, "updated_at": _iso(_now())})


def list_backups() -> List[Dict[str, Any]]:
    if not BACKUP_DIR.exists():
        return []
    out = []
    for p in BACKUP_DIR.glob("*.json"):
        st = read_status(p.stem)
        if st:
            out.append(_with_liveness(st))
    return sorted(out, key=lambda s: (s.get("started_at") or "", s.get("seq") or 0), reverse=True)


def _with_liveness(st: Dict[str, Any]) -> Dict[str, Any]:
    """A backup still "running" long after its last update died with its worker: show it as failed."""
    if st.get("status") in ("queued", "running"):
        last = dt.datetime.fromisoformat(st.get("updated_at") or st["started_at"])
        if (_now() - last).total_seconds() > STALE_SECONDS:
            return {**st, "status": "failed", "error": "The backup stopped (its worker was restarted). Start a new one."}
    return st


def archive_path(backup_id: str) -> Optional[Path]:
    st = read_status(backup_id)
    if not st or st.get("status") != "done" or not st.get("archive"):
        return None
    p = BACKUP_DIR / st["archive"]
    return p if p.is_file() else None


# ── start / run ─────────────────────────────────────────────────────────────

def _take_lock(owner: str) -> None:
    lock = _private_dir() / LOCK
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


def release_lock(owner: str) -> None:
    """Free the slot, but only if this backup holds it (a late, redelivered run must not free a newer one's)."""
    lock = BACKUP_DIR / LOCK
    try:
        if lock.read_text().strip() == owner:
            lock.unlink()
    except OSError:
        pass


def start_backup(*, trigger: str, by: Optional[str], only: Optional[List[str]] = None,
                 files: bool = True) -> Dict[str, Any]:
    """Reserve the single backup slot and record a queued backup; the caller runs run_backup(id).
    `only` = the database names to include (None = all); `files` = include the uploaded files."""
    if only is not None and not only and not files:
        raise BackupError("Choose at least one database or the uploaded files.")
    now = _now()
    backup_id = f"caiva-backup-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:4]}"
    _take_lock(backup_id)
    try:
        return _write_status({"id": backup_id, "status": "queued", "trigger": trigger, "by": by,
                          "started_at": _iso(now), "updated_at": _iso(now), "seq": time.time_ns(),
                              "step": "Waiting for the worker", "progress": 0,
                              "selection": {"databases": sorted(only) if only is not None else None, "files": files},
                              "scope": "full" if only is None and files else "partial"})
    except Exception:
        release_lock(backup_id)
        raise


def run_backup(backup_id: str, *, dump: Callable[[str, Path], None] = _pg_dump,
               dbs: Optional[List[Tuple[str, str]]] = None, roots: Optional[List[Path]] = None,
               sizes: Optional[Callable[[str], int]] = None,
               refs: Optional[Callable[[List[Tuple[str, str]]], Dict[str, List[str]]]] = None) -> Dict[str, Any]:
    """Make the archive for a queued backup. The keyword arguments exist for tests."""
    st = read_status(backup_id)
    if not st or st.get("status") != "queued":
        return st or {}   # already done, or a redelivered task message
    work = BACKUP_DIR / f".{backup_id}.work"
    part = BACKUP_DIR / f"{backup_id}.tar.part"
    try:
        st = _update(st, status="running", step="Listing databases and files", progress=1)
        sel = st.get("selection") or {}
        dbs = databases() if dbs is None else dbs
        if sel.get("databases") is not None:
            dbs = [d for d in dbs if d[0] in set(sel["databases"])]
        roots = upload_roots() if roots is None else roots
        if sel.get("files") is False:
            roots = []
        units = len(dbs) + 3   # each database, the files, writing, checking
        pct = lambda done: min(99, max(1, round(100 * done / units)))
        files = [f for f in list_files(roots) if BACKUP_DIR.resolve() not in Path(f["source"]).resolve().parents]
        db_bytes = sum((sizes or _db_size)(url) for _, url in dbs)
        files_bytes = sum(f["size"] for f in files)
        need = db_bytes + 2 * files_bytes + SPACE_MARGIN
        free = shutil.disk_usage(BACKUP_DIR).free
        if free < need:
            raise BackupError(f"Not enough disk space: {free // 1024 ** 2} MB free, about {need // 1024 ** 2} MB needed.")
        work.mkdir(parents=True, exist_ok=True)
        os.chmod(work, 0o700)
        db_entries = []
        for i, (name, url) in enumerate(dbs, 1):
            st = _update(st, step=f"Database {i} of {len(dbs)}: {name}", progress=pct(i - 1))
            out = work / f"{name}.dump"
            t0 = time.monotonic()
            dump(url, out)
            db_entries.append({"name": name, "path": f"db/{name}.dump", "size": out.stat().st_size, "sha256": _sha256(out),
                               "seconds": round(time.monotonic() - t0, 1)})
        st = _update(st, step="Linking files to their database records")
        links = (refs or file_references)(dbs)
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
                                 "records": links.get(src.name, [])[:20], "_copy": str(copy)})
        manifest = {
            "format": "caiva-platform-backup/1", "id": backup_id, "created_at": st["started_at"],
            "app_version": _app_version(), "databases": db_entries,
            "upload_roots": [root_label(r) for r in roots],
            "files": [{k: v for k, v in f.items() if k != "_copy"} for f in file_entries],
            "note": "Files stored inside the databases (e.g. artifact originals, generated PDFs) are in the dumps. "
                    "Each database and the files are captured one after another, not at one instant. "
                    "The server's .env (secrets and the encryption key) is NOT included: keep it safe separately.",
        }
        files_seconds = round(time.monotonic() - t_files, 1)
        st = _update(st, step="Writing the archive", progress=pct(len(dbs) + 1))
        with tarfile.open(part, "w") as tar:
            data = json.dumps(manifest, indent=1).encode("utf-8")
            mf = work / "manifest.json"
            mf.write_bytes(data)
            tar.add(mf, arcname="manifest.json")
            for d in db_entries:
                tar.add(work / Path(d["path"]).name, arcname=d["path"])
            for f in file_entries:
                tar.add(f["_copy"], arcname=f"files/{f['path']}")
        _private(part)
        st = _update(st, step="Checking the archive", progress=pct(len(dbs) + 2))
        verify_archive(part)   # a damaged archive must never replace the older good ones
        os.replace(part, BACKUP_DIR / f"{backup_id}.tar")
        st = _update(st, status="done", step="Done", finished_at=_iso(_now()), archive=f"{backup_id}.tar",
                     size_bytes=(BACKUP_DIR / f"{backup_id}.tar").stat().st_size,
                     progress=100, files_seconds=files_seconds,
                     databases=[{"name": d["name"], "size": d["size"], "seconds": d["seconds"]} for d in db_entries],
                     file_count=len(file_entries), files_bytes=sum(f["size"] for f in file_entries),
                     linked_files=sum(1 for f in file_entries if f["records"]))
        prune()
        return st
    except Exception as exc:  # noqa: BLE001 — every failure is recorded on the backup, never silent
        logger.exception("platform backup %s failed", backup_id)
        part.unlink(missing_ok=True)
        msg = str(exc) if isinstance(exc, BackupError) else f"Unexpected error ({type(exc).__name__}); see the server log."
        st = _update(st, status="failed", step="Failed", finished_at=_iso(_now()), error=redact(msg)[:600])
        prune()
        return st
    finally:
        shutil.rmtree(work, ignore_errors=True)
        release_lock(backup_id)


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


def prune() -> List[str]:
    """Keep the newest KEEP full backups and, separately, the newest KEEP partial ones (so a backup of one
    bank never pushes out the last full one), plus the last 10 failed records; remove the rest."""
    removed: List[str] = []
    done = [s for s in list_backups() if s.get("status") == "done" and archive_path(s["id"])]
    full = [s for s in done if s.get("scope", "full") == "full"]
    partial = [s for s in done if s.get("scope", "full") != "full"]
    failed = [s for s in list_backups() if s.get("status") == "failed"]
    for st in full[KEEP:] + partial[KEEP:] + failed[10:]:
        for name in (st.get("archive"), f"{st['id']}.json"):
            if name and (BACKUP_DIR / name).exists():
                (BACKUP_DIR / name).unlink()
                removed.append(name)
    return removed


def daily_due(now: Optional[dt.datetime] = None) -> bool:
    """True when no backup has started since the most recent daily time (so a missed day catches up once).
    A failed one counts too: the daily run tries once a day, it does not retry all day ("Back up now" can)."""
    now = now or _now()
    slot = now.replace(hour=DAILY_HOUR_UTC, minute=0, second=0, microsecond=0)
    if now < slot:
        slot -= dt.timedelta(days=1)
    for st in list_backups():
        if dt.datetime.fromisoformat(st["started_at"]) >= slot:
            return False
    return True


def settings_view() -> Dict[str, Any]:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return {"keep": KEEP, "daily_hour_utc": DAILY_HOUR_UTC, "folder": str(BACKUP_DIR),
            "free_bytes": shutil.disk_usage(BACKUP_DIR).free,
            "upload_folders": [root_label(r) for r in upload_roots()]}
