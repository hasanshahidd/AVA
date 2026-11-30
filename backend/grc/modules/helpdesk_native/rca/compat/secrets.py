"""Avacom keeps a tenant's own AI service key in its secret manager (Settings → AI). CAIVA's RCA uses the
platform's AI configuration (``grc.config`` / ``grc.services.openai_client``), so a tenant cannot save a
key of its own: the store refuses, and ``ai.settings.load`` finds no tenant settings."""


class ContextManager:
    def __init__(self, tenant_id=None, **_):
        self.tenant_id = tenant_id


class _NoStore:
    def read_secret(self, *_, **__):
        raise FileNotFoundError("no per-tenant AI key in CAIVA")

    def write_secret(self, *_, **__):
        raise PermissionError("CAIVA uses the platform AI configuration; a tenant key cannot be saved")

    def delete_secret(self, *_, **__):
        raise FileNotFoundError("no per-tenant AI key in CAIVA")


class SecretManagerFactory:
    @staticmethod
    def get_secret_manager(context_manager=None):
        return _NoStore()
