"""AI model connections table (registered by one star-import in grc/models/__init__.py; create_all builds it)."""
import json

from ...models._00_base import (JSON, Base, Boolean, Column, DateTime, ForeignKey, Integer, String, Text,
                                UniqueConstraint, datetime)

__all__ = ["AiModelConnection"]


CAIVA_SOURCE = "caiva"   # the account that uses CAIVA's own server key (owner 2026-12-14)


class AiModelConnection(Base):
    """One model provider a tenant connected (plan §8.21), used by LLM evaluations and the customer AI gateway.
    The API key is stored encrypted together with the provider and address it was entered for (service.py);
    it never leaves the server: answers carry only api_key_set and the last four characters."""

    __tablename__ = "grc_ai_model_connections"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    provider = Column(String(32), nullable=False)
    base_url = Column(String(500), nullable=False)
    api_version = Column(String(40), nullable=True)        # Azure OpenAI only
    api_key_enc = Column(Text, nullable=True)              # grc.crypto: {"key", "provider", "base_url"}
    api_key_hint = Column(String(8), nullable=True)
    models = Column(JSON, default=list)                    # model / deployment names, declared or listed
    allow_private_network = Column(Boolean, nullable=False, default=False)
    source = Column(String(16), nullable=False, default="manual")   # manual | ai_inventory
    ai_item_ref = Column(String(200), nullable=True)        # "{host_id}:{key}" when made from an AI item
    # where the key is used (ai_keys): fingerprint of the saved key, and the provider's read-only usage key
    key_fp = Column(String(32), nullable=True, index=True)
    watch_usage = Column(Boolean, nullable=False, default=False)
    usage_key_enc = Column(Text, nullable=True)             # grc.crypto: {"key", "provider", "purpose": "usage"}
    usage_key_hint = Column(String(8), nullable=True)
    usage_pulled_at = Column(DateTime, nullable=True)
    usage_error = Column(String(300), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_model_connection_name"),)

    def seal(self, key: str | None) -> None:
        """Store `key` (None: none) bound to this row's provider and address, with its hint."""
        from grc.crypto import encrypt_secret
        from grc.modules.helpdesk_native.rca.ai.settings import hint
        from grc.modules.ai_keys.service import fingerprint
        if not key:
            self.api_key_enc = self.api_key_hint = self.key_fp = None
            return
        self.api_key_enc = encrypt_secret(json.dumps({"key": key, "provider": self.provider, "base_url": self.base_url}))
        self.api_key_hint = hint(key)
        self.key_fp = fingerprint(key)

    def seal_usage(self, key: str | None) -> None:
        """Store the provider's usage (admin) key, bound to this row's provider; None removes it."""
        from grc.crypto import encrypt_secret
        from grc.modules.helpdesk_native.rca.ai.settings import hint
        if not key:
            self.usage_key_enc = self.usage_key_hint = None
            return
        self.usage_key_enc = encrypt_secret(json.dumps({"key": key, "provider": self.provider, "purpose": "usage"}))
        self.usage_key_hint = hint(key)

    def usage_secret(self) -> str | None:
        """The saved usage key, only for the provider it was entered for. Raises KeyUnreadable."""
        if not self.usage_key_enc:
            return None
        from grc.crypto import decrypt_secret
        try:
            stored = json.loads(decrypt_secret(self.usage_key_enc))
            key, provider = stored["key"], stored["provider"]
        except Exception as exc:  # noqa: BLE001 - never the details
            raise KeyUnreadable("The saved usage key cannot be read: enter it again.") from exc
        if provider != self.provider or not isinstance(key, str) or not key:
            raise KeyUnreadable("The saved usage key was entered for another provider: enter it again.")
        return key

    def secret(self) -> str | None:
        """The saved key, only for the provider and address it was entered for. Raises KeyUnreadable.
        CAIVA's built-in account (source "caiva") answers CAIVA's own server key, never stored in the row."""
        if self.source == CAIVA_SOURCE:
            from grc.config import get_openai_api_key
            key = get_openai_api_key()
            if not key:
                raise KeyUnreadable("CAIVA's own AI key is not set on this server.")
            return key
        if not self.api_key_enc:
            return None
        from grc.crypto import decrypt_secret
        try:
            stored = json.loads(decrypt_secret(self.api_key_enc))
            key, service = stored["key"], (stored["provider"], stored["base_url"])
        except Exception as exc:  # noqa: BLE001 - rotated SESSION_SECRET, tampered row: never the details
            raise KeyUnreadable("The saved API key cannot be read: enter it again.") from exc
        if service != (self.provider, self.base_url) or not isinstance(key, str) or not key:
            raise KeyUnreadable("The saved API key was entered for another service: enter it again.")
        return key


class KeyUnreadable(Exception):
    """The connection's saved key cannot be used; the message is safe to show."""
