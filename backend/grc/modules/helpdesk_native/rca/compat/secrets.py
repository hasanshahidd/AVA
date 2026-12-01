"""Avacom keeps a tenant's own AI service key in its secret manager (``ai.settings``). In CAIVA (r16) the
store is the tenant's ``grc_hd_rca_settings.ai_key`` column, encrypted with the platform's credential helper
(``grc.crypto``: Fernet keyed from SESSION_SECRET), in the tenant database bound for the RCA. The key is
only ever decrypted to make an AI request; nothing here returns it to an API answer."""
import json

from grc.crypto import decrypt_secret, encrypt_secret


class ContextManager:
    def __init__(self, tenant_id=None, **_):
        self.tenant_id = tenant_id


class _TenantKeyStore:
    """One secret per tenant (the AI service key); ``name`` is Avacom's and is not needed here."""

    def __init__(self, tenant_id):
        self.tenant_id = tenant_id

    def _row(self, session, create: bool = False):
        from grc.models import HDRcaSettings
        row = session.query(HDRcaSettings).filter(HDRcaSettings.tenant_id == self.tenant_id).first()
        if row is None and create:
            row = HDRcaSettings(tenant_id=self.tenant_id, configuration={})
            session.add(row)
        return row

    def read_secret(self, _name, is_json: bool = False):
        from .db import existed_or_new_session
        with existed_or_new_session() as session:
            row = self._row(session)
            stored = row.ai_key if row is not None else None
        if not stored:
            raise FileNotFoundError("no AI key is saved for this tenant")
        value = decrypt_secret(stored)
        return json.loads(value) if is_json else value

    def write_secret(self, _name, value: str) -> None:
        from .db import existed_or_new_session
        with existed_or_new_session() as session:
            self._row(session, create=True).ai_key = encrypt_secret(value)
            session.commit()

    def delete_secret(self, _name) -> None:
        from .db import existed_or_new_session
        with existed_or_new_session() as session:
            row = self._row(session)
            if row is not None and row.ai_key is not None:
                row.ai_key = None
                session.commit()


class SecretManagerFactory:
    @staticmethod
    def get_secret_manager(context_manager=None):
        return _TenantKeyStore(getattr(context_manager, "tenant_id", None))
