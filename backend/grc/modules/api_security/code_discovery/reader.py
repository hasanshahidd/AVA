"""Run one "read APIs from code" for a repository asset, in a background thread with its own session.

Code access is the repo scan's own: pentest service._repo_token_for (the saved GitHub token, else the backend's
GH_TOKEN) and _clone_repo_target (shallow clone into a temp folder, token through GIT_ASKPASS, never argv), then
_cleanup_repo_target. No new place stores git credentials. One read at a time per process (prod is 2 vCPU);
a second request for a repo already being read is answered "already running"."""
from __future__ import annotations

import json
import logging
import subprocess
import threading
from datetime import datetime, timedelta

from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset

from .models import ApiCodeRead

logger = logging.getLogger(__name__)

CODE_TYPES = {"code", "repo", "repository", "source"}
STALE_RUNNING = timedelta(minutes=30)     # a "running" row older than this was left by a dead process
_SLOT = threading.Semaphore(1)
_BUSY: set = set()
_BUSY_LOCK = threading.Lock()


def is_repo(asset: ITAsset | None) -> bool:
    from .catalogue import repo_url
    return asset is not None and asset.asset_type != "api" and (
        (asset.asset_type or "").lower() in CODE_TYPES or repo_url(asset) is not None)


def start_read(engine, tid: int, asset_id: int, *, trigger: str, api_asset_id: int | None = None,
               user_id: int | None = None) -> bool:
    """Queue a read in a daemon thread. False if this repo is already being read in this process."""
    with _BUSY_LOCK:
        if (tid, asset_id) in _BUSY:
            return False
        _BUSY.add((tid, asset_id))

    def work():
        try:
            with _SLOT:
                run_read(engine, tid, asset_id, trigger=trigger, api_asset_id=api_asset_id, user_id=user_id)
        finally:
            with _BUSY_LOCK:
                _BUSY.discard((tid, asset_id))
    threading.Thread(target=work, daemon=True, name=f"api-code-read-{tid}-{asset_id}").start()
    return True


def _commit_sha(checkout: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", checkout, "rev-parse", "HEAD"], capture_output=True, text=True,  # noqa: S603,S607
                           timeout=15)
        return r.stdout.strip()[:64] or None if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


class _User:      # who to name on relationships / catalogue rows the read creates
    def __init__(self, uid):
        self.id, self.email = uid, None


def run_read(engine, tid: int, asset_id: int, *, trigger: str = "manual", api_asset_id: int | None = None,
             user_id: int | None = None, clone=None, cleanup=None) -> dict | None:
    """Clone, extract, catalogue. clone(url, cred) -> checkout path | None and cleanup(path) are injectable for
    tests; by default the repo scan's own. Never raises: a failure is recorded on the read row."""
    from grc.modules.pentest import service as svc
    from . import catalogue
    from .extract import extract
    clone, cleanup = clone or svc._clone_repo_target, cleanup or svc._cleanup_repo_target
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    checkout, row = None, None
    try:
        repo = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id == asset_id).first()
        if not is_repo(repo):
            return None          # after-scan hook on a non-repo asset: nothing to do
        url = catalogue.repo_url(repo)
        row = db.query(ApiCodeRead).filter(ApiCodeRead.asset_id == asset_id).first()
        if row is None:
            row = ApiCodeRead(tenant_id=tid, asset_id=asset_id)
            db.add(row)
        row.status, row.trigger, row.error = "running", trigger, None
        row.started_at, row.finished_at = datetime.utcnow(), None
        db.commit()
        if not url:
            raise RuntimeError("This repository has no git URL to clone (an uploaded folder is removed after its scan).")
        cred, _ = svc._repo_token_for(db, repo, tid)
        db.commit()       # no connection held during the clone
        checkout = clone(url, cred)
        if not checkout:
            raise RuntimeError("The repository could not be cloned (private repo without a saved GitHub token, "
                               "or the git host could not be reached).")
        row.commit_sha = _commit_sha(checkout)
        result, spec_texts = extract(checkout)
        counts = catalogue.apply_read(db, tid, repo, row, result, spec_texts, api_asset_id=api_asset_id,
                                      user=_User(user_id))
        row.status, row.finished_at = "done", datetime.utcnow()
        db.commit()
        logger.info("api-code-read %s/%s: %s", tid, asset_id, counts)
        return counts
    except Exception as e:  # noqa: BLE001 - recorded on the row, never raised out of the thread
        db.rollback()
        logger.warning("api-code-read %s/%s failed: %s", tid, asset_id, str(e)[:200])
        if row is not None and row.id is not None:
            row = db.get(ApiCodeRead, row.id)
            row.status, row.finished_at, row.error = "failed", datetime.utcnow(), str(e)[:500]
            db.commit()
        return None
    finally:
        if checkout:
            cleanup(checkout)
        db.close()


def is_running(row: ApiCodeRead | None) -> bool:
    return bool(row and row.status == "running" and row.started_at and datetime.utcnow() - row.started_at < STALE_RUNNING)


def summary(row: ApiCodeRead | None) -> dict | None:
    if row is None:
        return None
    try:
        r = json.loads(row.result or "{}") or {}
    except ValueError:
        r = {}
    routes, out = r.get("routes") or [], r.get("outbound") or []
    dead = row.status == "running" and not is_running(row)
    return {"status": "failed" if dead else row.status, "trigger": row.trigger, "commit_sha": row.commit_sha,
            "error": "The read stopped without finishing (the server restarted). Read again." if dead else row.error,
            "started_at": row.started_at and row.started_at.isoformat(timespec="seconds"),
            "finished_at": row.finished_at and row.finished_at.isoformat(timespec="seconds"),
            "routes": len(routes), "undocumented": sum(1 for x in routes if not x.get("documented")),
            "outbound": len(out), "unsafe_calls": sum(1 for x in out if x.get("issues")) + len(r.get("unsafe") or []),
            "frameworks": r.get("frameworks") or [], "linked_apis": r.get("linked_apis") or []}
