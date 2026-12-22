"""The spec file behind each catalogued API (one row per API asset). Kept off grc_it_assets because a spec
can be megabytes and the asset list loads every asset row. Registered by one star-import in
grc/models/__init__.py; create_all builds it (additive, no migration)."""
from ...models._00_base import (Base, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint,
                                datetime)

__all__ = ["ApiSpec", "ApiTestUser", "ApiCatalogueSettings"]


class ApiSpec(Base):
    """The API's uploaded or discovered spec, as the scanners get it, plus its one login (encrypted)."""

    __tablename__ = "grc_api_specs"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, ForeignKey("grc_it_assets.id", ondelete="CASCADE"), nullable=False, index=True)
    spec_format = Column(String(20), nullable=False)      # openapi3 | swagger2 | postman | graphql
    filename = Column(String(255), nullable=True)
    source_url = Column(String(500), nullable=True)       # where the probe found it (None for an upload)
    # OpenAPI JSON (Postman already converted) or the GraphQL SDL text
    document = Column(Text, nullable=False)
    # one login for the scan: header name + scheme, value encrypted (grc.crypto); never sent to the browser
    auth_header = Column(String(80), nullable=True)
    auth_scheme = Column(String(20), nullable=True)       # bearer | raw
    auth_secret_encrypted = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("asset_id", name="uq_api_spec_asset"),)


class ApiTestUser(Base):
    """One test login for an API (plan: "API login" test users), for the role/ID-swap checks (BOLA/BFLA):
    up to 3 per role. The token is encrypted like CredentialProfile secrets and never sent to the browser;
    a scan hands each one to the container as its own env var (AVA_API_TOKEN_U<n>), never on argv."""

    __tablename__ = "grc_api_test_users"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, ForeignKey("grc_it_assets.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(40), nullable=False)            # e.g. customer, teller, admin
    role_level = Column(Integer, nullable=False, default=1)   # higher = more privileged
    label = Column(String(80), nullable=True)            # e.g. "test customer A" (never a real customer)
    auth_secret_encrypted = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ApiCatalogueSettings(Base):
    """Per-tenant API catalogue settings: how many API scans may run at once, and the whole-catalogue schedule
    (same shape as discovery campaigns: schedule_seconds + next_run_at, null = manual only)."""

    __tablename__ = "grc_api_catalogue_settings"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, unique=True, index=True)
    max_parallel = Column(Integer, nullable=False, default=2)
    schedule_seconds = Column(Integer, nullable=True)
    schedule_depth = Column(String(10), nullable=True)
    next_run_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
