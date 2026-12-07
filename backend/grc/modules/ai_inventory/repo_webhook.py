"""GitHub push webhook for repository assets (F15, plan §8.15).

Setup (POST /ai-inventory/repo-webhooks/{asset_id}, pentest scan permission) makes a per-asset URL token and an
HMAC secret, shown once. GitHub calls POST /ai-inventory/webhooks/github/{token} (no login): the tenant comes
from the token ("<tenant slug>.<random>"), the row from the token's SHA-256, then X-Hub-Signature-256 is checked
in constant time. A push to the default branch queues the same repo scan the Vulnerabilities > Scan launcher
starts (lane "repo"); ping is answered, every other event is rejected.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .models import AiRepoWebhook

logger = logging.getLogger(__name__)

MAX_BODY = 5 * 1024 * 1024        # GitHub caps payloads at 25 MB; a push with this much is not worth scanning twice
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}\.[A-Za-z0-9_-]{40,60}")
_KEEP_DELIVERIES = 50


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def setup(db: Session, tenant_id: int, asset_id: int, user_id: Optional[int]) -> Dict[str, Any]:
    """Create or rotate the asset's webhook. Raises LookupError (no asset) / ValueError (not a git URL repo)."""
    from grc.models import ITAsset
    from grc.modules.pentest.service import _is_repo_url
    from grc.services.connector_credentials import encrypt_credentials
    asset = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tenant_id).first()
    if asset is None:
        raise LookupError("asset not found")
    if not _is_repo_url(asset.host_name or ""):
        raise ValueError("Only a repository scanned from its git URL can be re-scanned on push "
                         "(an uploaded folder has nothing to clone).")
    slug = db.info.get("tenant_slug")
    if not slug:
        raise ValueError("tenant context missing")
    token = f"{slug}.{secrets.token_urlsafe(32)}"
    secret = secrets.token_hex(32)
    row = (db.query(AiRepoWebhook).filter(AiRepoWebhook.tenant_id == tenant_id, AiRepoWebhook.asset_id == asset_id)
           .order_by(AiRepoWebhook.id).first())
    rotated = row is not None
    if row is None:
        row = AiRepoWebhook(tenant_id=tenant_id, asset_id=asset_id)
        db.add(row)
    row.token_hash, row.secret_enc = _hash(token), encrypt_credentials({"secret": secret})
    row.recent_deliveries, row.last_result, row.created_by, row.created_at = [], None, user_id, datetime.utcnow()
    db.flush()
    from grc.rich_audit import write_rich_audit_log
    write_rich_audit_log(db=db, tenant_id=tenant_id, user_id=user_id, action="ai_inventory.repo_webhook_set",
                         resource_type="it_asset", resource_id=asset_id, resource_name=asset.name,
                         summary=f"GitHub push webhook {'rotated' if rotated else 'created'} for {asset.name}",
                         after={"rotated": rotated})
    db.commit()
    return {"asset_id": asset_id, "path": f"/ai-inventory/webhooks/github/{token}", "secret": secret,
            "content_type": "application/json", "events": ["push"],
            "note": "Copy the URL and secret into the repository's GitHub webhook settings now. They are not shown again."}


def status(db: Session, tenant_id: int, asset_id: int) -> Dict[str, Any]:
    """The asset's webhook without its secrets: whether one is set, and its last delivery. Raises LookupError."""
    from grc.models import ITAsset
    from grc.modules.pentest.service import _is_repo_url
    asset = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id == tenant_id).first()
    if asset is None:
        raise LookupError("asset not found")
    row = (db.query(AiRepoWebhook).filter(AiRepoWebhook.tenant_id == tenant_id, AiRepoWebhook.asset_id == asset_id)
           .order_by(AiRepoWebhook.id).first())
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"asset_id": asset_id, "supported": _is_repo_url(asset.host_name or ""), "configured": row is not None,
            "created_at": iso(row.created_at) if row else None,
            "last_delivery_at": iso(row.last_delivery_at) if row else None,
            "last_result": row.last_result if row else None}


def _result(db: Session, row: AiRepoWebhook, text: str) -> None:
    row.last_delivery_at, row.last_result = datetime.utcnow(), text[:120]
    db.commit()


def handle_push(db: Session, token: str, body: bytes, headers: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    """Verify one delivery and act on it. Returns (HTTP status, body)."""
    h = {str(k).lower(): str(v) for k, v in headers.items()}
    digest = _hash(token)
    row = db.query(AiRepoWebhook).filter(AiRepoWebhook.token_hash == digest).first()
    if row is None or not hmac.compare_digest(row.token_hash, digest):
        return 404, {"detail": "Unknown webhook."}
    from grc.services.connector_credentials import decrypt_credentials
    secret = (decrypt_credentials(row.secret_enc) or {}).get("secret") or ""
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(h.get("x-hub-signature-256", "").encode(), expected.encode()):
        _result(db, row, "rejected: signature check failed")
        return 401, {"detail": "Signature check failed."}
    event = h.get("x-github-event", "")
    if event == "ping":
        _result(db, row, "ping")
        return 200, {"pong": True}
    if event != "push":
        _result(db, row, f"rejected: event {event[:40]}")
        return 400, {"detail": "Only push events are accepted."}
    delivery = h.get("x-github-delivery", "")[:64]
    seen = list(row.recent_deliveries or [])
    if delivery and delivery in seen:
        return 409, {"detail": "This delivery was already received (replay)."}
    row.recent_deliveries = (seen + [delivery])[-_KEEP_DELIVERIES:] if delivery else seen
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        _result(db, row, "rejected: body is not a JSON object")
        return 400, {"detail": "The body must be a JSON object (content type application/json)."}
    default = (payload.get("repository") or {}).get("default_branch") if isinstance(payload.get("repository"), dict) else None
    if payload.get("deleted") or not default or payload.get("ref") != f"refs/heads/{default}":
        _result(db, row, "ignored: not a push to the default branch")
        return 202, {"queued": False, "reason": "Not a push to the default branch (the scan clones the default branch)."}
    return _enqueue(db, row)


def _enqueue(db: Session, row: AiRepoWebhook) -> Tuple[int, Dict[str, Any]]:
    from grc.models import ITAsset, PentestScanJob
    asset = db.query(ITAsset).filter(ITAsset.id == row.asset_id, ITAsset.tenant_id == row.tenant_id).first()
    if asset is None:
        _result(db, row, "rejected: asset deleted")
        return 410, {"detail": "The repository asset no longer exists."}
    busy = (db.query(PentestScanJob.id).filter(PentestScanJob.tenant_id == row.tenant_id, PentestScanJob.asset_id == asset.id,
                                               PentestScanJob.status.in_(("queued", "running"))).first())
    if busy:
        _result(db, row, f"skipped: scan {busy[0]} already running")
        return 202, {"queued": False, "reason": "A scan of this repository is already running.", "job_id": busy[0]}
    from grc.modules.vuln_management.routers.scan import _launch_find_scan
    try:
        res = _launch_find_scan(db, asset.id, [row.tenant_id], allow_uncredentialed=False, coverage="auto", lane="repo")
    except HTTPException as e:
        db.rollback()
        _result(db, row, f"not queued: {e.status_code}")
        return e.status_code, {"detail": e.detail}
    _result(db, row, f"queued scan {res.get('job_id')}")
    return 202, {"queued": True, "job_id": res.get("job_id")}


webhook_router = APIRouter(prefix="/ai-inventory/webhooks", tags=["AI Inventory"])


@webhook_router.post("/github/{token}")
async def github_webhook(token: str, request: Request):
    """Public (GitHub cannot log in): the token picks the tenant and the asset, the HMAC proves the sender."""
    from starlette.concurrency import run_in_threadpool
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(status_code=413, detail="Webhook body too large.")
    if not _TOKEN.fullmatch(token):
        raise HTTPException(status_code=404, detail="Unknown webhook.")
    status, payload = await run_in_threadpool(_dispatch, token, body, dict(request.headers))
    return JSONResponse(payload, status_code=status)


def _dispatch(token: str, body: bytes, headers: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    from grc.db import open_tenant_session
    from grc.modules.itsm_integrations.odata import _active_slug
    slug = _active_slug(token.split(".", 1)[0])
    if not slug:
        return 404, {"detail": "Unknown webhook."}   # same answer as a bad token: tenants cannot be probed
    db = open_tenant_session(slug)
    try:
        return handle_push(db, token, body, headers)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("ai_inventory: GitHub webhook failed", exc_info=True)
        return 500, {"detail": "Webhook processing failed."}
    finally:
        db.close()
