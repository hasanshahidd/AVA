"""A database connected from Asset Discovery, made checkable: CIS and DB Health need its product + version on the asset
(os_normalized, e.g. "postgresql-16") and its login as a connection bound to that asset."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from grc.crypto import decrypt_secret
from grc.models import CredentialProfile, IntegrationConnection, ITAsset
from grc.modules.compliance_plugins.runners.database_rules import product_label

from .login_edit import DB_KINDS

logger = logging.getLogger(__name__)


def bound_connections(db: Session, tenant_id: int, asset_ids, integration_type: Optional[str] = None) -> list:
    """The connections saved for exactly these assets (credentials_extra_json["asset_id"])."""
    from grc.modules.compliance_plugins.services.connection_matcher import bound_asset_id
    q = db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tenant_id)
    if integration_type:
        q = q.filter(IntegrationConnection.integration_type == integration_type)
    ids = set(asset_ids)
    return [c for c in q.order_by(IntegrationConnection.id).all() if bound_asset_id(c) in ids]


def own_connections(db: Session, tenant_id: int, asset_ids, integration_type: str) -> list:
    """Only the ones saved here, never a login somebody set up for the asset themselves."""
    return [c for c in bound_connections(db, tenant_id, asset_ids, integration_type)
            if c.credentials_extra_json.get("origin") == "discovery"]


def forget_login(conn: IntegrationConnection) -> None:
    """Switch a connection off and drop every copy of its password."""
    conn.is_active, conn.status, conn.password = False, "disconnected", None
    if isinstance(conn.credentials_extra_json, dict):
        conn.credentials_extra_json = {k: v for k, v in conn.credentials_extra_json.items() if not k.endswith("_password")}


def register_database(db: Session, asset: ITAsset, kind: str, creds: Dict[str, Any], profile: CredentialProfile) -> bool:
    """Read the version from the server and save the login for this asset. Called after the login worked.
    A second call updates the same connection. A host that already has its own OS keeps it: False, nothing changed."""
    from grc.modules.compliance_plugins.services.os_detector import detect_for_runner_full
    if asset.os_normalized and not product_label(asset.os_normalized):
        return False
    itype, default_port = DB_KINDS[kind]
    family, version, key, build, _edition = detect_for_runner_full(itype, creds)
    if build:       # without a version the key would pick another version's benchmark
        asset.os_family, asset.os_version, asset.os_normalized, asset.os_build = family, version, key, build
    else:
        logger.warning("database asset %s: version not read: %s", asset.id, version)

    port = int(creds.get(f"{kind}_port") or default_port)
    extra = {"asset_id": asset.id, "origin": "discovery", f"{kind}_host": creds.get(f"{kind}_host"), f"{kind}_port": port,
             f"{kind}_database": creds.get(f"{kind}_database")}
    if kind == "oracle":
        extra["oracle_service_name"] = creds.get("oracle_service_name")
    conn = next(iter(own_connections(db, asset.tenant_id, [asset.id], itype)), None)
    if conn is None:
        host = asset.host_name or asset.ip_address
        conn = IntegrationConnection(tenant_id=asset.tenant_id, integration_type=itype, category="compliance_db",
                                     connection_name=f"Discovery — {host} ({kind} {port}, asset {asset.id})",
                                     console_url=host, auth_method="basic")
        db.add(conn)
    conn.console_port, conn.username = port, creds.get(f"{kind}_username")
    conn.password = profile.secret_encrypted    # the same encrypted value, so deleting the saved login finds this copy
    conn.credentials_extra_json = extra
    conn.is_active, conn.status = True, "connected"
    db.flush()
    return True


def register_from_saved_login(db: Session, asset: ITAsset) -> bool:
    """For a database connected before its version and login were kept: read them now with its saved login. One that
    has a connection, also a switched-off one (somebody disconnected it), is left alone."""
    prof = db.get(CredentialProfile, asset.credential_profile_id) if asset.credential_profile_id else None
    kind = (prof.kind or "").lower() if prof is not None and prof.is_active else ""
    if kind not in DB_KINDS or not asset.ip_address or asset.parent_asset_id:
        return False
    if bound_connections(db, asset.tenant_id, [asset.id], DB_KINDS[kind][0]):
        return False
    from .deep_collect import typed_credentials_dict
    extra = prof.extra_json if isinstance(prof.extra_json, dict) else {}
    creds = typed_credentials_dict(kind, asset.ip_address, prof.port or DB_KINDS[kind][1], prof.username or "",
                                   decrypt_secret(prof.secret_encrypted) or "", extra.get(f"{kind}_database"))
    return register_database(db, asset, kind, creds, prof)
