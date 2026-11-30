# Ported from Avacom (avacom/memory/settings.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The tenant's memory settings, stored as ``memory`` in its configuration.

- ``embeddings`` (off by default): episodes and the incident being compared are
  also embedded by the tenant's AI service (``grc.modules.helpdesk_native.rca.ai.client``, the
  OpenAI-compatible /embeddings call, which in-bank model servers offer too).
  The text similarity then blends both. Without it the memory is pure Python.
- ``embedding_model``: the embedding model (Azure: its deployment). OpenAI and
  the server's AI default to DEFAULT_EMBEDDING_MODEL; an Azure or OpenAI-compatible
  service needs it named.
- ``auto_playbooks`` (on by default): a resolved incident redrafts the playbooks
  of its kind of problem and its cause with the AI. Off: only on request.
"""

import logging
import re
from dataclasses import asdict, dataclass

from grc.modules.helpdesk_native.rca.ai import settings as ai_settings
from grc.modules.helpdesk_native.rca.ai.settings import AIUnavailable
from grc.modules.helpdesk_native.rca.compat.db import get_tenant_config, write_tenant_config

CONFIG_KEY = "memory"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}$")
logger = logging.getLogger(__name__)


class InvalidMemorySettings(ValueError):
    """The message is safe to show."""


@dataclass(frozen=True)
class MemorySettings:
    embeddings: bool = False
    embedding_model: str | None = None
    auto_playbooks: bool = True

    def as_dict(self) -> dict:
        return asdict(self)


def _configuration(tenant_id: str) -> dict:
    try:
        configuration = get_tenant_config(tenant_id)
    except Exception:
        logger.exception("could not read the tenant's memory settings", extra={"tenant_id": tenant_id})
        return {}
    return configuration if isinstance(configuration, dict) else {}


def load(tenant_id: str) -> MemorySettings:
    raw = _configuration(tenant_id).get(CONFIG_KEY)
    if not isinstance(raw, dict):
        return MemorySettings()
    model = raw.get("embedding_model")
    return MemorySettings(embeddings=raw.get("embeddings") is True,
                          embedding_model=model if isinstance(model, str) and _MODEL.match(model) else None,
                          auto_playbooks=raw.get("auto_playbooks") is not False)


def embedding_model(tenant_id: str, settings: MemorySettings) -> str | None:
    """The embedding model to ask for, or None when the tenant's AI service needs one named."""
    if settings.embedding_model:
        return settings.embedding_model
    try:
        ai = ai_settings.load(tenant_id)
    except AIUnavailable:
        return None
    return DEFAULT_EMBEDDING_MODEL if ai is None or ai.provider == "openai" else None


def save(tenant_id: str, wanted: MemorySettings) -> MemorySettings:
    """Raises InvalidMemorySettings, and AttributeError when the tenant has no row."""
    if wanted.embedding_model is not None and not _MODEL.match(wanted.embedding_model):
        raise InvalidMemorySettings("The embedding model is a model or deployment name, without spaces.")
    if wanted.embeddings and embedding_model(tenant_id, wanted) is None:
        raise InvalidMemorySettings("Name the embedding model (or Azure deployment) of your AI service.")
    current = get_tenant_config(tenant_id)  # a read that fails must not lead to writing over the rest
    if current is not None and not isinstance(current, dict):
        raise InvalidMemorySettings("The tenant's configuration cannot be read, so nothing was changed.")
    configuration = {**(current or {}), CONFIG_KEY: wanted.as_dict()}
    write_tenant_config(tenant_id, configuration)
    return wanted
