"""The customer AI gateway's OpenAI-compatible API (/ai-gateway/v1; https://<host>/api/ai-gateway/v1 behind nginx).
Auth is the virtual key only (``Authorization: Bearer cvk_...``); no CAIVA session. Optional ``X-User`` header: the
app's end user, stored in the request log, with the calling PC's address (callers.client_ip).

The body is read here with a running 8 MB cap (a larger Content-Length is refused before reading) and handed on as
bytes: the proxy checks the key before it parses the JSON."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from . import callers, proxy

router = APIRouter(prefix="/ai-gateway/v1", tags=["AI gateway (OpenAI-compatible)"])
MAX_BODY_BYTES = 8 * 1024 * 1024


def _request_slug(request: Request) -> Optional[str]:
    """The tenant the request itself names (subdomain or X-Tenant-Slug), never the server's default tenant: a
    key must then belong to it."""
    if request.headers.get("x-tenant-slug"):
        return request.headers["x-tenant-slug"].strip().lower() or None
    return getattr(request.state, "tenant_slug", None) if getattr(request.state, "subdomain", None) else None


def _user(x_user: Optional[str]) -> Optional[str]:
    return x_user.strip()[:200] or None if x_user else None


def _too_large() -> "proxy.GatewayError":
    return proxy.GatewayError(413, "request_too_large", "The request body is larger than 8 MB.")


async def _body(request: Request) -> bytes:
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > MAX_BODY_BYTES:
        raise _too_large()
    buf = bytearray()
    async for chunk in request.stream():       # a running cap: chunked bodies have no Content-Length
        buf += chunk
        if len(buf) > MAX_BODY_BYTES:
            raise _too_large()
    return bytes(buf)


async def _run(request: Request, fn, authorization, x_user):
    try:
        raw = await _body(request)
    except proxy.GatewayError as e:
        return proxy.error_response(e, proxy.new_rid())
    return await fn(authorization, _request_slug(request), _user(x_user), raw, client_ip=callers.client_ip(request))


@router.post("/chat/completions", description="OpenAI chat completions (stream and non-stream)")
async def chat_completions(request: Request, authorization: Optional[str] = Header(default=None),
                           x_user: Optional[str] = Header(default=None)):
    return await _run(request, proxy.chat, authorization, x_user)


@router.post("/embeddings", description="OpenAI embeddings (OpenAI-family routes)")
async def embeddings(request: Request, authorization: Optional[str] = Header(default=None),
                     x_user: Optional[str] = Header(default=None)):
    return await _run(request, proxy.embeddings, authorization, x_user)


@router.get("/models", description="The routes this key may use")
async def list_models(request: Request, authorization: Optional[str] = Header(default=None),
                      x_user: Optional[str] = Header(default=None)) -> JSONResponse:
    return await proxy.models(authorization, _request_slug(request), _user(x_user), client_ip=callers.client_ip(request))
