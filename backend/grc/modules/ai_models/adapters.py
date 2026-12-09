"""One way to call any connected model (plan §8.21): LLM evaluations (F17) and the customer AI gateway (F18) both
call ``chat`` / ``list_models`` with an AiModelConnection and never talk to a provider themselves.

Two wire families, httpx only (no litellm, no vendor SDK):
- OpenAI chat completions: openai, mistral, xai, gemini (its OpenAI-compatible endpoint), ollama (/v1), LM Studio /
  vLLM / LocalAI (openai_compatible), Hugging Face TGI (/v1), and azure_openai (deployment URL, ``api-key`` header).
- Anthropic Messages API (anthropic).

``chat(conn, messages, *, model, temperature=None, max_tokens=None, tools=None, stream=False, timeout=60)``
  messages / tools: OpenAI chat format (role system|user|assistant|tool; tools [{"type": "function", ...}]); they
  are translated for Anthropic. stream=False -> the normalised result (blocking, safe in Celery / a threadpool):
    {"text": str, "finish_reason": "stop"|"length"|"tool_calls"|"content_filter"|<provider's own>|None,
     "usage": {"input": int|None, "output": int|None}, "latency_ms": int, "raw_model": str|None,
     "tool_calls": [{"id", "name", "arguments": <JSON text>}]}
  stream=True -> an async iterator of events:
    {"type": "delta", "text": str}
    {"type": "tool_call", "index": int, "id": str|None, "name": str|None, "arguments_delta": str}
    {"type": "done", <every key of the result above>, "ttft_ms": int|None}   (always last)
``list_models(conn, *, timeout=15) -> [model ids]``.
``embed(conn, inputs, *, model, dimensions=None, timeout=60) -> {vectors, usage, latency_ms, raw_model}`` (OpenAI
family and Azure OpenAI only; the customer AI gateway's /v1/embeddings).
Both raise ModelCallError (kind, status, retry_after; the message is safe to show and never holds the key).

Every connection goes through the Help Desk AI egress check (rca.ai.egress): link-local / metadata / unspecified
addresses always refused, loopback only when the server allows it, other non-public addresses only when the
connection has allow_private_network; no redirects, nothing from the server's environment. A 429 with a
Retry-After of at most MAX_RETRY_AFTER_S is retried up to MAX_RETRIES times; anything else is raised at once.
"""
from __future__ import annotations

import email.utils
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import quote

import anyio
import httpx

from grc.modules.helpdesk_native.rca.ai import egress
from grc.modules.helpdesk_native.rca.ai.client import _STATUS, _detail, _openai_shaped, _refusal

from .models import KeyUnreadable

PROVIDERS = {"openai": "OpenAI", "azure_openai": "Azure OpenAI", "anthropic": "Anthropic", "gemini": "Google Gemini",
             "mistral": "Mistral AI", "xai": "xAI", "ollama": "Ollama", "openai_compatible": "OpenAI-compatible endpoint",
             "huggingface_tgi": "Hugging Face TGI"}
DEFAULT_URLS = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com",
                "gemini": "https://generativelanguage.googleapis.com/v1beta/openai", "mistral": "https://api.mistral.ai/v1",
                "xai": "https://api.x.ai/v1"}
SELF_HOSTED = ("ollama", "openai_compatible", "huggingface_tgi")   # may take no key; may be plain http
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_MAX_TOKENS = 1024        # the Messages API requires max_tokens; used when the caller gives none
MAX_RETRIES = 2
MAX_RETRY_AFTER_S = 20.0
DEFAULT_TIMEOUT_S = 60.0
MAX_LISTED = 500
_AZURE_NEW_API = "2024-09-01"      # from here Azure takes max_completion_tokens and stream_options
_STREAM_USAGE = ("openai", "xai", "ollama", "openai_compatible")   # accept stream_options.include_usage (+ new Azure)
_ANTHROPIC_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls",
                     "refusal": "content_filter"}
_KINDS = {400: "bad_request", 401: "auth", 403: "forbidden", 404: "not_found", 408: "timeout", 413: "bad_request",
          422: "bad_request", 429: "rate_limited"}
GENERIC = ("The service did not answer like the chosen provider's API: check the address, the model, the key and the "
           "network path. The server's log has the details.")

logger = logging.getLogger(__name__)


class ModelCallError(Exception):
    """kind: refused | auth | forbidden | not_found | rate_limited | bad_request | upstream | timeout | network |
    bad_response | unsupported. The message is safe to show: never the key, nothing from a service that does not
    answer like the provider's API (so the Test button cannot map a network)."""

    def __init__(self, kind: str, message: str, *, status: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(message)
        self.kind, self.status, self.retry_after = kind, status, retry_after


# ─── HTTP (tests swap these two for an httpx.MockTransport) ──────────────────

def _client(conn: Any, timeout: float) -> httpx.Client:
    return egress.http_client(timeout, private_ok=bool(conn.allow_private_network))


def _aclient(conn: Any, timeout: float) -> httpx.AsyncClient:
    return egress.async_http_client(timeout, private_ok=bool(conn.allow_private_network))


def _key(conn: Any) -> Optional[str]:
    secret = getattr(conn, "secret", None)
    try:
        return secret() if callable(secret) else None
    except KeyUnreadable as exc:
        raise ModelCallError("auth", str(exc)) from exc


def _azure_new(conn: Any) -> bool:
    return (conn.api_version or "") >= _AZURE_NEW_API


_PATHS = {"chat": "chat/completions", "models": "models", "embeddings": "embeddings"}


def _endpoint(conn: Any, what: str, model: Optional[str] = None):
    """(url, headers, params) for "chat", "models" or "embeddings" (OpenAI family only)."""
    key, base, p = _key(conn), conn.base_url.rstrip("/"), conn.provider
    if not key and p not in SELF_HOSTED:     # e.g. its key was removed: never send a blank one
        raise ModelCallError("auth", "This connection has no API key saved: enter one.")
    if p == "anthropic":
        return (f"{base}/v1/messages" if what == "chat" else f"{base}/v1/models",
                {"x-api-key": key or "", "anthropic-version": ANTHROPIC_VERSION}, {})
    if p == "azure_openai":
        url = f"{base}/openai/deployments/{quote(model or '', safe='')}/{_PATHS[what]}" if what != "models" else ""
        return url, {"api-key": key or ""}, {"api-version": conn.api_version}
    return f"{base}/{_PATHS[what]}", {"Authorization": f"Bearer {key}"} if key else {}, {}


# ─── errors and retries ──────────────────────────────────────────────────────

def _retry_after(headers: httpx.Headers) -> Optional[float]:
    ms = headers.get("retry-after-ms")
    if ms:
        try:
            return max(0.0, float(ms) / 1000)
        except ValueError:
            pass
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _error(resp: httpx.Response, key: Optional[str]) -> ModelCallError:
    status = resp.status_code
    try:
        body = resp.json()
    except ValueError:
        body = None
    inner = body.get("error") if isinstance(body, dict) else None
    shaped = body if _openai_shaped(body) else inner if _openai_shaped(inner) else None
    kind = "bad_response" if status < 400 else _KINDS.get(status, "upstream" if status >= 500 else "bad_request")
    logger.warning("AI model call failed", extra={"status": status, "kind": kind, "provider_shaped": shaped is not None})
    if shaped is None:
        message = GENERIC
    else:
        head = _STATUS.get(status, f"The service failed ({status})")
        detail = "" if status in (401, 403) else _detail(shaped["message"], key)
        message = head + (f" ({status})" if status in _STATUS else "") + (f": {detail}" if detail else ".")
    return ModelCallError(kind, message, status=status, retry_after=_retry_after(resp.headers) if status == 429 else None)


def _transport_error(exc: Exception) -> ModelCallError:
    if isinstance(exc, httpx.TimeoutException):
        return ModelCallError("timeout", "The service did not answer in time.")
    refusal = _refusal(exc)
    logger.warning("AI model call could not connect", extra={"error": type(exc).__name__, "refused": bool(refusal)})
    if refusal is not None:
        return ModelCallError("refused", f"CAIVA may not connect to this address: {refusal}.")
    return ModelCallError("network", "The service could not be reached: check the address and the network path.")


def _retry(err: ModelCallError, attempt: int) -> bool:
    return (err.kind == "rate_limited" and err.retry_after is not None and err.retry_after <= MAX_RETRY_AFTER_S
            and attempt < MAX_RETRIES)


def _sleep(seconds: float) -> None:   # tests replace it
    time.sleep(seconds)


def _send(do, key: Optional[str]) -> httpx.Response:
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = do()
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from exc
        if resp.status_code < 300:
            return resp
        err = _error(resp, key)
        if not _retry(err, attempt):
            raise err
        _sleep(err.retry_after)
    raise AssertionError("unreachable")


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError as exc:
        raise ModelCallError("bad_response", GENERIC, status=resp.status_code) from exc


# ─── request bodies ──────────────────────────────────────────────────────────

def _text(content: Any) -> str:
    if content is None or isinstance(content, str):
        return content or ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if not (isinstance(part, dict) and part.get("type") == "text"):
                raise ModelCallError("unsupported", "Only text message parts can be sent to Anthropic here.")
            parts.append(part.get("text") or "")
        return "".join(parts)
    raise ModelCallError("bad_request", "A message's content must be text.")


def _anthropic_body(messages: List[dict], model: str, temperature, max_tokens, tools, stream: bool) -> dict:
    system, out = [], []
    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            system.append(_text(m.get("content")))
            continue
        if role == "tool":
            out.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": m.get("tool_call_id"),
                                                     "content": _text(m.get("content"))}]})
            continue
        text = _text(m.get("content"))
        blocks: List[dict] = [{"type": "text", "text": text}] if text else []
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError as exc:
                raise ModelCallError("bad_request", "A tool call's arguments are not JSON.") from exc
            blocks.append({"type": "tool_use", "id": tc.get("id"), "name": fn.get("name"), "input": args})
        out.append({"role": role, "content": blocks})
    body: Dict[str, Any] = {"model": model, "max_tokens": max_tokens or ANTHROPIC_MAX_TOKENS, "messages": out}
    if system:
        body["system"] = "\n\n".join(s for s in system if s)
    if temperature is not None:
        body["temperature"] = temperature
    if tools:
        body["tools"] = [{"name": f.get("name"), "description": f.get("description") or "",
                          "input_schema": f.get("parameters") or {"type": "object", "properties": {}}}
                         for f in ((t.get("function") or {}) for t in tools if t.get("type") == "function")]
    if stream:
        body["stream"] = True
    return body


def _openai_body(conn: Any, messages: List[dict], model: str, temperature, max_tokens, tools, stream: bool) -> dict:
    p = conn.provider
    body: Dict[str, Any] = {"messages": messages}
    if p != "azure_openai":       # Azure: the deployment in the URL is the model
        body["model"] = model
    if temperature is not None:
        body["temperature"] = temperature
    if max_tokens is not None:     # OpenAI's newer models refuse max_tokens
        new = p == "openai" or (p == "azure_openai" and _azure_new(conn))
        body["max_completion_tokens" if new else "max_tokens"] = max_tokens
    if tools:
        body["tools"] = tools
    if stream:
        body["stream"] = True
        if p in _STREAM_USAGE or (p == "azure_openai" and _azure_new(conn)):
            body["stream_options"] = {"include_usage": True}
    return body


def _prepare(conn: Any, messages: List[dict], model: str, temperature, max_tokens, tools, stream: bool):
    if conn.provider not in PROVIDERS:
        raise ModelCallError("unsupported", "This connection's provider is not supported.")
    if not isinstance(model, str) or not model.strip():
        raise ModelCallError("bad_request", "Choose a model.")
    if not isinstance(messages, list) or not all(isinstance(m, dict) and m.get("role") for m in messages):
        raise ModelCallError("bad_request", "Messages are a list of {role, content}.")
    url, headers, params = _endpoint(conn, "chat", model)
    body = (_anthropic_body(messages, model, temperature, max_tokens, tools, stream) if conn.provider == "anthropic"
            else _openai_body(conn, messages, model, temperature, max_tokens, tools, stream))
    return url, headers, params, body


# ─── answers ─────────────────────────────────────────────────────────────────

def _int(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _openai_usage(u: Any) -> Dict[str, Optional[int]]:
    u = u if isinstance(u, dict) else {}
    return {"input": _int(u.get("prompt_tokens")), "output": _int(u.get("completion_tokens"))}


def _anthropic_input(u: dict) -> Optional[int]:
    parts = [_int(u.get(k)) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
    return None if parts[0] is None else sum(p or 0 for p in parts)


def _openai_result(data: Any) -> dict:
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ModelCallError("bad_response", GENERIC)
    msg = choices[0].get("message") if isinstance(choices[0].get("message"), dict) else {}
    calls = [{"id": t.get("id"), "name": (t.get("function") or {}).get("name"),
              "arguments": (t.get("function") or {}).get("arguments") or ""}
             for t in msg.get("tool_calls") or [] if isinstance(t, dict)]
    content = msg.get("content")
    return {"text": content if isinstance(content, str) else "", "finish_reason": choices[0].get("finish_reason"),
            "usage": _openai_usage(data.get("usage")), "raw_model": data.get("model"), "tool_calls": calls}


def _anthropic_result(data: Any) -> dict:
    blocks = data.get("content") if isinstance(data, dict) else None
    if not isinstance(blocks, list):
        raise ModelCallError("bad_response", GENERIC)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    stop = data.get("stop_reason")
    return {"text": "".join(b.get("text") or "" for b in blocks if isinstance(b, dict) and b.get("type") == "text"),
            "finish_reason": _ANTHROPIC_FINISH.get(stop, stop),
            "usage": {"input": _anthropic_input(usage), "output": _int(usage.get("output_tokens"))},
            "raw_model": data.get("model"),
            "tool_calls": [{"id": b.get("id"), "name": b.get("name"), "arguments": json.dumps(b.get("input") or {})}
                           for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]}


# ─── streams ─────────────────────────────────────────────────────────────────

def _chunk(data: str) -> dict:
    try:
        chunk = json.loads(data)
    except ValueError as exc:
        raise ModelCallError("bad_response", GENERIC) from exc
    if not isinstance(chunk, dict):
        raise ModelCallError("bad_response", GENERIC)
    err = chunk.get("error")
    if err is not None:            # an error sent inside the stream (OpenAI-family or Anthropic "error" event)
        shaped = err if _openai_shaped(err) else None
        raise ModelCallError("upstream", "The service failed while answering" + (
            f": {_detail(shaped['message'], None)}" if shaped else "."))
    return chunk


class _OpenAIStream:
    def __init__(self) -> None:
        self.text: List[str] = []
        self.finish = self.model = None
        self.usage: Dict[str, Optional[int]] = {"input": None, "output": None}
        self.tools: Dict[int, dict] = {}

    def feed(self, data: str) -> List[dict]:
        if data.strip() == "[DONE]":
            return []
        chunk, out = _chunk(data), []
        self.model = chunk.get("model") or self.model
        if isinstance(chunk.get("usage"), dict):
            self.usage = _openai_usage(chunk["usage"])
        for c in chunk.get("choices") or []:
            d = c.get("delta") if isinstance(c, dict) and isinstance(c.get("delta"), dict) else {}
            if isinstance(d.get("content"), str) and d["content"]:
                self.text.append(d["content"])
                out.append({"type": "delta", "text": d["content"]})
            for t in d.get("tool_calls") or []:
                i, fn = t.get("index", 0), t.get("function") or {}
                cur = self.tools.setdefault(i, {"id": None, "name": None, "arguments": ""})
                cur["id"], cur["name"] = t.get("id") or cur["id"], fn.get("name") or cur["name"]
                cur["arguments"] += fn.get("arguments") or ""
                out.append({"type": "tool_call", "index": i, "id": t.get("id"), "name": fn.get("name"),
                            "arguments_delta": fn.get("arguments") or ""})
            if isinstance(c, dict) and c.get("finish_reason"):
                self.finish = c["finish_reason"]
        return out

    def result(self) -> dict:
        return {"text": "".join(self.text), "finish_reason": self.finish, "usage": self.usage, "raw_model": self.model,
                "tool_calls": [self.tools[i] for i in sorted(self.tools)]}


class _AnthropicStream(_OpenAIStream):
    def feed(self, data: str) -> List[dict]:
        ev = _chunk(data)
        kind, out = ev.get("type"), []
        if kind == "message_start":
            m = ev.get("message") or {}
            self.model, u = m.get("model"), m.get("usage") or {}
            self.usage = {"input": _anthropic_input(u), "output": _int(u.get("output_tokens"))}
        elif kind == "content_block_start":
            block, i = ev.get("content_block") or {}, ev.get("index", 0)
            if block.get("type") == "tool_use":
                self.tools[i] = {"id": block.get("id"), "name": block.get("name"), "arguments": ""}
                out.append({"type": "tool_call", "index": i, "id": block.get("id"), "name": block.get("name"),
                            "arguments_delta": ""})
            elif block.get("type") == "text" and block.get("text"):
                self.text.append(block["text"])
                out.append({"type": "delta", "text": block["text"]})
        elif kind == "content_block_delta":
            d, i = ev.get("delta") or {}, ev.get("index", 0)
            if d.get("type") == "text_delta" and d.get("text"):
                self.text.append(d["text"])
                out.append({"type": "delta", "text": d["text"]})
            elif d.get("type") == "input_json_delta" and i in self.tools:
                self.tools[i]["arguments"] += d.get("partial_json") or ""
                out.append({"type": "tool_call", "index": i, "id": None, "name": None,
                            "arguments_delta": d.get("partial_json") or ""})
        elif kind == "message_delta":
            stop = (ev.get("delta") or {}).get("stop_reason")
            self.finish = _ANTHROPIC_FINISH.get(stop, stop) or self.finish
            u = ev.get("usage") or {}
            if _int(u.get("output_tokens")) is not None:      # cumulative
                self.usage = {**self.usage, "output": u["output_tokens"]}
            if _anthropic_input(u) is not None:
                self.usage = {**self.usage, "input": _anthropic_input(u)}
        return out


async def _sse(resp: httpx.Response) -> AsyncIterator[str]:
    """The data of each server-sent event (multi-line data joined with newlines)."""
    data: List[str] = []
    async for line in resp.aiter_lines():
        if not line:
            if data:
                yield "\n".join(data)
                data = []
        elif line.startswith("data:"):
            value = line[5:]
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        yield "\n".join(data)


def _record(conn: Any, model: str, out: Optional[dict], error: Optional[BaseException], started: float,
            api_family: str = "chat_completions", context: Any = None) -> None:
    """Keep the call with the tenant's AI usage (Administration > AI usage), billed to this connection."""
    from grc.services import ai_usage
    ai_usage.record_connection_call(conn, model, usage=(out or {}).get("usage"), raw_model=(out or {}).get("raw_model"),
                                    error=error, duration_ms=round((time.monotonic() - started) * 1000),
                                    api_family=api_family, context=context)


async def _stream(conn: Any, messages: List[dict], model: str, temperature, max_tokens, tools,
                  timeout: float, context: Any = None) -> AsyncIterator[dict]:
    url, headers, params, body = _prepare(conn, messages, model, temperature, max_tokens, tools, stream=True)
    started = time.monotonic()
    try:
        async for event in _stream_events(conn, url, headers, params, body, timeout, started):
            if event["type"] == "done":
                await anyio.to_thread.run_sync(lambda: _record(conn, model, event, None, started, context=context))
            yield event
    except ModelCallError as exc:
        await anyio.to_thread.run_sync(lambda: _record(conn, model, None, exc, started, context=context))
        raise


async def _stream_events(conn: Any, url, headers, params, body, timeout: float, started: float) -> AsyncIterator[dict]:
    key = _key(conn)
    async with _aclient(conn, timeout) as client:
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = await client.send(client.build_request("POST", url, headers=headers, params=params, json=body),
                                         stream=True)
            except httpx.HTTPError as exc:
                raise _transport_error(exc) from exc
            if resp.status_code < 300:
                break
            await resp.aread()
            await resp.aclose()
            err = _error(resp, key)
            if not _retry(err, attempt):
                raise err
            await anyio.sleep(err.retry_after)
        parser = _AnthropicStream() if conn.provider == "anthropic" else _OpenAIStream()
        ttft = None
        try:
            async for data in _sse(resp):
                for event in parser.feed(data):
                    if ttft is None and event["type"] in ("delta", "tool_call"):
                        ttft = round((time.monotonic() - started) * 1000)
                    yield event
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from exc
        finally:
            await resp.aclose()
        yield {"type": "done", **parser.result(), "latency_ms": round((time.monotonic() - started) * 1000),
               "ttft_ms": ttft}


# ─── the interface ───────────────────────────────────────────────────────────

def chat(conn: Any, messages: List[dict], *, model: str, temperature: Optional[float] = None,
         max_tokens: Optional[int] = None, tools: Optional[List[dict]] = None, stream: bool = False,
         timeout: float = DEFAULT_TIMEOUT_S):
    """One chat completion (see the module docstring for the shapes). Raises ModelCallError."""
    if stream:
        from grc.services import ai_usage
        return _stream(conn, messages, model, temperature, max_tokens, tools, timeout, ai_usage.current_context())
    url, headers, params, body = _prepare(conn, messages, model, temperature, max_tokens, tools, stream=False)
    key = _key(conn)
    started = time.monotonic()
    try:
        with _client(conn, timeout) as client:
            data = _json(_send(lambda: client.post(url, headers=headers, params=params, json=body), key))
        result = _anthropic_result(data) if conn.provider == "anthropic" else _openai_result(data)
    except ModelCallError as exc:
        _record(conn, model, None, exc, started)
        raise
    out = {**result, "latency_ms": round((time.monotonic() - started) * 1000)}
    _record(conn, model, out, None, started)
    return out


def embed(conn: Any, inputs: List[str], *, model: str, dimensions: Optional[int] = None,
          timeout: float = DEFAULT_TIMEOUT_S) -> dict:
    """Embeddings, OpenAI family only (not Anthropic, which has no embeddings API). Always asks for floats.
    -> {"vectors": [[float, ...], ...] in input order, "usage": {"input": int|None, "output": None},
        "latency_ms": int, "raw_model": str|None}. Raises ModelCallError."""
    if conn.provider not in PROVIDERS:
        raise ModelCallError("unsupported", "This connection's provider is not supported.")
    if conn.provider == "anthropic":
        raise ModelCallError("unsupported", "Anthropic has no embeddings API: route embeddings to an OpenAI-family model.")
    if not isinstance(model, str) or not model.strip():
        raise ModelCallError("bad_request", "Choose a model.")
    if not isinstance(inputs, list) or not inputs or not all(isinstance(t, str) for t in inputs):
        raise ModelCallError("bad_request", "Embeddings input is a text or a list of texts.")
    url, headers, params = _endpoint(conn, "embeddings", model)
    body: Dict[str, Any] = {"input": inputs, "encoding_format": "float"}
    if conn.provider != "azure_openai":
        body["model"] = model
    if dimensions is not None:
        body["dimensions"] = dimensions
    key = _key(conn)
    started = time.monotonic()
    try:
        with _client(conn, timeout) as client:
            data = _json(_send(lambda: client.post(url, headers=headers, params=params, json=body), key))
    except ModelCallError as exc:
        _record(conn, model, None, exc, started, "embeddings")
        raise
    u = data.get("usage") if isinstance(data, dict) and isinstance(data.get("usage"), dict) else {}
    _record(conn, model, {"usage": {"input": _int(u.get("prompt_tokens")), "output": None},
                          "raw_model": data.get("model") if isinstance(data, dict) else None}, None, started, "embeddings")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) != len(inputs):
        raise ModelCallError("bad_response", GENERIC)
    ordered = sorted(rows, key=lambda r: r.get("index", 0) if isinstance(r, dict) else 0)
    vectors = [r.get("embedding") for r in ordered if isinstance(r, dict)]
    if len(vectors) != len(inputs) or not all(isinstance(v, list) and all(isinstance(x, (int, float)) for x in v)
                                              for v in vectors):
        raise ModelCallError("bad_response", GENERIC)
    u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return {"vectors": vectors, "usage": {"input": _int(u.get("prompt_tokens")), "output": None},
            "latency_ms": round((time.monotonic() - started) * 1000), "raw_model": data.get("model")}


def list_models(conn: Any, *, timeout: float = 15.0) -> List[str]:
    """The models the service offers this key, sorted. Raises ModelCallError (kind "unsupported" for Azure OpenAI,
    whose deployments cannot be listed with an API key)."""
    if conn.provider == "azure_openai":
        raise ModelCallError("unsupported", "Azure OpenAI does not list deployments for an API key: enter the "
                                            "deployment names.")
    if conn.provider not in PROVIDERS:
        raise ModelCallError("unsupported", "This connection's provider is not supported.")
    url, headers, _ = _endpoint(conn, "models")
    key, found, after = _key(conn), [], None
    with _client(conn, timeout) as client:
        for _page in range(10):        # Anthropic pages; OpenAI-family answers in one
            params = {"limit": 1000, **({"after_id": after} if after else {})} if conn.provider == "anthropic" else {}
            data = _json(_send(lambda: client.get(url, headers=headers, params=params), key))
            rows = data.get("data") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ModelCallError("bad_response", GENERIC)
            found += [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]
            if not (conn.provider == "anthropic" and data.get("has_more") and data.get("last_id")):
                break
            after = data["last_id"]
    if conn.provider == "gemini":
        found = [m.removeprefix("models/") for m in found]
    return sorted(set(found))[:MAX_LISTED]
