"""Data protection API (/data-protection): what CAIVA hides and where, the test box, and browser protection's policy,
keys, events, extension download and setup.

Read with assets:ai_governance:view; changes need admin:settings:edit (the AI gateway's pattern). The gateway and
AI Observability settings are not copied here: their PUTs call those modules' own save and audit, so each setting
stays in one place. The test box stores nothing and its audit row never holds the text.
"""
from __future__ import annotations

import io
import os
import zipfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from grc.ai_gateway.customer import keys as GK
from grc.ai_gateway.customer import router as GR
from grc.models import get_db
from grc.modules.ai_observability import keys as OK
from grc.modules.ai_observability import router as OR
from grc.routers.admin_router import check_permission, require_permission

from . import browser as B
from . import detect, events
from .models import DpBrowserKey

VIEW = "assets:ai_governance:view"
EDIT = "admin:settings:edit"
router = APIRouter(prefix="/data-protection", tags=["Data protection"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)
TEST_MAX_CHARS = 20_000
EXTENSION_DIR = Path(__file__).resolve().parents[4] / "browser-extension" / "caiva-data-guard"   # DP_EXTENSION_DIR overrides
ZIP_TYPES = {".js", ".json", ".html", ".css", ".md", ".png", ".svg", ".ico"}
ZIP_SKIP_DIRS = {"test", "node_modules"}
CHANGED = {"error": "changed", "message": "Someone else changed these settings. The page has been refreshed; check and "
                                          "save again."}
# Help Desk AI's redactor rule names -> this page's kinds (card numbers and IBANs are its two checksum passes)
_HELPDESK_KIND = {"private key": "secret", "bearer token": "secret", "token": "secret", "access key": "secret",
                  "api key": "secret", "url credentials": "secret", "secret": "secret", "email": "email",
                  "card number": "card", "iban": "iban"}
Action = Literal["off", "warn", "block"]


def _tenant(db: Session):
    t = GK.tenant_row(db)
    if t is None:
        raise HTTPException(404, "No tenant")
    return t


def _audit(request: Request, db: Session, user, tid: int, action: str, rtype: str, rid, name: str, summary: str,
           before=None, after=None) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action=action, resource_type=rtype, resource_id=rid,
                         resource_name=name, resource_url="/ai/data-protection", summary=summary, before=before,
                         after=after, ip_address=request.client.host if request.client else None)


# ─── the page ────────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def kinds_view() -> List[Dict[str, Any]]:
    """Each kind with its example as the gateway would store it (the real masking, worked out once)."""
    return [{"key": k, "label": label, "example": ex, "masked": detect.masked(ex), "browser": browser,
             "always_on": k == "secret"} for k, (label, _, ex, browser) in detect.KINDS.items()]


def _gateway_place(t) -> Dict[str, Any]:
    s = GK.settings_of(t)
    return {**s, "version": B.version_of(s), "limits": {"retention_min_days": GK.RETENTION_MIN, "retention_max_days": GK.RETENTION_MAX,
                            "payload_retention_min_days": GK.PAYLOAD_RETENTION_MIN,
                            "payload_retention_max_days": GK.PAYLOAD_RETENTION_MAX}}


def _observability_fields(t) -> Dict[str, Any]:
    """The AI Observability settings this page owns (its other rules stay on that page)."""
    s = OK.settings_of(t)
    return {"capture_text": s["capture_text"], "pii_mask": s["pii_mask"], "retention_days": s["retention_days"],
            "payload_retention_days": s["payload_retention_days"], "data_leak_rule": s["rules"]["data_leak"]["enabled"]}


def _observability_place(t) -> Dict[str, Any]:
    s = _observability_fields(t)
    return {**s, "version": B.version_of(s),
            "limits": {"retention_min_days": OK.RETENTION_MIN, "retention_max_days": OK.RETENTION_MAX,
                       "payload_retention_min_days": OK.PAYLOAD_RETENTION_MIN,
                       "payload_retention_max_days": OK.PAYLOAD_RETENTION_MAX}}


@lru_cache(maxsize=1)
def helpdesk_place() -> Dict[str, Any]:
    """What Help Desk AI masks, read from its own redactor (always on, no setting; user names stay)."""
    from grc.modules.helpdesk_native.rca.rca import redaction
    names = [r[0] for r in redaction._RULES] + ["card number", "iban"]
    kinds = list(dict.fromkeys(_HELPDESK_KIND[n] for n in names if n in _HELPDESK_KIND))
    note = ("Help Desk AI always hides passwords, keys and tokens, card numbers, IBANs and e-mail addresses before "
            "anything goes to the AI model. Names stay, because a root cause needs them. There is no setting.")
    return {"always_on": True, "kinds": kinds, "note": note}


def _page(db: Session, user) -> Dict[str, Any]:
    t = _tenant(db)
    active = db.query(DpBrowserKey).filter(DpBrowserKey.tenant_id == t.id, DpBrowserKey.revoked_at.is_(None)).count()
    return {"can_edit": check_permission(user, db, EDIT), "kinds": kinds_view(),
            "places": {"gateway": _gateway_place(t), "observability": _observability_place(t),
                       "helpdesk": helpdesk_place(),
                       "browser": {**B.policy_of(t), "version": B.version_of(B.policy_of(t)), "active_keys": active,
                                   "ai_sites_count": len(B.ai_domains())}},
            "counts_7d": events.counts_7d(db, t.id)}


@router.get("", description="What CAIVA hides, where each setting stands, and the last 7 days' counts")
def page(db: Session = Depends(get_db), user=Depends(require_view)):
    return _page(db, user)


def _stale(base_version: Optional[str], current: Any) -> bool:
    """True when the page saved over a version that is no longer the stored one (sent by the page; optional).
    shortcut: compared without a row lock, so two saves in the same instant can both pass; lock if that ever matters"""
    return base_version is not None and base_version != B.version_of(current)


class GatewayIn(GR.SettingsIn):
    base_version: Optional[str] = Field(None, max_length=64)


@router.put("/gateway", description="The AI gateway's text capture, personal-data masking and retention. 409 when "
                                    "base_version is sent and the settings changed since")
def put_gateway(body: GatewayIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    t = _tenant(db)
    before = GK.settings_of(t)
    if _stale(body.base_version, before):
        return JSONResponse(CHANGED, status_code=409)
    after = GK.save_settings(t, body.capture, body.pii_mask, body.retention_days, body.payload_retention_days)
    GR._audit(request, db, user, t.id, "update", "ai_gateway_settings", None, "AI gateway settings",
              "Changed the AI gateway settings (Data protection)", before, after)
    db.commit()
    return _page(db, user)


class ObservabilityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_text: StrictBool
    pii_mask: StrictBool
    retention_days: int = Field(..., ge=OK.RETENTION_MIN, le=OK.RETENTION_MAX)
    payload_retention_days: int = Field(..., ge=OK.PAYLOAD_RETENTION_MIN, le=OK.PAYLOAD_RETENTION_MAX)
    data_leak_rule: StrictBool
    base_version: Optional[str] = Field(None, max_length=64)


@router.put("/observability", description="AI Observability's text capture, masking, retention and the data-leak "
                                          "rule; its other rules stay as they are")
def put_observability(body: ObservabilityIn, request: Request, db: Session = Depends(get_db),
                      user=Depends(require_edit)):
    t = _tenant(db)
    if _stale(body.base_version, _observability_fields(t)):
        return JSONResponse(CHANGED, status_code=409)
    before = OK.settings_of(t)
    v = body.model_dump(exclude={"base_version"})
    rules = {**before["rules"], "data_leak": {"enabled": v.pop("data_leak_rule")}}
    try:
        after = OK.save_settings(t, {**before, **v, "rules": rules})
    except ValueError as e:
        raise HTTPException(422, str(e))
    OR._audit(request, db, user, t.id, "update", "ai_observability_settings", None, "AI observability settings",
              "Changed the AI observability settings (Data protection)", before, after)
    db.commit()
    return _page(db, user)


class TestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(..., max_length=TEST_MAX_CHARS)


@router.post("/test", description="Show what CAIVA finds and masks in a text, and what the browser would do. "
                                  "Nothing is stored; hits index into the text sent")
def test_box(body: TestIn, request: Request, db: Session = Depends(get_db), user=Depends(require_view)):
    t = _tenant(db)
    hits = detect.find(body.text)
    found = detect.counts(hits)
    action = detect.browser_action(found, B.policy_of(t)["rules"])
    _audit(request, db, user, t.id, "test", "data_protection_test", None, "Data protection test box",
           f"Tried the data protection test box ({len(body.text)} characters)", after={"counts": found, "action": action})
    db.commit()
    return {"masked": detect.masked(body.text), "hits": hits, "counts": found, "browser_action": action}


# ─── browser protection ──────────────────────────────────────────────────────

class RulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: Action
    card: Action
    cnic: Action
    iban: Action
    ntn: Action
    passport: Action
    ssn: Action
    email: Action


class BrowserIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    rules: RulesIn
    allow_send_anyway: StrictBool
    mask_option: StrictBool
    message: str = Field("", max_length=B.MESSAGE_MAX)
    sites: Literal["all_ai", "listed"]
    extra_sites: List[str] = Field(default_factory=list, max_length=B.MAX_SITES)
    skip_sites: List[str] = Field(default_factory=list, max_length=B.MAX_SITES)
    base_version: Optional[str] = Field(None, max_length=64)


@router.put("/browser", description="Turn browser protection on or off and set what it does per kind. 409 when "
                                    "base_version is sent and the policy changed since")
def put_browser(body: BrowserIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    t = _tenant(db)
    value = body.model_dump(exclude={"base_version"})
    bad = [d for d in value["extra_sites"] + value["skip_sites"] if B.host(d) is None]
    if bad:
        raise HTTPException(422, f"Not a site name: {', '.join(bad[:5])}. Write the host name only, e.g. chatgpt.com.")
    before = B.policy_of(t)
    if _stale(body.base_version, before):
        return JSONResponse(CHANGED, status_code=409)
    after = B.save_policy(t, value)
    _audit(request, db, user, t.id, "update", "data_protection_browser", None, "Browser protection",
           "Changed browser protection", before, after)
    db.commit()
    return _page(db, user)


def key_view(k: DpBrowserKey) -> Dict[str, Any]:
    return {"id": k.id, "name": k.name, "prefix": k.key_prefix, "last4": k.key_last4,
            "state": "revoked" if k.revoked_at else "active", "revoked_at": events.iso(k.revoked_at),
            "last_used_at": events.iso(k.last_used_at), "created_at": events.iso(k.created_at)}


@router.get("/browser/keys")
def list_keys(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db).id
    rows = db.query(DpBrowserKey).filter(DpBrowserKey.tenant_id == tid).order_by(DpBrowserKey.created_at.desc()).all()
    return {"keys": [key_view(k) for k in rows], "can_edit": check_permission(user, db, EDIT)}


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)


@router.post("/browser/keys", status_code=201, description="Create a browser extension key. The answer holds it once")
def create_key(body: KeyIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    t = _tenant(db)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Name the key.")
    raw = B.new_key(t.slug)
    prefix, last4 = OK.display(raw)
    k = DpBrowserKey(tenant_id=t.id, name=name, key_hash=OK.digest(raw), key_prefix=prefix, key_last4=last4,
                     created_by=user.id)
    db.add(k)
    db.flush()
    _audit(request, db, user, t.id, "create", "data_protection_browser_key", k.id, k.name,
           f"Created the browser extension key {k.name}", after={"name": k.name, "prefix": prefix})
    db.commit()
    return {**key_view(k), "key": raw}


@router.post("/browser/keys/{key_id}/revoke", description="Revoke a browser extension key at once (cannot be undone)")
def revoke_key(key_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db).id
    k = db.query(DpBrowserKey).filter(DpBrowserKey.tenant_id == tid, DpBrowserKey.id == key_id).first()
    if k is None:
        raise HTTPException(404, "Key not found")
    if k.revoked_at is None:
        k.revoked_at, k.revoked_by = datetime.utcnow(), user.id
        _audit(request, db, user, tid, "revoke", "data_protection_browser_key", k.id, k.name,
               f"Revoked the browser extension key {k.name}", before={"name": k.name, "prefix": k.key_prefix})
        db.commit()
    return key_view(k)


@router.get("/browser/events", description="What the browser extension blocked, warned about or masked (no text)")
def list_events(days: int = 7, kind: Optional[Literal[tuple(detect.BROWSER_KINDS)]] = None,
                site: Optional[str] = Query(None, max_length=253), action: Optional[Literal[events.ACTIONS]] = None,
                q: Optional[str] = Query(None, max_length=100), page: int = Query(1, ge=1, le=10_000),
                size: int = Query(50, ge=1, le=200), db: Session = Depends(get_db), user=Depends(require_view)):
    if days not in (7, 30, 90):
        raise HTTPException(422, "days is 7, 30 or 90.")
    return events.listing(db, _tenant(db).id, days, kind, site, action, q, page, size)


def extension_dir() -> Path:
    return Path(os.environ.get("DP_EXTENSION_DIR") or EXTENSION_DIR)


def extension_files(root: Path) -> List[Path]:
    """Only the extension's own files: by type, never tests, packages, dotfiles, links, keys or packed builds."""
    out = []
    for folder, dirs, files in os.walk(root):          # followlinks=False: a linked folder is not entered
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ZIP_SKIP_DIRS)
        for name in sorted(files):
            p = Path(folder) / name
            if not name.startswith(".") and p.suffix.lower() in ZIP_TYPES and not p.is_symlink():
                out.append(p)
    return out


@router.get("/browser/extension.zip", description="The CAIVA Data Guard extension (Chrome and Edge) as a zip")
def extension_zip(user=Depends(require_view)):
    root = extension_dir()
    if not root.is_dir():
        raise HTTPException(404, "The browser extension files are not on this server. Ask your CAIVA administrator to "
                                 "copy them there (or set DP_EXTENSION_DIR).")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in extension_files(root):
            z.write(p, (Path("caiva-data-guard") / p.relative_to(root)).as_posix())
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": "attachment; filename=caiva-data-guard.zip"})


def _server_url(request: Request) -> str:
    """The configured public address (FRONTEND_BASE_URL, as sign-in uses), else this request's own base URL; a
    forwarded host header is not trusted for a value admins copy into every browser."""
    base = (os.environ.get("FRONTEND_BASE_URL") or "").strip().rstrip("/") or str(request.base_url).rstrip("/")
    return f"{base}/api"


@router.get("/browser/setup", description="The managed policy an administrator puts in GPO or Intune")
def setup(request: Request, user=Depends(require_view)):
    import json
    url = _server_url(request)
    managed = {"server_url": url, "key": "<paste key>", "device_name": "", "user_email": ""}
    policy = {"3rdparty": {"extensions": {"<extension id>": managed}}}
    return {"server_url_hint": url, "chrome_policy_json": json.dumps(policy, indent=2),
            "edge_policy_json": json.dumps(policy, indent=2),
            "extension_id_note": ("Load the extension once (chrome://extensions or edge://extensions, Developer mode, "
                                  "Load unpacked), copy its ID and put it in place of <extension id>. With Group "
                                  "Policy the same values go under HKLM\\Software\\Policies\\Google\\Chrome\\3rdparty\\"
                                  "extensions\\<extension id>\\policy (Edge: HKLM\\Software\\Policies\\Microsoft\\Edge\\"
                                  "3rdparty\\extensions\\<extension id>\\policy); force-install it with "
                                  "ExtensionInstallForcelist.")}
