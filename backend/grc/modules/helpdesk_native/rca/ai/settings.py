# Ported from Avacom (avacom/ai/settings.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Which AI service a tenant uses, set by its administrators (Settings → AI).

Stored as ``ai`` in the tenant's configuration: the provider, the model, the
service's address, the masking option and who changed them last. The API key
goes to the secret manager (``<tenant>_aiservicekey``) and never comes back out:
the configuration only says whether one is set and its last four characters.
A key belongs to the service it was entered for, so changing the provider or
the address drops it unless a new one comes with the change; the secret names
that service too, and a key read for another one is refused.

Addresses: Azure OpenAI only at *.openai.azure.com or *.cognitiveservices.azure.com;
an OpenAI-compatible endpoint over http:// only with ``allow_http`` (the key and
the data then cross the network unencrypted). Which machines an address may reach
is ``grc.modules.helpdesk_native.rca.ai.egress``'s decision, made again at every connection.

A tenant without ``ai`` (also one without a tenant row, which has no
configuration at all) has chosen nothing and uses the server's AI as before
(OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL_NAME). Settings that exist but
cannot be read turn the AI off for the tenant: its data never falls back to
another service.
"""

import datetime
import ipaddress
import json
import logging
import re
import socket
from dataclasses import asdict, dataclass, replace
from urllib.parse import urlsplit

from grc.modules.helpdesk_native.rca.ai import egress
from grc.modules.helpdesk_native.rca.compat.db import get_tenant_config, write_tenant_config
from grc.modules.helpdesk_native.rca.compat.secrets import ContextManager
from grc.modules.helpdesk_native.rca.rca.redaction import OPTIONAL
from grc.modules.helpdesk_native.rca.compat.secrets import SecretManagerFactory

PROVIDERS = {"openai": "OpenAI", "azure_openai": "Azure OpenAI", "openai_compatible": "OpenAI-compatible endpoint"}
CONFIG_KEY = "ai"  # in the tenant's configuration
OPENAI_URL = "https://api.openai.com/v1"
AZURE_API_VERSION = "2024-10-21"  # the first GA version with JSON-schema answers
AZURE_HOSTS = (".openai.azure.com", ".cognitiveservices.azure.com")
MAX_MODEL_CHARS = 200
MAX_URL_CHARS = 500
MAX_KEY_CHARS = 4_000
HINT_CHARS = 4
HINT_MIN_KEY_CHARS = 12  # a shorter key shows none of its characters
_API_VERSION = re.compile(r"^\d{4}-\d{2}-\d{2}(?:-preview)?$")
_UNREADABLE = "The saved AI settings cannot be read: an administrator should save them again in Administration → AI provider."

logger = logging.getLogger(__name__)


class AIUnavailable(Exception):
    """The AI cannot be used as set; the message is safe to show (it never holds the key)."""


class InvalidSettings(ValueError):
    """What an administrator entered cannot be used; the message says why and never repeats the key."""


@dataclass(frozen=True)
class AISettings:
    provider: str
    model: str
    base_url: str | None = None     # Azure: the resource's endpoint; OpenAI-compatible: the API's base URL
    api_version: str | None = None  # Azure only
    api_key_set: bool = False
    api_key_hint: str | None = None
    mask_ip_addresses: bool = False
    allow_http: bool = False  # an http:// address, chosen knowing it is unencrypted
    updated_by: str | None = None
    updated_at: str | None = None

    @property
    def needs_key(self) -> bool:
        """A model inside the bank (vLLM, Ollama) may take requests without a key."""
        return self.provider != "openai_compatible"

    @property
    def ready(self) -> bool:
        return self.api_key_set or not self.needs_key

    @property
    def masks(self) -> tuple[str, ...]:
        """The optional masks (``grc.modules.helpdesk_native.rca.rca.redaction.OPTIONAL``) the tenant asked for."""
        return ("ip address",) if self.mask_ip_addresses else ()

    def same_service(self, other: "AISettings | None") -> bool:
        """Whether a key entered for ``other`` may be sent here."""
        return other is not None and (self.provider, self.base_url) == (other.provider, other.base_url)


def _plain(text: str) -> bool:
    return bool(text) and not any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in text)


def _numeric(host: str) -> bool:
    """A host that the resolver reads as an IPv4 address written another way (0xa9fea9fe, 2852039166)."""
    try:
        socket.inet_aton(host)
    except (OSError, ValueError):
        return False
    return True


def _host(provider: str, host: str) -> None:
    if provider == "azure_openai" and not host.endswith(AZURE_HOSTS):
        raise InvalidSettings("An Azure OpenAI endpoint ends in .openai.azure.com or .cognitiveservices.azure.com.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None  # a host name: checked again whenever the client connects
    if literal is None and _numeric(host):
        raise InvalidSettings("Write an IPv4 address as four decimal numbers, such as 10.20.0.15.")
    reason = egress.refused(literal) if literal is not None else None
    if reason:
        raise InvalidSettings(f"CAIVA may not connect there: it is {reason}.")


def _address(provider: str, value, allow_http: bool = False) -> str | None:
    if provider == "openai":
        return None
    name, secure_only = PROVIDERS[provider], provider == "azure_openai"
    text = value.strip().rstrip("/") if isinstance(value, str) else ""
    if not text:
        raise InvalidSettings(f"{name} needs the service's address.")
    if len(text) > MAX_URL_CHARS or not _plain(text):
        raise InvalidSettings("The address is too long or holds spaces.")
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 -- a port that is not a number raises here
    except ValueError as exc:
        raise InvalidSettings("The address is not a valid URL.") from exc
    if parts.scheme not in (("https",) if secure_only else ("http", "https")) or not parts.hostname:
        raise InvalidSettings("The address must start with https://." if secure_only
                              else "The address must start with http:// or https://.")
    if parts.username or parts.password:
        raise InvalidSettings("Put the key in the API key field, not in the address.")
    if parts.query or parts.fragment:
        raise InvalidSettings("The address takes no query (?) or fragment (#).")
    if parts.scheme == "http" and not allow_http:
        raise InvalidSettings("An http:// address sends the key and the data unencrypted: allow plain http to "
                              "use it, or use https://.")
    _host(provider, parts.hostname)
    return text


def entered(provider, model, base_url=None, api_version=None, mask_ip_addresses=False,
            allow_http=False) -> AISettings:
    """Checked settings without their key. Raises InvalidSettings."""
    if provider not in PROVIDERS:
        raise InvalidSettings(f"The provider must be one of {', '.join(PROVIDERS)}.")
    model = model.strip() if isinstance(model, str) else ""
    if not model or len(model) > MAX_MODEL_CHARS or not _plain(model):
        what = "deployment name" if provider == "azure_openai" else "model name"
        raise InvalidSettings(f"Enter the {what}, without spaces, in at most {MAX_MODEL_CHARS} characters.")
    version = None
    if provider == "azure_openai":
        version = api_version.strip() if isinstance(api_version, str) and api_version.strip() else AZURE_API_VERSION
        if not _API_VERSION.match(version):
            raise InvalidSettings("The API version looks like 2024-10-21 or 2025-04-01-preview.")
    if not isinstance(mask_ip_addresses, bool) or not isinstance(allow_http, bool):
        raise InvalidSettings("Masking IP addresses and plain http are on or off.")
    base_url = _address(provider, base_url, allow_http)
    return AISettings(provider=provider, model=model, base_url=base_url, api_version=version,
                      mask_ip_addresses=mask_ip_addresses, allow_http=allow_http and base_url is not None
                      and base_url.startswith("http://"))


def from_configuration(configuration: dict | None) -> AISettings | None:
    """The tenant's settings; None when it has none (the server's AI). Raises AIUnavailable when they
    cannot be read."""
    if configuration is not None and not isinstance(configuration, dict):
        logger.warning("the tenant's configuration cannot be read", extra={"kind": type(configuration).__name__})
        raise AIUnavailable(_UNREADABLE)
    stored = (configuration or {}).get(CONFIG_KEY)
    if stored is None:
        return None
    try:
        settings = entered(stored["provider"], stored["model"], stored.get("base_url"), stored.get("api_version"),
                           stored.get("mask_ip_addresses", False), stored.get("allow_http", False))
        key_set, hint = stored.get("api_key_set", False), stored.get("api_key_hint")
        if not isinstance(key_set, bool):
            raise InvalidSettings("api_key_set")
    except (AttributeError, KeyError, TypeError, InvalidSettings) as exc:
        logger.warning("the tenant's AI settings cannot be read", extra={"error": type(exc).__name__})
        raise AIUnavailable(_UNREADABLE) from exc
    return replace(settings, api_key_set=key_set, api_key_hint=hint if isinstance(hint, str) else None,
                   updated_by=stored.get("updated_by"), updated_at=stored.get("updated_at"))


def load(tenant_id: str) -> AISettings | None:
    """None: the Help Desk uses CAIVA's own AI (the server's key), like every other CAIVA feature. Settings a tenant
    saved on the old Administration → AI provider page stay stored but are no longer read (owner, 2026-12-14)."""
    return None


def stored_masks(tenant_id: str) -> tuple[str, ...]:
    """The optional masks the tenant asked for, read from what is stored without checking the rest of its
    settings, so that settings the server now refuses (an address outside the egress rules) still mask. Every
    optional mask when the settings cannot be read: text that leaves AVACOM is then masked the most."""
    every = tuple(OPTIONAL)
    try:
        configuration = get_tenant_config(tenant_id)
    except Exception:
        logger.exception("the tenant's configuration cannot be read for its masks", extra={"tenant_id": tenant_id})
        return every
    if configuration is None:
        return ()
    if not isinstance(configuration, dict):
        return every
    stored = configuration.get(CONFIG_KEY)
    if stored is None:
        return ()
    flag = stored.get("mask_ip_addresses", False) if isinstance(stored, dict) else None
    if not isinstance(flag, bool):
        return every
    return ("ip address",) if flag else ()


def _loaded_or_none(configuration: dict) -> AISettings | None:
    try:
        return from_configuration(configuration)
    except AIUnavailable:
        return None  # unreadable settings are simply replaced


def _configuration(tenant_id: str) -> dict:
    """The tenant's configuration, to change. Raises AIUnavailable when it is not a mapping."""
    configuration = get_tenant_config(tenant_id) or {}
    if not isinstance(configuration, dict):
        raise AIUnavailable("The tenant's configuration cannot be read, so the AI settings were not changed.")
    return configuration


# --- the key ----------------------------------------------------------------------------------------------
def secret_name(tenant_id: str) -> str:
    """One word after the tenant, so that no provider's ``<tenant>_<type>_<id>`` can name it."""
    return f"{tenant_id}_aiservicekey"


def _secrets(tenant_id: str):
    return SecretManagerFactory.get_secret_manager(ContextManager(tenant_id=tenant_id))


def checked_key(api_key: str | None) -> str | None:
    """None: no key entered; "": remove the key; else the key, stripped. Raises InvalidSettings."""
    if api_key is None:
        return None
    key = api_key.strip()
    if key and (len(key) > MAX_KEY_CHARS or not _plain(key)):
        raise InvalidSettings("The API key is too long or holds spaces or line breaks.")
    return key


def hint(key: str) -> str | None:
    return key[-HINT_CHARS:] if len(key) >= HINT_MIN_KEY_CHARS else None


def _secret(settings: AISettings, key: str) -> str:
    """The key with the service it was entered for."""
    return json.dumps({"key": key, "provider": settings.provider, "base_url": settings.base_url})


def read_key(tenant_id: str, settings: AISettings) -> str:
    """The saved key, only for the service it was entered for. Raises AIUnavailable."""
    try:
        stored = _secrets(tenant_id).read_secret(secret_name(tenant_id), is_json=True)
        key, service = stored["key"], (stored["provider"], stored["base_url"])
    except Exception as exc:
        logger.warning("the AI service's key could not be read",
                       extra={"tenant_id": tenant_id, "error": type(exc).__name__})
        raise AIUnavailable("The AI service's API key could not be read: enter it again in Administration → AI provider.") from exc
    if service != (settings.provider, settings.base_url) or not isinstance(key, str) or not key:
        logger.warning("the saved AI key belongs to another service", extra={"tenant_id": tenant_id})
        raise AIUnavailable("The saved API key was entered for another service: enter it again in Administration → AI provider.")
    return key


def _missing(exc: Exception) -> bool:
    """Whether a secret manager said the secret does not exist (file, GCP, Vault, Kubernetes, AWS)."""
    if isinstance(exc, FileNotFoundError) or type(exc).__name__ in ("NotFound", "InvalidPath"):
        return True
    if getattr(exc, "status", None) == 404:
        return True
    response = getattr(exc, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ResourceNotFoundException"


def _drop_key(tenant_id: str) -> None:
    """Delete the saved key. Raises AIUnavailable when it may still be stored."""
    try:
        _secrets(tenant_id).delete_secret(secret_name(tenant_id))
    except Exception as exc:
        if _missing(exc):
            return
        logger.error("the AI key could not be deleted", extra={"tenant_id": tenant_id, "error": type(exc).__name__})
        raise AIUnavailable("The saved API key could not be removed from the secret manager, so nothing was "
                            "changed. Try again.") from exc


def _missing_key(wanted: AISettings, current: AISettings | None) -> InvalidSettings:
    elsewhere = current is not None and current.api_key_set and not wanted.same_service(current)
    return InvalidSettings(f"Enter the API key for {PROVIDERS[wanted.provider]}."
                           + (" The saved key was entered for another service." if elsewhere else ""))


def key_for_test(tenant_id: str, wanted: AISettings, api_key: str | None) -> str | None:
    """The key a test sends: the one entered, else the saved one if it was entered for this same service."""
    key = checked_key(api_key)
    if key:
        return key
    current = _loaded_or_none(get_tenant_config(tenant_id) or {})
    if key is None and wanted.same_service(current) and current.api_key_set:
        return read_key(tenant_id, wanted)
    if wanted.needs_key:
        raise _missing_key(wanted, current)
    return None


# --- changes ----------------------------------------------------------------------------------------------
def save(tenant_id: str, wanted: AISettings, api_key: str | None, changed_by: str | None) -> AISettings:
    """Store the settings. ``api_key``: None holds the saved key when it was entered for the same
    service, "" removes it, anything else replaces it. The secret changes first: if that fails,
    nothing changed; if the settings then fail, a key bound to another service is refused when read.
    Raises InvalidSettings, AIUnavailable, and AttributeError when the tenant does not exist."""
    configuration = _configuration(tenant_id)
    current = _loaded_or_none(configuration)
    key = checked_key(api_key)
    holds = key is None and wanted.same_service(current) and current.api_key_set
    if wanted.needs_key and not (key or holds):
        raise _missing_key(wanted, current)
    if key:
        _secrets(tenant_id).write_secret(secret_name(tenant_id), _secret(wanted, key))
    elif not holds:
        _drop_key(tenant_id)
    saved = replace(wanted, api_key_set=bool(key) or holds,
                    api_key_hint=hint(key) if key else (current.api_key_hint if holds else None),
                    updated_by=changed_by,
                    updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"))
    write_tenant_config(tenant_id, {**configuration, CONFIG_KEY: asdict(saved)})
    return saved


def remove(tenant_id: str) -> None:
    """Back to the server's AI: the key goes first (if that fails, nothing changed), then the settings."""
    configuration = _configuration(tenant_id)
    _drop_key(tenant_id)
    write_tenant_config(tenant_id, {name: value for name, value in configuration.items() if name != CONFIG_KEY})
