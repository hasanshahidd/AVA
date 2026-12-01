# Ported from Avacom (avacom/ai/client.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The one way AVACOM reaches its AI service: every AI request takes its client and model from
``for_tenant``.

With the tenant's settings (``grc.modules.helpdesk_native.rca.ai.settings``): OpenAI at api.openai.com,
an Azure OpenAI resource (the model is the deployment's name), or any server
that speaks OpenAI's chat completions API at the address given, such as vLLM or
Ollama inside the bank. Those clients connect only where ``grc.modules.helpdesk_native.rca.ai.egress``
allows, follow no redirect, and carry nothing from the server's environment
(no OpenAI organization or project, no Azure AD token, no proxy). Without them:
the server's OpenAI client exactly as before (OPENAI_API_KEY, OPENAI_BASE_URL
and the model each caller names).

``check`` makes the tiny request behind the "Test connection" button. Its answer
names what went wrong only when the service answered like an OpenAI API; anything
else gets one generic message, so the button cannot map a network. The server's
log has the details.
"""

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

from grc.modules.helpdesk_native.rca.ai import egress
from grc.modules.helpdesk_native.rca.ai import settings as ai_settings
from grc.modules.helpdesk_native.rca.ai.settings import AISettings, AIUnavailable
from grc.modules.helpdesk_native.rca.compat.consts import OPENAI_MODEL_NAME
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

TEST_TIMEOUT_S = 10
TEST_PROMPT = "Reply with the word OK."
MAX_DETAIL_CHARS = 200
GENERIC = ("The service did not answer like an OpenAI API: check the address, the model, the key and the "
           "network path. The server's log has the details.")
_STATUS = {400: "The service refused the request", 401: "The service refused the API key",
           403: "The API key may not use this model or service",
           404: "The service has no such model or deployment",
           429: "The service is limiting this key's requests, or its quota is used up"}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Connection:
    client: Any  # an openai.OpenAI or openai.AzureOpenAI
    model: str
    source: str  # "tenant" or "server"
    masks: tuple[str, ...] = ()  # what to mask besides the usual (grc.modules.helpdesk_native.rca.rca.redaction.OPTIONAL)


def server_configured() -> bool:
    # CAIVA: the platform's AI configuration (AI_INTEGRATIONS_OPENAI_API_KEY or OPENAI_API_KEY)
    from grc.services.openai_client import check_ai_available
    return check_ai_available()


def configured(tenant_id: str | None) -> bool:
    """Whether the tenant's AI requests can be made, without reading its key."""
    try:
        settings = ai_settings.load(tenant_id) if tenant_id else None
    except AIUnavailable:
        return False
    return server_configured() if settings is None else settings.ready


def build(settings: AISettings, api_key: str | None, **options):
    """The client for a tenant's settings; ``options`` (timeout, max_retries) go to it as they are."""
    from openai import AzureOpenAI, OpenAI  # imported when used: the API runs without it configured

    http_client = egress.http_client(options.get("timeout"))
    if settings.provider == "azure_openai":
        if not api_key:  # else the client library would look for AZURE_OPENAI_API_KEY on the server
            raise AIUnavailable("Azure OpenAI needs its API key: enter it in Administration → AI provider.")
        client = AzureOpenAI(azure_endpoint=settings.base_url, api_key=api_key, api_version=settings.api_version,
                             http_client=http_client, **options)
        client._azure_ad_token = None  # read from AZURE_OPENAI_AD_TOKEN when not given: the server's, not theirs
    else:
        # a server inside the bank may take no key, but the client library always sends one
        client = OpenAI(api_key=api_key or "none", base_url=settings.base_url or ai_settings.OPENAI_URL,
                        http_client=http_client, **options)
    client.organization = client.project = None  # read from OPENAI_ORG_ID and OPENAI_PROJECT_ID otherwise
    return client


def for_tenant(tenant_id: str | None, server_model: str = OPENAI_MODEL_NAME, **options) -> Connection:
    """The client and model for the tenant's AI requests. ``server_model``: the model when the tenant
    uses the server's AI; ``options`` (timeout, max_retries) go to the client. Raises AIUnavailable."""
    settings = ai_settings.load(tenant_id) if tenant_id else None
    if settings is None:
        if not server_configured():
            raise AIUnavailable("AI is not set up (OPENAI_API_KEY).")
        # CAIVA: the platform's client (its base URL, tracing and the AI usage record of every call)
        from openai import OpenAI

        from grc.config import get_openai_api_key, get_openai_base_url
        from grc.services.ai_tracing import wrap_openai_for_tracing

        client = OpenAI(api_key=get_openai_api_key(), base_url=get_openai_base_url() or None, **options)
        return Connection(wrap_openai_for_tracing(client, feature="helpdesk_rca"), server_model, "server")
    if not settings.ready:
        raise AIUnavailable("The AI service has no API key: enter it in Administration → AI provider.")
    api_key = ai_settings.read_key(tenant_id, settings) if settings.api_key_set else None
    return Connection(build(settings, api_key, **options), settings.model, "tenant", settings.masks)


# --- asking ------------------------------------------------------------------------------------------------
class AskFailed(Exception):
    """The AI service did not answer. The message names the error's type, never its text."""


def ask(client, request: dict):
    """One chat completion."""
    try:
        return client.chat.completions.create(**request)
    except Exception as exc:
        raise AskFailed(f"the AI service failed ({type(exc).__name__})") from exc


# --- Test connection ----------------------------------------------------------------------------------------
def _refusal(exc: BaseException) -> egress.AddressRefused | None:
    """The egress refusal behind a connection error, if that is what it was."""
    seen = 0
    while exc is not None and seen < 10:
        if isinstance(exc, egress.AddressRefused):
            return exc
        exc, seen = exc.__cause__ or exc.__context__, seen + 1
    return None


def _openai_shaped(body) -> bool:
    """An error as OpenAI-compatible services send it: a message with a type or a code."""
    return isinstance(body, dict) and isinstance(body.get("message"), str) and (
        "type" in body or "code" in body)


def _detail(message: str, api_key: str | None) -> str:
    text = " ".join(message.split())
    if api_key and len(api_key) >= 8:  # not the "none" sent to a server that takes no key
        text = text.replace(api_key, "[KEY]")
    text = Redactor().text(text)
    return text if len(text) <= MAX_DETAIL_CHARS else text[: MAX_DETAIL_CHARS - 1] + "…"


def explain(exc: Exception, api_key: str | None = None) -> str:
    """What went wrong, for an administrator; never the key, and nothing about a service that does
    not answer like an OpenAI API."""
    import openai

    refusal = _refusal(exc)
    logger.warning("the AI connection test failed", extra={
        "error": type(exc).__name__, "cause": type(exc.__cause__).__name__ if exc.__cause__ else None,
        "status": getattr(exc, "status_code", None), "refused": str(refusal) if refusal else None})
    if refusal is not None:
        return f"CAIVA may not connect to this address: {refusal}."
    if isinstance(exc, openai.APIStatusError) and _openai_shaped(exc.body) and exc.status_code in _STATUS:
        status = exc.status_code
        detail = "" if status in (401, 403) else _detail(exc.body["message"], api_key)
        return f"{_STATUS[status]} ({status})" + (f": {detail}" if detail else ".")
    return GENERIC


def check(connection: Connection) -> dict:
    """One tiny request: whether the service answers like an OpenAI API, and how fast."""
    api_key = getattr(connection.client, "api_key", None)  # so that no answer can repeat it
    started = time.monotonic()
    try:
        completion = connection.client.chat.completions.create(
            model=connection.model, messages=[{"role": "user", "content": TEST_PROMPT}])
    except Exception as exc:
        return {"ok": False, "message": explain(exc, api_key if isinstance(api_key, str) else None),
                "model": connection.model, "latency_ms": None}
    elapsed = round((time.monotonic() - started) * 1000)
    choices = getattr(completion, "choices", None)
    if not isinstance(choices, list) or not choices or getattr(choices[0], "message", None) is None:
        logger.warning("the AI connection test got no chat completion")
        return {"ok": False, "message": GENERIC, "model": connection.model, "latency_ms": None}
    answered = getattr(completion, "model", None)
    shown = " ".join(answered.split())[:100] if isinstance(answered, str) and answered.strip() else connection.model
    return {"ok": True, "message": f"The service answered in {elapsed} ms.", "model": shown, "latency_ms": elapsed}


def test(tenant_id: str, wanted: AISettings | None = None, api_key: str | None = None,
         server_model: str = OPENAI_MODEL_NAME) -> dict:
    """Test the settings an administrator entered (``wanted``, with the key entered, if any), or
    without them what the tenant's AI requests use now. Raises InvalidSettings and AIUnavailable."""
    options = {"timeout": TEST_TIMEOUT_S, "max_retries": 0}
    if wanted is None:
        return check(for_tenant(tenant_id, server_model, **options))
    key = ai_settings.key_for_test(tenant_id, wanted, api_key)
    try:
        client = build(wanted, key, **options)
    except AIUnavailable:
        raise
    except Exception as exc:  # the client library refused the settings
        return {"ok": False, "message": explain(exc, key), "model": wanted.model, "latency_ms": None}
    return check(Connection(client, wanted.model, "tenant"))
