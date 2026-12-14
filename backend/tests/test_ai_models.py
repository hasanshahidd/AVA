"""F17a AI model connections (plan §8.21): adapters per provider family against httpx.MockTransport (answers,
streams, errors, 429 Retry-After), egress refusal, the key never in answers / logs / audit, pricing, and the
"create from AI inventory" prefill. No network: the only real connections tried are to refused addresses."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ai-models-throwaway")

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, GRCUser, ITAsset, Permission, Role, RolePermission, Tenant, UserRole, get_db
from grc.modules.ai_models import adapters, pricing, router as ai_router, service
from grc.modules.ai_models.adapters import ModelCallError, chat, list_models
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.helpdesk_native.rca.ai import egress
from grc.modules.helpdesk_native.rca.ai.settings import InvalidSettings
from grc.routers.admin_router import get_current_tenant_user, get_tenant_db

KEY = "sk-made-up-0123456789abcdefWXYZ"   # not a real key
MSGS = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Reply with the word OK."}]

# Captured from Ollama 0.40.21 (qwen2:0.5b) on the WSL test bed, 7 Dec 2026: /v1/chat/completions stream=true with
# stream_options.include_usage.
OLLAMA_STREAM = (
    'data: {"id":"chatcmpl-BMC","object":"chat.completion.chunk","created":1796639632,"model":"qwen2:0.5b",'
    '"system_fingerprint":"fp_ollama","choices":[{"index":0,"delta":{"role":"assistant","content":"OK"},"finish_reason":null}]}\n\n'
    'data: {"id":"chatcmpl-BMC","object":"chat.completion.chunk","created":1796639632,"model":"qwen2:0.5b",'
    '"system_fingerprint":"fp_ollama","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
    'data: {"id":"chatcmpl-BMC","object":"chat.completion.chunk","created":1796639632,"model":"qwen2:0.5b",'
    '"system_fingerprint":"fp_ollama","choices":[],"usage":{"prompt_tokens":14,"prompt_tokens_details":{"cached_tokens":0},'
    '"completion_tokens":2,"total_tokens":16},"timings":{"prompt_n":14}}\n\n'
    'data: [DONE]\n\n')
OLLAMA_MODELS = {"object": "list", "data": [{"id": "qwen2:0.5b", "object": "model", "created": 1796634403, "owned_by": "library"}]}

OPENAI_ANSWER = {"id": "chatcmpl-1", "object": "chat.completion", "model": "gpt-4o-mini-2024-07-18",
                 "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13}}
ANTHROPIC_ANSWER = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-4-20250514",
                    "content": [{"type": "text", "text": "Checking."},
                                {"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {"q": "x"}}],
                    "stop_reason": "tool_use", "usage": {"input_tokens": 20, "output_tokens": 9}}


def conn(provider="openai", base_url=None, key=KEY, **kw):
    base = base_url or adapters.DEFAULT_URLS.get(provider) or "http://10.0.0.5:11434/v1"
    return SimpleNamespace(provider=provider, base_url=base, api_version=kw.get("api_version"),
                           allow_private_network=kw.get("allow_private_network", True), models=kw.get("models", []),
                           secret=lambda: key)


@pytest.fixture
def service_answers(monkeypatch):
    """Every model request goes to state["handler"] (set by the test); sleeps are recorded, not slept."""
    state = {"handler": None, "seen": [], "slept": []}

    def handle(request):
        state["seen"].append(request)
        return state["handler"](request)

    monkeypatch.setattr(adapters, "_client", lambda c, t: httpx.Client(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(adapters, "_aclient", lambda c, t: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(adapters, "_sleep", lambda s: state["slept"].append(s))

    async def no_sleep(s):
        state["slept"].append(s)
    monkeypatch.setattr(adapters.anyio, "sleep", no_sleep)
    return state


def body(request) -> dict:
    return json.loads(request.content)


def run_stream(c, **kw):
    async def go():
        return [e async for e in chat(c, MSGS, stream=True, **kw)]
    return asyncio.run(go())


# ─── OpenAI family ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("provider,url,max_field", [
    ("openai", "https://api.openai.com/v1/chat/completions", "max_completion_tokens"),
    ("mistral", "https://api.mistral.ai/v1/chat/completions", "max_tokens"),
    ("xai", "https://api.x.ai/v1/chat/completions", "max_tokens"),
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "max_tokens"),
    ("ollama", "http://10.0.0.5:11434/v1/chat/completions", "max_tokens"),
    ("openai_compatible", "http://10.0.0.5:11434/v1/chat/completions", "max_tokens"),
    ("huggingface_tgi", "http://10.0.0.5:11434/v1/chat/completions", "max_tokens"),
])
def test_openai_family_request_and_normalised_answer(service_answers, provider, url, max_field):
    service_answers["handler"] = lambda r: httpx.Response(200, json=OPENAI_ANSWER)
    out = chat(conn(provider), MSGS, model="m1", temperature=0, max_tokens=5)
    req = service_answers["seen"][0]
    assert str(req.url) == url and req.headers["authorization"] == f"Bearer {KEY}"
    sent = body(req)
    assert sent["model"] == "m1" and sent["messages"] == MSGS and sent[max_field] == 5 and sent["temperature"] == 0
    assert "stream" not in sent
    assert out["text"] == "OK" and out["finish_reason"] == "stop" and out["usage"] == {"input": 12, "output": 1}
    assert out["raw_model"] == "gpt-4o-mini-2024-07-18" and out["tool_calls"] == [] and isinstance(out["latency_ms"], int)


def test_a_server_without_key_gets_no_authorization_header(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(200, json=OPENAI_ANSWER)
    chat(conn("ollama", key=None), MSGS, model="qwen2:0.5b")
    assert "authorization" not in service_answers["seen"][0].headers


def test_azure_uses_the_deployment_url_api_key_header_and_version(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(200, json={**OPENAI_ANSWER, "model": "gpt-4o-2024-08-06"})
    c = conn("azure_openai", "https://bank.openai.azure.com", api_version="2024-10-21")
    out = chat(c, MSGS, model="gpt4o prod", max_tokens=3)
    req = service_answers["seen"][0]
    assert req.url.raw_path.split(b"?")[0] == b"/openai/deployments/gpt4o%20prod/chat/completions"
    assert req.url.params["api-version"] == "2024-10-21" and req.headers["api-key"] == KEY
    assert "authorization" not in req.headers and "model" not in body(req) and body(req)["max_completion_tokens"] == 3
    assert out["raw_model"] == "gpt-4o-2024-08-06"
    chat(conn("azure_openai", "https://bank.openai.azure.com", api_version="2024-06-01"), MSGS, model="d", max_tokens=3)
    assert body(service_answers["seen"][1])["max_tokens"] == 3    # an older API version knows only max_tokens


def test_tool_calls_are_normalised(service_answers):
    answer = {**OPENAI_ANSWER, "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": "{\"q\":\"x\"}"}}]}}]}
    service_answers["handler"] = lambda r: httpx.Response(200, json=answer)
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    out = chat(conn("openai"), MSGS, model="gpt-4o", tools=tools)
    assert body(service_answers["seen"][0])["tools"] == tools
    assert out["text"] == "" and out["finish_reason"] == "tool_calls"
    assert out["tool_calls"] == [{"id": "call_1", "name": "lookup", "arguments": "{\"q\":\"x\"}"}]


def test_ollama_stream_real_chunks(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(200, text=OLLAMA_STREAM,
                                                          headers={"content-type": "text/event-stream"})
    events = run_stream(conn("ollama"), model="qwen2:0.5b", max_tokens=3)
    sent = body(service_answers["seen"][0])
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    assert events[0] == {"type": "delta", "text": "OK"}
    done = events[-1]
    assert done["type"] == "done" and done["text"] == "OK" and done["finish_reason"] == "stop"
    assert done["usage"] == {"input": 14, "output": 2} and done["raw_model"] == "qwen2:0.5b"
    assert isinstance(done["ttft_ms"], int) and isinstance(done["latency_ms"], int)


def test_mistral_stream_gets_no_stream_options_and_tool_call_deltas_add_up(service_answers):
    chunks = [{"model": "mistral-small-2503", "choices": [{"delta": {"tool_calls": [
                  {"index": 0, "id": "c1", "function": {"name": "lookup", "arguments": "{\"q\""}}]}}]},
              {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ":1}"}}]},
                            "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 5, "completion_tokens": 7}}]
    sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    service_answers["handler"] = lambda r: httpx.Response(200, text=sse)
    events = run_stream(conn("mistral"), model="mistral-small-2503")
    assert "stream_options" not in body(service_answers["seen"][0])
    assert [e["arguments_delta"] for e in events if e["type"] == "tool_call"] == ["{\"q\"", ":1}"]
    done = events[-1]
    assert done["tool_calls"] == [{"id": "c1", "name": "lookup", "arguments": "{\"q\":1}"}]
    assert done["finish_reason"] == "tool_calls" and done["usage"] == {"input": 5, "output": 7}


def test_an_error_inside_a_stream_is_raised(service_answers):
    sse = 'data: {"choices":[{"delta":{"content":"pa"}}]}\n\ndata: {"error":{"message":"overloaded","type":"server_error"}}\n\n'
    service_answers["handler"] = lambda r: httpx.Response(200, text=sse)
    with pytest.raises(ModelCallError) as e:
        run_stream(conn("openai"), model="gpt-4o")
    assert e.value.kind == "upstream" and "overloaded" in str(e.value)


# ─── Anthropic ───────────────────────────────────────────────────────────────

def test_anthropic_messages_request_and_answer(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(200, json=ANTHROPIC_ANSWER)
    msgs = MSGS + [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "toolu_0", "type": "function", "function": {"name": "lookup", "arguments": "{\"q\":\"a\"}"}}]},
                   {"role": "tool", "tool_call_id": "toolu_0", "content": "found"}]
    tools = [{"type": "function", "function": {"name": "lookup", "description": "Find", "parameters": {"type": "object"}}}]
    out = chat(conn("anthropic"), msgs, model="claude-sonnet-4-20250514", temperature=0.2, tools=tools)
    req = service_answers["seen"][0]
    assert str(req.url) == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == KEY and req.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in req.headers
    sent = body(req)
    assert sent["system"] == "Be brief." and sent["max_tokens"] == adapters.ANTHROPIC_MAX_TOKENS and sent["temperature"] == 0.2
    assert sent["messages"][0] == {"role": "user", "content": [{"type": "text", "text": "Reply with the word OK."}]}
    assert sent["messages"][1]["content"] == [{"type": "tool_use", "id": "toolu_0", "name": "lookup", "input": {"q": "a"}}]
    assert sent["messages"][2] == {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_0", "content": "found"}]}
    assert sent["tools"] == [{"name": "lookup", "description": "Find", "input_schema": {"type": "object"}}]
    assert out["text"] == "Checking." and out["finish_reason"] == "tool_calls"
    assert out["usage"] == {"input": 20, "output": 9} and out["raw_model"] == "claude-sonnet-4-20250514"
    assert out["tool_calls"] == [{"id": "toolu_1", "name": "lookup", "arguments": "{\"q\": \"x\"}"}]


def test_anthropic_stream_events(service_answers):
    events = [
        ("message_start", {"type": "message_start", "message": {"model": "claude-haiku-4-5", "usage": {"input_tokens": 11, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("ping", {"type": "ping"}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "O"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "K"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 2}}),
        ("message_stop", {"type": "message_stop"})]
    sse = "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events)
    service_answers["handler"] = lambda r: httpx.Response(200, text=sse)
    out = run_stream(conn("anthropic"), model="claude-haiku-4-5", max_tokens=2)
    assert body(service_answers["seen"][0])["stream"] is True
    assert [e["text"] for e in out if e["type"] == "delta"] == ["O", "K"]
    done = out[-1]
    assert done["text"] == "OK" and done["finish_reason"] == "length" and done["usage"] == {"input": 11, "output": 2}


def test_anthropic_overloaded_event_mid_stream(service_answers):
    sse = 'event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}\n\n'
    service_answers["handler"] = lambda r: httpx.Response(200, text=sse)
    with pytest.raises(ModelCallError) as e:
        run_stream(conn("anthropic"), model="claude-haiku-4-5")
    assert e.value.kind == "upstream" and "Overloaded" in str(e.value)


# ─── errors and 429 ──────────────────────────────────────────────────────────

def test_401_never_repeats_the_service_text_or_the_key(service_answers, caplog):
    service_answers["handler"] = lambda r: httpx.Response(401, json={"error": {
        "message": f"Incorrect API key provided: {KEY}", "type": "invalid_request_error", "code": "invalid_api_key"}})
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai"), MSGS, model="gpt-4o")
    assert e.value.kind == "auth" and e.value.status == 401 and KEY not in str(e.value) and "WXYZ" not in str(e.value)
    assert KEY not in caplog.text


def test_400_detail_is_shown_with_the_key_masked(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(400, json={"type": "error", "error": {
        "type": "invalid_request_error", "message": f"bad model for key {KEY}"}})
    with pytest.raises(ModelCallError) as e:
        chat(conn("anthropic"), MSGS, model="nope")
    assert e.value.kind == "bad_request" and "bad model" in str(e.value) and KEY not in str(e.value)


def test_a_service_that_is_no_model_api_gets_the_generic_message(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(500, text="<html>internal router admin page</html>")
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai_compatible"), MSGS, model="m")
    assert e.value.kind == "upstream" and str(e.value) == adapters.GENERIC
    service_answers["handler"] = lambda r: httpx.Response(200, text="not json")
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai_compatible"), MSGS, model="m")
    assert e.value.kind == "bad_response"


def test_429_with_a_short_retry_after_is_retried(service_answers):
    answers = iter([httpx.Response(429, headers={"retry-after": "2"}, json={"error": {"message": "slow", "type": "rate"}}),
                    httpx.Response(429, headers={"retry-after-ms": "1500"}, json={}),
                    httpx.Response(200, json=OPENAI_ANSWER)])
    service_answers["handler"] = lambda r: next(answers)
    assert chat(conn("openai"), MSGS, model="gpt-4o")["text"] == "OK"
    assert service_answers["slept"] == [2.0, 1.5]


def test_429_with_a_long_or_no_retry_after_is_raised_at_once(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(429, headers={"retry-after": "60"},
                                                          json={"error": {"message": "quota", "type": "insufficient_quota"}})
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai"), MSGS, model="gpt-4o")
    assert e.value.kind == "rate_limited" and e.value.retry_after == 60.0 and len(service_answers["seen"]) == 1
    service_answers["handler"] = lambda r: httpx.Response(429, json={})
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai"), MSGS, model="gpt-4o")
    assert e.value.retry_after is None and len(service_answers["seen"]) == 2 and service_answers["slept"] == []


def test_429_retries_stop_after_max_retries(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(429, headers={"retry-after": "1"}, json={})
    with pytest.raises(ModelCallError):
        chat(conn("openai"), MSGS, model="gpt-4o")
    assert len(service_answers["seen"]) == adapters.MAX_RETRIES + 1


def test_a_stream_429_is_retried_before_the_answer(service_answers):
    answers = iter([httpx.Response(429, headers={"retry-after": "1"}, json={}),
                    httpx.Response(200, text=OLLAMA_STREAM)])
    service_answers["handler"] = lambda r: next(answers)
    assert run_stream(conn("ollama"), model="qwen2:0.5b")[-1]["text"] == "OK"
    assert service_answers["slept"] == [1.0]


def test_timeouts_and_unreadable_keys(service_answers):
    def slow(r):
        raise httpx.ReadTimeout("slow", request=r)
    service_answers["handler"] = slow
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai"), MSGS, model="gpt-4o")
    assert e.value.kind == "timeout"
    from grc.modules.ai_models.models import KeyUnreadable

    def broken():
        raise KeyUnreadable("The saved API key cannot be read: enter it again.")
    with pytest.raises(ModelCallError) as e:
        chat(SimpleNamespace(**{**vars(conn("openai")), "secret": broken}), MSGS, model="gpt-4o")
    assert e.value.kind == "auth" and "enter it again" in str(e.value)


# ─── model lists ─────────────────────────────────────────────────────────────

def test_list_models_per_family(service_answers):
    service_answers["handler"] = lambda r: httpx.Response(200, json=OLLAMA_MODELS)
    assert list_models(conn("ollama")) == ["qwen2:0.5b"]
    assert str(service_answers["seen"][-1].url) == "http://10.0.0.5:11434/v1/models"
    service_answers["handler"] = lambda r: httpx.Response(200, json={"data": [{"id": "models/gemini-2.5-flash"}]})
    assert list_models(conn("gemini")) == ["gemini-2.5-flash"]
    pages = iter([{"data": [{"id": "claude-b"}], "has_more": True, "last_id": "claude-b"},
                  {"data": [{"id": "claude-a"}], "has_more": False}])
    service_answers["handler"] = lambda r: httpx.Response(200, json=next(pages))
    assert list_models(conn("anthropic")) == ["claude-a", "claude-b"]
    assert service_answers["seen"][-1].url.params["after_id"] == "claude-b"
    with pytest.raises(ModelCallError) as e:
        list_models(conn("azure_openai", "https://bank.openai.azure.com", api_version="2024-10-21"))
    assert e.value.kind == "unsupported"


# ─── egress ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", ["http://169.254.169.254/v1", "http://[fd00:ec2::254]/v1", "http://168.63.129.16/v1"])
def test_metadata_addresses_are_refused_even_with_private_network_allowed(url):
    c = conn("openai_compatible", url, allow_private_network=True)
    with pytest.raises(ModelCallError) as e:
        chat(c, MSGS, model="m")
    assert e.value.kind == "refused"
    with pytest.raises(ModelCallError) as e:
        run_stream(c, model="m")
    assert e.value.kind == "refused"


def test_private_addresses_need_the_connection_to_allow_them(monkeypatch):
    monkeypatch.delenv(egress.ALLOWED_NETWORKS_ENV, raising=False)
    with pytest.raises(ModelCallError) as e:
        chat(conn("openai_compatible", "http://10.20.0.15:8000/v1", allow_private_network=False), MSGS, model="m")
    assert e.value.kind == "refused" and "private" in str(e.value)
    import ipaddress
    for a in ("10.20.0.15", "192.168.1.9", "100.64.3.4", "fd12::1"):
        assert egress.refused(ipaddress.ip_address(a), private_ok=False)
        assert egress.refused(ipaddress.ip_address(a), private_ok=True) is None
    assert egress.refused(ipaddress.ip_address("8.8.8.8"), private_ok=False) is None
    assert egress.refused(ipaddress.ip_address("127.0.0.1"), private_ok=True)     # loopback: the server's own list


def test_addresses_are_checked_when_saved():
    with pytest.raises(InvalidSettings, match="link-local"):
        service.entered(name="x", provider="ollama", base_url="http://169.254.169.254:11434", allow_private_network=True)
    with pytest.raises(InvalidSettings, match="private"):
        service.entered(name="x", provider="ollama", base_url="http://10.0.0.5:11434")
    with pytest.raises(InvalidSettings, match="https"):
        service.entered(name="x", provider="openai", base_url="http://api.openai.com/v1")
    with pytest.raises(InvalidSettings, match="azure"):
        service.entered(name="x", provider="azure_openai", base_url="https://evil.example.com")
    with pytest.raises(InvalidSettings, match="key"):
        service.entered(name="x", provider="openai_compatible", base_url="https://user:pw@llm.bank.local/v1")
    ok = service.entered(name=" Lab ", provider="ollama", base_url="http://10.0.0.5:11434/", allow_private_network=True,
                         models=["qwen2:0.5b", "qwen2:0.5b"])
    assert ok["base_url"] == "http://10.0.0.5:11434/v1" and ok["name"] == "Lab" and ok["models"] == ["qwen2:0.5b"]
    assert service.entered(name="a", provider="anthropic")["base_url"] == "https://api.anthropic.com"
    assert service.entered(name="a", provider="anthropic", base_url="https://api.anthropic.com/v1")["base_url"] == \
        "https://api.anthropic.com"
    az = service.entered(name="a", provider="azure_openai", base_url="https://bank.openai.azure.com")
    assert az["api_version"] == "2024-10-21"


# ─── pricing ─────────────────────────────────────────────────────────────────

def test_pricing_never_guesses():
    u = {"input": 1_000_000, "output": 1_000_000}
    assert pricing.cost_usd("openai", "gpt-4o", u) == 12.5
    assert pricing.cost_usd("openai", "gpt-4o-2024-05-13", u) is None           # a snapshot can cost something else
    # the service answers with the dated snapshot: unknown, so the configured alias prices it
    assert pricing.cost_usd("openai", "gpt-4o", u, raw_model="gpt-4o-2024-08-06") == 12.5
    assert pricing.cost_usd("anthropic", "claude-sonnet-4-20250514", {"input": 1000, "output": 100}) == 0.0045
    assert pricing.cost_usd("anthropic", "claude-haiku-5-5", {"input": 100_000, "output": 0}) == 0.01
    assert pricing.cost_usd("anthropic", "claude-haiku-5-5", {"input": 100_001, "output": 0}) == 0.0500005  # long prompt
    assert pricing.cost_usd("xai", "grok-4.3", {"input": 199_999, "output": 0}) == 0.24999875
    assert pricing.cost_usd("xai", "grok-4.3", {"input": 200_000, "output": 0}) == 0.5          # from 200k: higher
    assert pricing.cost_usd("ollama", "qwen2:0.5b", u) is None
    assert pricing.cost_usd("mistral", "mistral-large-2411", u) is None          # no per-model price on its page
    assert pricing.cost_usd("openai", "gpt-4o", {"input": None, "output": 3}) is None
    assert pricing.cost_usd("azure_openai", "my-deployment", u, raw_model="gpt-4o-2024-08-06") is None
    over = {"azure_openai:gpt-4o-2024-08-06": {"input": 3.0, "output": 11.0}}
    assert pricing.cost_usd("azure_openai", "my-deployment", u, over, raw_model="gpt-4o-2024-08-06") == 14.0
    assert pricing.price("openai", "gpt-4o", {"openai:gpt-4o": {"input": 1, "output": 2}})["set_by"] == "tenant"
    for provider, rows in pricing.PRICES.items():        # every list price names its official page and the day
        assert provider not in ("ollama", "openai_compatible", "huggingface_tgi", "azure_openai", "mistral")
        for row in rows.values():
            assert row["source"].startswith("https://") and row["as_of"] == pricing.CHECKED


# ─── API: storage, key, audit, permissions, inventory prefill ────────────────

ADMIN = "admin@bank.local"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    from grc.modules.ai_inventory.models import AiApproval
    from grc.modules.workflows.models import WfEvent
    from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRoute
    for m in (Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, AiModelConnection, ITAsset,
              AiApproval, WfEvent, AiGatewayRoute, AiGatewayKey):
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email=ADMIN, settings={}))
    s.add_all([GRCUser(id=1, username="admin", email=ADMIN), GRCUser(id=2, username="viewer", email="v@bank.local")])
    s.commit()
    yield s
    s.close()


def client(db, user_id=1) -> TestClient:
    app = FastAPI()
    app.include_router(ai_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_tenant_user] = lambda: db.get(GRCUser, user_id)
    return TestClient(app)


def _create(api, **extra):
    return api.post("/ai-models/connections", json={"name": "OpenAI prod", "provider": "openai", "api_key": KEY,
                                                    "models": ["gpt-4o-mini"], **extra})


def test_the_key_is_encrypted_never_answered_logged_or_audited(db, service_answers, caplog):
    caplog.set_level(logging.DEBUG)
    api = client(db)
    r = _create(api)
    assert r.status_code == 201, r.text
    v = r.json()
    assert KEY not in r.text and v["api_key_set"] is True and v["api_key_hint"] == "WXYZ"
    assert v["base_url"] == "https://api.openai.com/v1" and v["source"] == "manual"
    stored = db.execute(text("SELECT api_key_enc FROM grc_ai_model_connections")).scalar()
    assert stored.startswith("enc:v1:") and KEY not in stored
    assert KEY not in api.get("/ai-models/connections").text and KEY not in api.get(f"/ai-models/connections/{v['id']}").text
    service_answers["handler"] = lambda req: httpx.Response(401, json={"error": {"message": f"bad key {KEY}", "type": "auth"}})
    t = api.post(f"/ai-models/connections/{v['id']}/test", json={})
    assert t.status_code == 200 and t.json()["ok"] is False and KEY not in t.text
    assert service_answers["seen"][0].headers["authorization"] == f"Bearer {KEY}"     # sent, only to the service
    audit = " ".join(str(a.__dict__) for a in db.query(AuditLog).all())
    assert KEY not in audit and "WXYZ" not in audit and "api_key_changed" in audit
    assert KEY not in caplog.text


def test_test_makes_one_real_one_token_call(db, service_answers):
    api = client(db)
    cid = _create(api).json()["id"]
    service_answers["handler"] = lambda req: httpx.Response(200, json=OPENAI_ANSWER)
    t = api.post(f"/ai-models/connections/{cid}/test")
    assert t.json()["ok"] is True and t.json()["model"] == "gpt-4o-mini-2024-07-18"
    sent = body(service_answers["seen"][0])
    assert sent["model"] == "gpt-4o-mini" and sent["max_completion_tokens"] == 16


def test_test_counts_a_token_limit_refusal_as_reachable(db, service_answers):
    api = client(db)
    cid = _create(api).json()["id"]
    msg = "Could not finish the message because max_tokens or model output limit was reached."
    service_answers["handler"] = lambda req: httpx.Response(400, json={"error": {"message": msg, "type": "invalid_request_error"}})
    t = api.post(f"/ai-models/connections/{cid}/test").json()
    assert t["ok"] is True and "accepted the key" in t["message"]
    service_answers["handler"] = lambda req: httpx.Response(400, json={"error": {"message": "model not found", "type": "x"}})
    assert api.post(f"/ai-models/connections/{cid}/test").json()["ok"] is False


def test_a_key_belongs_to_its_provider_and_address(db):
    api = client(db)
    cid = _create(api).json()["id"]
    same = {"name": "OpenAI prod", "provider": "openai", "models": ["gpt-4o"]}
    r = api.put(f"/ai-models/connections/{cid}", json=same)               # no key entered: kept
    assert r.status_code == 200 and r.json()["api_key_set"] is True and r.json()["models"] == ["gpt-4o"]
    r = api.put(f"/ai-models/connections/{cid}", json={**same, "base_url": "https://llm-proxy.example.com/v1"})
    assert r.status_code == 422 and "another provider or address" in r.json()["detail"]
    r = api.put(f"/ai-models/connections/{cid}", json={**same, "provider": "openai_compatible",
                                                       "base_url": "https://llm-proxy.example.com/v1"})
    assert r.status_code == 200 and r.json()["api_key_set"] is False      # never sent to the new address
    c = db.get(AiModelConnection, cid)
    db.refresh(c)
    assert c.api_key_enc is None and c.secret() is None


def test_remove_saved_key_is_audited_and_no_blank_key_is_ever_sent(db, service_answers):
    api = client(db)
    cid = _create(api).json()["id"]
    r = api.put(f"/ai-models/connections/{cid}", json={"name": "OpenAI prod", "provider": "openai",
                                                       "models": ["gpt-4o-mini"], "api_key": ""})
    assert r.status_code == 200 and r.json()["api_key_set"] is False and r.json()["api_key_hint"] is None
    assert db.get(AiModelConnection, cid).api_key_enc is None
    log = db.query(AuditLog).filter(AuditLog.action == "update").one()
    assert "Removed the saved API key" in str(log.__dict__) and KEY not in str(log.__dict__)
    service_answers["handler"] = lambda req: httpx.Response(200, json=OPENAI_ANSWER)
    t = api.post(f"/ai-models/connections/{cid}/test").json()
    assert t["ok"] is False and "no API key" in t["message"] and service_answers["seen"] == []


def test_names_are_unique_per_tenant_and_validation_is_422(db):
    api = client(db)
    assert _create(api).status_code == 201
    assert _create(api).status_code == 409
    assert _create(api, name="Other", api_key=None).status_code == 422                 # OpenAI needs a key
    assert _create(api, name="Other", provider="nope").status_code == 422
    assert api.post("/ai-models/connections", json={"name": "Lab", "provider": "ollama", "base_url": "http://ollama.lab:11434"}).status_code == 201
    r = api.delete(f"/ai-models/connections/{_create(api, name='Gone').json()['id']}")
    assert r.status_code == 200 and db.query(AiModelConnection).count() == 2
    assert {a.action for a in db.query(AuditLog).all()} == {"create", "delete"}


def test_without_the_permissions_reading_and_changing_are_refused(db):
    from grc.permissions import get_all_permissions
    assert ai_router.VIEW in {p["name"] for p in get_all_permissions()}      # grantable in Admin > Roles
    api = client(db, user_id=2)
    assert api.get("/ai-models/connections").status_code == 403
    assert _create(api).status_code == 403
    assert api.get("/ai-models/prices").status_code == 403
    perm = Permission(name=ai_router.VIEW, resource="assets", action="view")
    role = Role(name="AI viewer")
    db.add_all([perm, role])
    db.flush()
    db.add_all([RolePermission(role_id=role.id, permission_id=perm.id), UserRole(user_id=2, role_id=role.id, tenant_id=1)])
    db.commit()
    r = api.get("/ai-models/connections")
    assert r.status_code == 200 and r.json()["can_edit"] is False
    assert _create(api).status_code == 403


def test_models_endpoint_lists_or_falls_back_to_declared(db, service_answers):
    api = client(db)
    cid = _create(api).json()["id"]
    service_answers["handler"] = lambda req: httpx.Response(200, json={"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]})
    assert api.get(f"/ai-models/connections/{cid}/models").json() == {"models": ["gpt-4o", "gpt-4o-mini"], "listed": True, "message": None}
    service_answers["handler"] = lambda req: httpx.Response(503, json={})
    out = api.get(f"/ai-models/connections/{cid}/models").json()
    assert out["listed"] is False and out["models"] == ["gpt-4o-mini"] and out["message"]


def test_tenant_prices_override_and_are_audited(db):
    api = client(db)
    r = api.put("/ai-models/prices", json={"provider": "azure_openai", "model": "gpt-4o-2024-08-06", "input": 2.75, "output": 11})
    assert r.status_code == 200
    assert r.json()["overrides"][0]["model"] == "gpt-4o-2024-08-06" and r.json()["overrides"][0]["input"] == 2.75
    assert any(row["model"] == "gpt-4o" for row in r.json()["list"])
    assert pricing.tenant_overrides(db, 1)["azure_openai:gpt-4o-2024-08-06"]["output"] == 11.0
    assert api.put("/ai-models/prices", json={"provider": "openai", "model": "x", "input": -1, "output": 1}).status_code == 422
    r = api.put("/ai-models/prices", json={"provider": "azure_openai", "model": "gpt-4o-2024-08-06", "input": None, "output": None})
    assert r.json()["overrides"] == []
    assert db.query(AuditLog).filter(AuditLog.resource_type == "ai_model_price").count() == 2


def _host(db, items, ip="10.0.0.5"):
    a = ITAsset(tenant_id=1, name="gpu01", host_name="gpu01", asset_type="server", ip_address=ip,
                platform_properties={"ai_items": items})
    db.add(a)
    db.commit()
    return a


OLLAMA_ITEM = {"key": "ollama", "name": "Ollama", "category": "local_model_server", "running": True,
               "listen": [{"port": 11434, "bind": "0.0.0.0"}],
               "models": [{"name": "qwen2:0.5b", "size_bytes": 352164041, "root_label": ".ollama/models"}]}


def test_prefill_from_a_running_ollama(db):
    a = _host(db, [OLLAMA_ITEM])
    d = service.prefill(db, 1, f"{a.id}:ollama")
    assert d["provider"] == "ollama" and d["base_url"] == "http://10.0.0.5:11434" and d["models"] == ["qwen2:0.5b"]
    assert d["allow_private_network"] is True and d["source"] == "ai_inventory" and d["ai_item_ref"] == f"{a.id}:ollama"
    assert d["name"] == "Ollama on gpu01"
    saved = service.entered(**{k: d[k] for k in ("name", "provider", "base_url", "models", "allow_private_network")})
    assert saved["base_url"] == "http://10.0.0.5:11434/v1"


def test_prefill_lmstudio_skips_model_files_and_loopback_only_is_explained(db):
    lm = {"key": "lmstudio", "name": "LM Studio", "running": True, "listen": [{"port": 1234, "bind": "192.168.1.20"}],
          "models": [{"name": "qwen2.5-7b-instruct", "size_bytes": None}, {"name": "qwen2.5-7b-instruct-q4.gguf", "size_bytes": 1}]}
    local = {**OLLAMA_ITEM, "listen": [{"port": 11434, "bind": "127.0.0.1"}]}
    a = _host(db, [lm, local])
    d = service.prefill(db, 1, f"{a.id}:lmstudio")
    assert d["provider"] == "openai_compatible" and d["base_url"] == "http://192.168.1.20:1234/v1"
    assert d["models"] == ["qwen2.5-7b-instruct"]
    d = service.prefill(db, 1, f"{a.id}:ollama")
    assert d["base_url"] is None and "only on the host itself" in d["notes"][0]


def test_prefill_from_a_real_cloud_ingest_of_azure_openai_deployments(db):
    """The F14 shape end to end: cloud_ai.item() -> ingest_ai_items(source "cloud") -> the stored item (models = the
    underlying models, resources[].name = the deployments) -> prefill offers the deployment names."""
    from grc.modules.ai_inventory.service import ingest_ai_items
    from grc.modules.asset_discovery.services import cloud_ai
    acct = "/subscriptions/s1/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/bank-aoai"
    a = ITAsset(tenant_id=1, name="azure-sub-s1", host_name=None, asset_type="cloud_account", platform_properties={})
    db.add(a)
    db.commit()
    items = [cloud_ai.item("azure_openai.deployment", provider="azure", region="westeurope", scope_id=acct,
                           scope_name="bank-aoai", resource_id=f"{acct}/deployments/{dep}", name=dep, model=model,
                           model_version="2024-08-06", public_network_access=True, key_auth_enabled=True)
             for dep, model in (("gpt4o-prod", "gpt-4o"), ("mini", "gpt-4o-mini"))]
    items.append(cloud_ai.item("aws.bedrock.model", provider="aws", region="us-east-1", resource_id="arn:aws:bedrock:m1",
                               name="claude", model="anthropic.claude-3-haiku"))
    ingest_ai_items(db, a, items, "cloud")
    db.commit()
    stored = {i["key"]: i for i in a.platform_properties["ai_items"]}
    az = stored["azure_openai.deployment"]
    assert {m["name"] for m in az["models"]} == {"gpt-4o", "gpt-4o-mini"} and len(az["resources"]) == 2
    assert service.offerable(az) and not service.offerable(stored["aws.bedrock.model"])   # no Bedrock adapter
    d = service.prefill(db, 1, f"{a.id}:azure_openai.deployment")
    assert d["provider"] == "azure_openai" and d["base_url"] is None and d["models"] == ["gpt4o-prod", "mini"]
    assert d["name"] == "Azure OpenAI bank-aoai" and "endpoint" in d["notes"][0] and "bank-aoai" in d["notes"][0]
    with pytest.raises(ValueError):
        service.prefill(db, 1, f"{a.id}:aws.bedrock.model")


def test_only_running_model_servers_are_offered(db):
    a = _host(db, [{"key": "cursor", "name": "Cursor", "running": True},
                   {**OLLAMA_ITEM, "running": False}, {**OLLAMA_ITEM, "key": "vllm", "status": "removed"}])
    assert not service.offerable({"key": "cursor", "running": True})
    assert not service.offerable({**OLLAMA_ITEM, "running": None})
    assert service.offerable(OLLAMA_ITEM)
    with pytest.raises(ValueError):
        service.prefill(db, 1, f"{a.id}:cursor")
    with pytest.raises(LookupError):
        service.prefill(db, 1, f"{a.id}:nothing")
    with pytest.raises(LookupError):
        service.prefill(db, 2, f"{a.id}:ollama")      # another tenant's host


def test_create_from_an_ai_item_through_the_api(db):
    a = _host(db, [OLLAMA_ITEM])
    api = client(db)
    d = api.get("/ai-models/connections/from-ai-item", params={"item_id": f"{a.id}:ollama"}).json()
    r = api.post("/ai-models/connections", json={k: d[k] for k in ("name", "provider", "base_url", "models",
                                                                  "allow_private_network", "ai_item_ref")})
    assert r.status_code == 201, r.text
    assert r.json()["source"] == "ai_inventory" and r.json()["ai_item_ref"] == f"{a.id}:ollama"
    assert r.json()["api_key_set"] is False
    bad = api.post("/ai-models/connections", json={"name": "x", "provider": "ollama", "base_url": "http://10.0.0.5:11434",
                                                   "allow_private_network": True, "ai_item_ref": f"{a.id}:cursor"})
    assert bad.status_code == 422
    assert api.get("/ai-models/connections/from-ai-item", params={"item_id": "nope"}).status_code == 404


# ─── AI usage: a connection call is kept with Administration > AI usage ─────

@pytest.fixture
def usage_rows(monkeypatch):
    from grc.modules.ai_models import pricing
    rows = []

    class _Session:
        def add(self, row):
            rows.append(row)

        def commit(self):
            pass

        def close(self):
            pass
    monkeypatch.setattr("grc.db.open_tenant_session", lambda slug: _Session())
    monkeypatch.setattr(pricing, "tenant_overrides", lambda db, tid: {})
    return rows


def test_a_connection_call_is_kept_with_ai_usage_at_its_price(service_answers, usage_rows):
    from grc.modules.ai_models import pricing
    from grc.services import ai_usage
    service_answers["handler"] = lambda r: httpx.Response(200, json=OPENAI_ANSWER)
    with ai_usage.usage_scope(tenant_slug="bank-a", module_key="ai_evaluations", feature_key="llm_evaluations"):
        chat(conn(), MSGS, model="gpt-4o-mini")
        service_answers["handler"] = lambda r: httpx.Response(401, json={"error": {"message": "bad key"}})
        with pytest.raises(adapters.ModelCallError):
            chat(conn(), MSGS, model="gpt-4o-mini")
    ok, failed = usage_rows
    assert (ok.attribution_source, ok.module_key, ok.feature_key, ok.total_tokens, ok.status) == (
        ai_usage.CONNECTION_SOURCE, "ai_evaluations", "llm_evaluations", 13, "success")
    price = pricing.cost_usd("openai", "gpt-4o-mini", {"input": 12, "output": 1}, {}, raw_model="gpt-4o-mini-2024-07-18")
    assert price and float(ok.estimated_cost) == pytest.approx(price)
    assert (failed.status, failed.total_tokens, failed.estimated_cost) == ("failed", 0, None)


def test_a_streamed_connection_call_is_kept_once_it_ends(service_answers, usage_rows):
    from grc.services import ai_usage
    service_answers["handler"] = lambda r: httpx.Response(200, text=OLLAMA_STREAM,
                                                           headers={"content-type": "text/event-stream"})
    with ai_usage.usage_scope(tenant_slug="bank-a", module_key="ai_evaluations", feature_key="llm_evaluations"):
        events = run_stream(conn("ollama"), model="qwen2:0.5b")
    assert events[-1]["type"] == "done"
    [row] = usage_rows
    assert (row.module_key, row.total_tokens, row.status) == ("ai_evaluations", 16, "success")


def test_a_gateway_call_on_the_banks_own_account_is_not_kept_with_caivas_usage(service_answers, usage_rows):
    """1B (owner 2026-12-14): the bank's provider bills it; only the gateway's request log keeps it."""
    from grc.services import ai_usage
    service_answers["handler"] = lambda r: httpx.Response(200, json=OPENAI_ANSWER)
    with ai_usage.usage_scope(tenant_slug="bank-a", module_key="ai_gateway", feature_key="customer_gateway"):
        chat(conn(), MSGS, model="gpt-4o-mini")
    assert usage_rows == []


def test_a_connection_call_without_a_tenant_is_not_kept(service_answers, usage_rows):
    service_answers["handler"] = lambda r: httpx.Response(200, json=OPENAI_ANSWER)
    chat(conn(), MSGS, model="gpt-4o-mini")
    assert usage_rows == []


def test_caiva_own_ai_uses_the_server_key_without_storing_or_showing_it(db, service_answers, monkeypatch):
    server_key = "sk-proj-caivaServerKey000000000000000000000001"
    monkeypatch.delenv("AI_INTEGRATIONS_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    api = client(db)
    assert api.post("/ai-models/connections/use-caiva").status_code == 422          # no server key: refused
    monkeypatch.setenv("OPENAI_API_KEY", server_key)
    r = api.post("/ai-models/connections/use-caiva")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["caiva_key"] is True and v["api_key_set"] is True and v["api_key_hint"] == "CAIVA" and server_key not in r.text
    assert api.post("/ai-models/connections/use-caiva").json()["id"] == v["id"]      # one per tenant
    assert db.execute(text("SELECT api_key_enc FROM grc_ai_model_connections")).scalar() is None
    service_answers["handler"] = lambda req: httpx.Response(200, json=OPENAI_ANSWER)
    assert api.post(f"/ai-models/connections/{v['id']}/test").json()["ok"] is True
    assert service_answers["seen"][0].headers["authorization"] == f"Bearer {server_key}"
    same = {"name": "Our CAIVA AI", "provider": "openai", "models": ["gpt-4o-mini"]}
    assert api.put(f"/ai-models/connections/{v['id']}", json=same).json()["name"] == "Our CAIVA AI"
    assert api.put(f"/ai-models/connections/{v['id']}", json={**same, "api_key": "sk-other"}).status_code == 422
    audit = " ".join(str(a.__dict__) for a in db.query(AuditLog).all())
    assert server_key not in audit


def test_calls_on_caiva_key_count_as_caiva_spend_and_bank_key_calls_do_not():
    from types import SimpleNamespace
    from grc.services.ai_usage import CONNECTION_SOURCE, _billed_to
    assert _billed_to(SimpleNamespace(source="caiva")) == "explicit"
    assert _billed_to(SimpleNamespace(source="manual")) == CONNECTION_SOURCE


def test_caiva_ai_is_built_in_with_its_route_once_and_cannot_be_deleted(db, monkeypatch):
    """Case 1a needs no click: with the server key set, opening the providers list makes CAIVA's account and the
    route caiva-chat once; without the key nothing is made; the built-in account cannot be deleted."""
    from grc.ai_gateway.customer.models import AiGatewayRoute
    monkeypatch.delenv("AI_INTEGRATIONS_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    api = client(db)
    assert api.get("/ai-models/connections").json()["connections"] == []           # no server key: nothing made
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-caivaServerKey000000000000000000000002")
    conns = api.get("/ai-models/connections").json()["connections"]
    assert [(c["name"], c["caiva_key"]) for c in conns] == [(service.CAIVA_NAME, True)]
    routes = db.query(AiGatewayRoute).all()
    assert [(r.name, r.connection_id, r.model) for r in routes] == [("caiva-chat", conns[0]["id"], "gpt-4o-mini")]
    db.delete(routes[0])                                                            # an admin removes the route
    db.commit()
    assert len(api.get("/ai-models/connections").json()["connections"]) == 1        # made once: not again
    assert db.query(AiGatewayRoute).count() == 0
    assert api.delete(f"/ai-models/connections/{conns[0]['id']}").status_code == 422


def test_the_built_in_account_is_renamed_caivas_own_model_once_at_start_up():
    assert service.CAIVA_NAME == "CAIVA's own model"
    eng = create_engine("sqlite://")
    AiModelConnection.__table__.create(eng)
    rows = [(1, 1, "CAIVA AI (built in)", "caiva"), (2, 2, "CAIVA AI (built in)", "caiva"),
            (3, 2, "CAIVA's own model", "manual"), (4, 3, "CAIVA AI (built in)", "manual")]
    with eng.begin() as c:
        for i, t, name, src in rows:
            c.execute(text("INSERT INTO grc_ai_model_connections (id, tenant_id, name, provider, base_url, "
                           "allow_private_network, source, watch_usage) VALUES (:i, :t, :n, 'openai', 'u', 0, :s, 0)"),
                      {"i": i, "t": t, "n": name, "s": src})
    assert service.ensure_caiva_name(eng) == 1
    assert service.ensure_caiva_name(eng) == 0                                   # a second start changes nothing
    with eng.connect() as c:
        got = dict(c.execute(text("SELECT id, name FROM grc_ai_model_connections")).fetchall())
    # renamed; kept where the tenant already has a connection of that name; a manual one of the old name untouched
    assert got == {1: "CAIVA's own model", 2: "CAIVA AI (built in)", 3: "CAIVA's own model", 4: "CAIVA AI (built in)"}


def test_adding_a_key_makes_one_route_per_model_and_edit_and_delete_keep_them_in_step(db):
    """"Add your own key" makes the routes (owner 2026-12-14): one per model, named after it, else after the
    connection; an edit adds routes for new models only and deletes none; deleting the connection deletes its routes
    and takes them off keys limited to them."""
    from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRoute
    api = client(db)
    db.add(AiGatewayRoute(tenant_id=1, name="gpt-4o", connection_id=999, model="gpt-4o"))   # name already taken
    db.commit()
    cid = _create(api, models=["gpt-4o-mini", "gpt-4o"]).json()["id"]
    mine = lambda: {r.name: (r.model, r.enabled) for r in db.query(AiGatewayRoute).filter_by(connection_id=cid)}
    assert mine() == {"gpt-4o-mini": ("gpt-4o-mini", True), "OpenAI-prod-gpt-4o": ("gpt-4o", True)}
    assert "its routes gpt-4o-mini, OpenAI-prod-gpt-4o" in str(db.query(AuditLog).one().__dict__)
    r = api.put(f"/ai-models/connections/{cid}", json={"name": "OpenAI prod", "provider": "openai",
                                                       "models": ["gpt-4o-mini", "o3-mini"]})
    assert r.status_code == 200, r.text
    assert set(mine()) == {"gpt-4o-mini", "OpenAI-prod-gpt-4o", "o3-mini"}               # gpt-4o's route stays
    assert service._route_name("llama3:8b (q4)", "Lab", set()) == "llama3:8b-q4"
    assert service._route_name("m", "Lab", {"m", "Lab-m"}) == "Lab-m-2"
    db.add_all([AiGatewayKey(tenant_id=1, name="only o3", key_prefix="a", key_hash="h1", key_last4="1111", allowed_routes=["o3-mini"]),
                AiGatewayKey(tenant_id=1, name="mixed", key_prefix="b", key_hash="h2", key_last4="2222", allowed_routes=["gpt-4o", "o3-mini"])])
    db.commit()
    assert api.delete(f"/ai-models/connections/{cid}").status_code == 200
    assert mine() == {} and [r.name for r in db.query(AiGatewayRoute)] == ["gpt-4o"]
    assert {k.name: k.allowed_routes for k in db.query(AiGatewayKey)} == {"only o3": [], "mixed": ["gpt-4o"]}


def test_saving_a_connection_that_has_no_routes_makes_one_per_model(db):
    """A connection saved before routes were made with it (live 2026-12-14: "open ai") gets every model's route on
    its next save, even with the models unchanged; one that has routes only gets routes for newly added models."""
    from grc.ai_gateway.customer.models import AiGatewayRoute
    api = client(db)
    cid = _create(api, models=["gpt-4o-mini"]).json()["id"]
    db.query(AiGatewayRoute).filter_by(connection_id=cid).delete()          # as if saved before routes existed
    db.commit()
    body = {"name": "OpenAI prod", "provider": "openai", "models": ["gpt-4o-mini"]}
    assert api.put(f"/ai-models/connections/{cid}", json=body).status_code == 200
    assert [r.name for r in db.query(AiGatewayRoute).filter_by(connection_id=cid)] == ["gpt-4o-mini"]
