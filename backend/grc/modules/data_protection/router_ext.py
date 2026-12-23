"""The browser extension's endpoints: no user sign-in, ``Authorization: Bearer cdp_<slug>.<secret>``; the tenant comes
from the key. The declared size is checked before anything else, then the key (one "invalid key" answer for any
failure). Only failed attempts are counted and limited, per client IP and claimed tenant, so a valid key is never
refused because a revoked one sits behind the same NAT. A valid key then has a call rate and an event rate.

An event never carries text: a field outside the event model (text, value, content...) refuses the whole request
with 422. An event with a bad value (an unknown kind, a site that is not a host name) is skipped and counted.

The extension calls from its service worker with host permission, so it needs no CORS answer from here.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, ValidationError
from starlette.concurrency import run_in_threadpool

from grc.ai_gateway.customer import keys as GK
from grc.modules.ai_observability import keys as OK
from grc.modules.ai_observability.router_ingest import _bump, _wait

from . import browser as B
from . import events
from .models import DpBrowserKey

router = APIRouter(prefix="/data-protection/browser", tags=["Data protection (browser extension)"])
MAX_BODY_BYTES = 256 * 1024
MAX_EVENTS = 100
RPM_PER_KEY = 3000                 # calls per key per minute; one key usually serves every browser of the organization
EVENTS_PER_KEY_PER_MINUTE = 600    # events across batches
FAILS_PER_SOURCE = 30              # failed keys per (client IP, claimed tenant) per minute, then 429
LAST_USED_EVERY_SECONDS = 300


def _cap(n: int):
    return BeforeValidator(lambda v: v.strip()[:n] if isinstance(v, str) else v)


def _host(v: str) -> str:
    h = B.host(v)
    if h is None:
        raise ValueError("site is a host name only")
    return h


def _utc(v: datetime) -> datetime:
    return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v


Kind = Literal["secret", "card", "cnic", "iban", "ntn", "passport", "ssn", "email"]


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    at: Annotated[datetime, AfterValidator(_utc)]
    site: Annotated[str, Field(max_length=253), AfterValidator(_host)]
    kinds: Dict[Kind, Annotated[int, Field(ge=0, le=10_000)]]
    action: Literal["blocked", "warned", "masked", "sent_anyway", "cancelled"]
    trigger: Literal["paste", "send", "drop"]
    too_large: StrictBool = False                 # "Too large to check": kinds is {}
    device: Annotated[Optional[str], _cap(120)] = None
    user: Annotated[Optional[str], _cap(200)] = None
    browser: Annotated[Optional[str], _cap(60)] = None
    ext_version: Annotated[Optional[str], _cap(20)] = None


FIELDS = frozenset(EventIn.model_fields)


@dataclass
class Caller:
    slug: str
    tenant_id: int
    key_id: int


def _fail(status: int, message: str, **headers: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=headers or None)


def _authenticate(authorization: Optional[str]) -> Optional[Caller]:
    """The key's tenant, or None for any failure (missing, malformed, unknown tenant, unknown or revoked key).
    Marks the key used at most every few minutes."""
    raw = B.presented(authorization)
    if raw is None:
        return None
    slug = B.slug_of(raw)
    db = GK.open_session(slug)
    if db is None:
        return None
    try:
        k = db.query(DpBrowserKey).filter(DpBrowserKey.key_hash == OK.digest(raw)).first()
        if k is None or k.revoked_at is not None:
            return None
        now = datetime.utcnow()
        if k.last_used_at is None or (now - k.last_used_at).total_seconds() > LAST_USED_EVERY_SECONDS:
            k.last_used_at = now
            db.commit()
        return Caller(slug, k.tenant_id, k.id)
    finally:
        db.close()


def _claimed_slug(authorization: Optional[str]) -> str:
    raw = B.presented(authorization)
    return B.slug_of(raw) if raw else "-"


async def _caller(request: Request):
    """(Caller, None) or (None, the error answer). The key is checked first; only a failure is counted."""
    auth = request.headers.get("authorization")
    c = await run_in_threadpool(_authenticate, auth)
    if c is None:
        ip = request.client.host if request.client else "unknown"
        if _bump(f"dp:f:{ip}:{_claimed_slug(auth)}") > FAILS_PER_SOURCE:
            return None, _fail(429, "too many failed keys; retry later", **{"Retry-After": str(_wait())})
        return None, _fail(401, "invalid key", **{"WWW-Authenticate": "Bearer"})
    if _bump(f"dp:{c.slug}:{c.key_id}") > RPM_PER_KEY:
        return None, _fail(429, "rate limit: too many calls this minute", **{"Retry-After": str(_wait())})
    return c, None


def _policy(c: Caller) -> dict:
    db = GK.open_session(c.slug)
    try:
        return B.extension_policy(GK.tenant_row(db))
    finally:
        db.close()


@router.get("/policy", description="The browser policy for the extension (key auth)")
async def policy(request: Request):
    request.state.audit_explicit = True          # machine traffic: no generic audit row per call
    c, err = await _caller(request)
    if err:
        return err
    return await run_in_threadpool(_policy, c)


def _store(c: Caller, batch: List[dict]) -> int:
    db = GK.open_session(c.slug)
    try:
        n = events.store(db, c.tenant_id, c.key_id, batch)
        events.purge(db, c.slug, c.tenant_id)
        return n
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _parse(body: bytes) -> Tuple[Optional[List[dict]], int, Optional[str]]:
    """(valid events, skipped, refusal). A refusal (bad JSON, not {events: [...]}, too many, an unknown field) never
    names the input: a field name could be the text itself."""
    try:
        data = json.loads(body)
    except ValueError:
        return None, 0, "The body is not JSON."
    if not isinstance(data, dict) or set(data) != {"events"} or not isinstance(data["events"], list):
        return None, 0, 'The body is {"events": [...]}.'
    items = data["events"]
    if len(items) > MAX_EVENTS:
        return None, 0, f"At most {MAX_EVENTS} events per batch."
    if any(not isinstance(e, dict) or not set(e) <= FIELDS for e in items):
        return None, 0, "An event has a field that is not accepted. Events never carry text."
    good: List[dict] = []
    for e in items:
        try:
            good.append(EventIn.model_validate(e).model_dump())
        except ValidationError:
            pass
    return good, len(items) - len(good), None


@router.post("/events", description="A batch of the extension's decisions (key auth, at most 100, never text)")
async def post_events(request: Request):
    request.state.audit_explicit = True
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
        return _fail(413, "The body is larger than 256 KB.")
    c, err = await _caller(request)
    if err:
        return err
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _fail(413, "The body is larger than 256 KB.")
    good, skipped, refusal = _parse(body)
    if refusal:
        return _fail(422, refusal)
    if good and _bump(f"dp:ev:{c.slug}:{c.key_id}", len(good)) > EVENTS_PER_KEY_PER_MINUTE:
        return _fail(429, "rate limit: too many events this minute", **{"Retry-After": str(_wait())})
    stored = await run_in_threadpool(_store, c, good) if good else 0
    return {"stored": stored, "skipped": skipped + len(good) - stored}     # skipped: invalid, or past the retention
