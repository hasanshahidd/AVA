#!/usr/bin/env python3
"""Check or restore a CAIVA platform backup (Administration → Backups makes them).

Run from the backend folder with its venv (it reads backend/.env for the database settings):

  # 1. check every database dump and file against the checksums in the manifest
  venv/bin/python scripts/restore_platform_backup.py --archive /path/caiva-backup-....tar --verify-only

  # 2. test restore: each database into a NEW copy "<name>_restoretest", compare row counts, drop the copies
  venv/bin/python scripts/restore_platform_backup.py --archive ... --suffix _restoretest --compare --drop-after

  # 3. real restore (disaster recovery). Stop the app first:
  #    systemctl stop ava-frontend ava-backend ava-worker ava-scheduler
  venv/bin/python scripts/restore_platform_backup.py --archive ... --restore-files --yes
  #    then start the services again. This REPLACES the live data with the backup's.

Restores run as the app's own database user (MASTER_DATABASE_URL's), so restored tables keep the owner
the app expects; new databases are created with POSTGRES_ADMIN_URL.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

_DB_NAME = re.compile(r"^[A-Za-z0-9_-]{1,63}$")   # tenant databases are grc_<slug>, and slugs may hold "-"; every use is double-quoted
BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent


def _load_env() -> None:
    env = BACKEND_DIR / ".env"
    if env.exists():
        try:
            from dotenv import load_dotenv
            load_dotenv(env, override=False)
        except ImportError:
            pass


def _url(base: str, db: str):
    from sqlalchemy.engine import make_url
    return make_url(base).set(database=db)


def _pg(cmd: list, url) -> subprocess.CompletedProcess:
    exe = shutil.which(cmd[0])
    if not exe:
        sys.exit(f"{cmd[0]} is not installed.")
    args = [exe, *cmd[1:], "-h", url.host or "localhost", "-p", str(url.port or 5432), "-U", url.username or "postgres"]
    return subprocess.run(args, env={**os.environ, "PGPASSWORD": url.password or ""}, capture_output=True, text=True)


def _sha256_member(tar: tarfile.TarFile, name: str) -> str:
    h = hashlib.sha256()
    f = tar.extractfile(name)
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
        h.update(chunk)
    return h.hexdigest()


def verify(tar: tarfile.TarFile, manifest: dict) -> int:
    bad = 0
    items = [(d["path"], d["sha256"]) for d in manifest["databases"]] + [("files/" + f["path"], f["sha256"]) for f in manifest["files"]]
    for name, want in items:
        try:
            ok = _sha256_member(tar, name) == want
        except KeyError:
            ok = False
        if not ok:
            bad += 1
            print(f"  BAD  {name}")
    print(f"Checked {len(items)} items ({len(manifest['databases'])} databases, {len(manifest['files'])} files): "
          f"{len(items) - bad} OK, {bad} bad.")
    return bad


def _engine(url):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    return create_engine(url, poolclass=NullPool)


def _row_counts(url) -> dict:
    from sqlalchemy import text
    eng = _engine(url)
    try:
        with eng.connect() as c:
            tables = [t for (t,) in c.execute(text("select tablename from pg_tables where schemaname='public'"))]
            return {t: c.execute(text(f'select count(*) from "{t}"')).scalar() for t in tables}
    finally:
        eng.dispose()


def _admin_exec(sql: str) -> None:
    from sqlalchemy import text
    eng = _engine(os.environ["POSTGRES_ADMIN_URL"]).execution_options(isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            c.execute(text(sql))
    finally:
        eng.dispose()


def restore_databases(tar, manifest, args) -> list:
    app_base = os.environ["MASTER_DATABASE_URL"]
    owner = _url(app_base, "x").username
    created = []
    failures = 0
    only = set(filter(None, (args.only or "").split(",")))
    for d in manifest["databases"]:
        if only and d["name"] not in only:
            continue
        target = d["name"] + (args.suffix or "")
        if not _DB_NAME.fullmatch(target):
            sys.exit(f"Refusing an unexpected database name in the manifest: {target!r}")
        if args.suffix:
            _admin_exec(f'CREATE DATABASE "{target}" OWNER "{owner}"')   # fails if it exists: never overwrite
            created.append(target)
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "db.dump"
            with open(dump, "wb") as out:
                shutil.copyfileobj(tar.extractfile(d["path"]), out)
            url = _url(app_base, target)
            cmd = ["pg_restore", "--no-owner", "-d", target, str(dump)]
            if not args.suffix:
                cmd[1:1] = ["--clean", "--if-exists"]
            res = _pg(cmd, url)
        errors = [l for l in (res.stderr or "").splitlines() if "error" in l.lower()]
        print(f"Restored {d['name']} -> {target}" + (f"  ({len(errors)} pg_restore errors; first: {errors[0][:200]})" if errors else ""))
        failures += bool(errors) or res.returncode not in (0, 1)
        if args.compare and args.suffix:
            src, dst = _row_counts(_url(app_base, d["name"])), _row_counts(url)
            diff = {t: (src.get(t), dst.get(t)) for t in set(src) | set(dst) if src.get(t) != dst.get(t)}
            print(f"  {len(dst)} tables, {sum(dst.values())} rows restored; tables whose row count differs from live now: {len(diff)}"
                  + (f" e.g. {dict(list(diff.items())[:5])}" if diff else ""))
    if failures:
        print(f"WARNING: {failures} database(s) restored with errors; check the messages above.")
    args._db_failures = failures
    return created


def restore_files(tar, manifest, dest_root: Path) -> None:
    n = 0
    for f in manifest["files"]:
        rel = f["path"]
        if ".." in Path(rel).parts or rel.startswith("/"):
            sys.exit(f"Refusing a path that climbs out of its folder: {rel}")
        live_abs = rel.startswith("abs/") and dest_root == REPO_DIR
        if live_abs:   # a folder outside the app: only back into one of the recorded upload folders
            target = Path("/" + rel[4:])
            roots = [Path("/" + r[4:]) for r in manifest.get("upload_roots", []) if r.startswith("abs/")]
            if not any(r in target.parents for r in roots):
                sys.exit(f"Refusing a path outside the recorded upload folders: {rel}")
        else:
            target = (dest_root / rel).resolve()
            if dest_root.resolve() not in target.parents:
                sys.exit(f"Refusing a path outside {dest_root}: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            shutil.copyfileobj(tar.extractfile("files/" + rel), out)
        n += 1
    print(f"Restored {n} files under {dest_root}.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--archive", required=True)
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--suffix", help="restore each database into a new <name><suffix> copy instead of the live one")
    ap.add_argument("--only", help="comma-separated database names to restore")
    ap.add_argument("--compare", action="store_true", help="with --suffix: compare row counts with the live database")
    ap.add_argument("--drop-after", action="store_true", help="with --suffix: drop the copies this run created")
    ap.add_argument("--restore-files", action="store_true", help="put uploaded files back (with --files-to, there instead)")
    ap.add_argument("--files-to", help="folder to extract the files into instead of their original places")
    ap.add_argument("--yes", action="store_true", help="required to overwrite the LIVE databases/files")
    ap.add_argument("--force", action="store_true", help="restore even if some checksums do not match")
    args = ap.parse_args()
    _load_env()

    with tarfile.open(args.archive, "r") as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
        print(f"Backup {manifest['id']} made {manifest['created_at']} (app {manifest.get('app_version')})")
        bad = verify(tar, manifest)
        if args.verify_only:
            sys.exit(1 if bad else 0)
        if bad and not args.force:
            sys.exit("Some items are damaged; not restoring (use --force to restore anyway).")
        if not args.suffix and not args.yes:
            sys.exit("This would overwrite the LIVE databases. Add --yes (after stopping the app), or use --suffix to test.")
        created = restore_databases(tar, manifest, args)
        if args.restore_files or args.files_to:
            if not args.files_to and not args.yes:
                sys.exit("Putting files back in their live places needs --yes.")
            restore_files(tar, manifest, Path(args.files_to).resolve() if args.files_to else REPO_DIR)
    if args.drop_after:
        for name in created:
            _admin_exec(f'DROP DATABASE "{name}"')
            print(f"Dropped test copy {name}")
    if getattr(args, "_db_failures", 0):
        sys.exit(3)


if __name__ == "__main__":
    main()
