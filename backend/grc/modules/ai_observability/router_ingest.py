"""OTLP/HTTP receiver (/otel/v1/{traces,logs,metrics}; https://<host>/api/otel/v1/... behind nginx).

Order of checks, all before the body is read: the declared size (Content-Length), the caller's recent failed-key
count (per client IP and per tenant slug: 429 before any key lookup), the ingest key (Bearer, or Basic with the key
as the password; one "invalid key" answer for every failure; a failed key or unknown tenant is remembered for a
minute), the key's batch rate limit. The body is then read with a running 10 MB cap, inflated (gzip) under the same
cap, counted against the key's bytes-per-minute limit and decoded (protobuf or JSON); a malformed or too-deep body
is a 400. The OTLP success answer is an empty Export*ServiceResponse.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import keys as K
from .otlp import KINDS, MAX_BODY_BYTES, OtlpError, decode, inflate

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/otel/v1", tags=["AI observability (OTLP ingest)"])
_local_windows: Dict[Tuple[str, int], int] = {}
_negative: Dict[str, float] = {}                    # failed key digest / unknown slug -> expiry (epoch seconds)
NEGATIVE_TTL = 60
NEGATIVE_MAX = 10_000
FAILS_PER_IP = 30                                   # failed keys per client IP per minute, then 429
FAILS_PER_SLUG = 100                                # failed keys per tenant slug per minute, then 429
BYTES_PER_MINUTE = 64 * 1024 * 1024                 # inflated bytes per key per minute


@dataclass
class Caller:
    slug: str
    tenant_id: int
    key_id: int
    rpm: int


def _invalid() -> JSONResponse:
    return JSONResponse({"error": "invalid ingest key"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})


def _fail(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _request_slug(request: Request) -> Optional[str]:
    if request.headers.get("x-tenant-slug"):
        return request.headers["x-tenant-slug"].strip().lower() or None
    return getattr(request.state, "tenant_slug", None) if getattr(request.state, "subdomain", None) else None


def _remembered(name: str) -> bool:
    exp = _negative.get(name)
    if exp is None:
        return False
    if exp < time.time():
        _negative.pop(name, None)
        return False
    return True


def _remember(name: str) -> None:
    if len(_negative) >= NEGATIVE_MAX:
        _negative.clear()                           # shortcut: drop all rather than track ages; it only saves lookups
    _negative[name] = time.time() + NEGATIVE_TTL


def authenticate(authorization: Optional[str], request_slug: Optional[str]) -> Optional[Caller]:
    """The key's tenant and limits, or None for any failure (missing, malformed, unknown, revoked, other tenant)."""
    from grc.ai_gateway.customer.keys import open_session
    raw = K.presented(authorization)
    if raw is None:
        return None
    slug = K.slug_of(raw)
    if request_slug and request_slug != slug:
        return None
    digest = K.digest(raw)
    if _remembered(f"slug:{slug}") or _remembered(digest):
        return None
    db = open_session(slug)
    if db is None:
        _remember(f"slug:{slug}")
        return None
    try:
        k = K.find(db, raw)
        if k is None:
            _remember(digest)
            return None
        return Caller(slug, k.tenant_id, k.id, k.rpm_limit or K.DEFAULT_RPM)
    finally:
        db.close()


def _bump(name: str, amount: int = 1) -> int:
    """Add to a per-minute counter and return it (amount 0 reads it). Redis fixed window shared by every API worker
    (the gateway's client); when Redis is down, a per-process window."""
    from grc.ai_gateway.customer import limits
    minute = int(time.time() // 60)
    r = limits._redis()
    if r is not None:
        try:
            w = f"aiobs:{name}:{minute}"
            pipe = r.pipeline()
            pipe.incrby(w, amount)
            pipe.expire(w, 120)
            n, _ = pipe.execute()
            return int(n)
        except Exception:  # noqa: BLE001
            limits._redis_failed()
    # shortcut: per-process count while Redis is down (N workers allow N x the limit); Redis is the real limiter
    for k in [k for k in _local_windows if k[1] != minute]:
        _local_windows.pop(k, None)
    w = (name, minute)
    _local_windows[w] = _local_windows.get(w, 0) + amount
    return _local_windows[w]


def _wait() -> int:
    return 60 - int(time.time()) % 60 or 1


def over_rate(c: Caller) -> Optional[int]:
    """None when the batch may go ahead, else seconds to wait (batches per key per minute)."""
    return _wait() if _bump(f"{c.slug}:{c.key_id}") > c.rpm else None     # key ids repeat across tenant databases


def over_bytes(c: Caller, n: int) -> Optional[int]:
    return _wait() if _bump(f"b:{c.slug}:{c.key_id}", n) > BYTES_PER_MINUTE else None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _claimed_slug(authorization: Optional[str]) -> Optional[str]:
    raw = K.presented(authorization)
    return K.slug_of(raw) if raw else None


def too_many_failures(ip: str, slug: Optional[str]) -> bool:
    return _bump(f"f:ip:{ip}", 0) >= FAILS_PER_IP or bool(slug and _bump(f"f:slug:{slug}", 0) >= FAILS_PER_SLUG)


def count_failure(ip: str, slug: Optional[str]) -> None:
    _bump(f"f:ip:{ip}")
    if slug:
        _bump(f"f:slug:{slug}")


async def _read(request: Request) -> bytes:
    body, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise OtlpError(413, "The body is larger than 10 MB.")
        body.append(chunk)
    return b"".join(body)


def _store(c: Caller, stream: Optional[str], kind: str, data: dict) -> Dict[str, int]:
    from grc.ai_gateway.customer.keys import open_session
    from .service import store_batch
    db = open_session(c.slug)
    if db is None:
        raise RuntimeError("tenant database unavailable")
    try:
        return store_batch(db, c.tenant_id, c.key_id, stream, kind, data)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post("/{kind}", description="OTLP/HTTP export (traces, logs or metrics), protobuf or JSON")
async def export(kind: str, request: Request):
    if kind not in KINDS:
        raise HTTPException(404, "Not found")
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isdigit():
            return _fail(400, "Invalid Content-Length.")
        if int(declared) > MAX_BODY_BYTES:
            return _fail(413, "The body is larger than 10 MB.")
    auth, ip = request.headers.get("authorization"), _client_ip(request)
    slug = _claimed_slug(auth)
    if too_many_failures(ip, slug):
        return JSONResponse({"error": "too many failed ingest keys; retry later"}, status_code=429,
                            headers={"Retry-After": str(_wait())})
    caller = await run_in_threadpool(authenticate, auth, _request_slug(request))
    if caller is None:
        count_failure(ip, slug)
        return _invalid()
    wait = over_rate(caller)
    if wait:
        return JSONResponse({"error": "rate limit: too many export batches this minute"}, status_code=429,
                            headers={"Retry-After": str(wait)})
    ctype = request.headers.get("content-type")
    try:
        body = inflate(await _read(request), request.headers.get("content-encoding"))
        wait = over_bytes(caller, len(body))
        if wait:
            return JSONResponse({"error": "rate limit: too many bytes this minute"}, status_code=429,
                                headers={"Retry-After": str(wait)})
        data = decode(kind, ctype, body)
    except OtlpError as e:
        return _fail(e.status, str(e))
    stream = (request.headers.get("stream-name") or "").strip()[:64] or None
    try:
        await run_in_threadpool(_store, caller, stream, kind, data)
    except RecursionError:
        return _fail(400, "The body is nested too deeply.")
    except Exception:  # noqa: BLE001 - retryable for the exporter; details only in the server log
        logger.exception("AI observability: %s batch for tenant %s not stored", kind, caller.slug)
        return _fail(503, "The batch could not be stored; retry later.")
    if (ctype or "").startswith("application/x-protobuf"):
        return Response(b"", media_type="application/x-protobuf")
    return JSONResponse({})
