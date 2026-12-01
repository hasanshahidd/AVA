"""Help Desk integrations (P5): machine API keys, alert-to-ticket links, outbound webhooks.

  grc_itsm_api_keys      a hashed key a machine caller sends as X-API-Key
  grc_itsm_alert_links   one row per (source, fingerprint): the ticket an alert opened
  grc_itsm_webhooks      outbound subscriptions (generic JSON or a Microsoft Teams channel)
  grc_itsm_api_idempotency  r18-api: Idempotency-Key replays for the REST API

New tables only (create_all), in their own grc_itsm_* namespace so the Help Desk's
grc_hd_* tables stay owned by the Help Desk module.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, String, Text, UniqueConstraint

from grc.models import Base


class ItsmApiKey(Base):
    __tablename__ = "grc_itsm_api_keys"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    key_prefix = Column(String(16), nullable=False)               # shown in the UI to tell keys apart
    key_hash = Column(String(64), nullable=False, unique=True)    # sha256 hex of the full key
    scopes = Column(JSON, nullable=False, default=list)           # tickets:create, alerts:ingest
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    # r5-ops: where this key's tickets route (team wins; else the department's default team).
    # itsm_seed ALTERs them into existing tenant DBs.
    default_department_id = Column(Integer, nullable=True)
    default_team_id = Column(Integer, nullable=True)
    # r18-api: REST API keys (public_api.py). itsm_seed ALTERs them into existing tenant DBs.
    acting_as = Column(String(255), nullable=True)      # the service user the key acts as (audit, permissions)
    ip_allow = Column(JSON, nullable=True)              # CIDR list; empty/null = any address
    expires_at = Column(DateTime, nullable=True)        # null = never
    last_used_ip = Column(String(64), nullable=True)


class ItsmApiIdempotency(Base):
    """r18-api: one row per (key, Idempotency-Key) for 24 hours: a retried POST replays the stored answer."""
    __tablename__ = "grc_itsm_api_idempotency"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    key_id = Column(Integer, nullable=False)
    idem_key = Column(String(255), nullable=False)
    request_hash = Column(String(64), nullable=False)   # sha256 of method + path + body: a reuse must match
    status_code = Column(Integer, nullable=True)        # null while the first request is still running
    response = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    __table_args__ = (UniqueConstraint("key_id", "idem_key", name="uq_itsm_api_idem"),)


class ItsmAlertLink(Base):
    __tablename__ = "grc_itsm_alert_links"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    source = Column(String(60), nullable=False)
    fingerprint = Column(String(255), nullable=False)
    ticket_id = Column(Integer, nullable=False, index=True)
    occurrences = Column(Integer, nullable=False, default=1)
    last_status = Column(String(20), nullable=True)               # firing | resolved
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "source", "fingerprint", name="uq_itsm_alert_fp"),)


class ItsmDirectorySync(Base):
    """Help Desk directory sync settings (one row per tenant). The LDAP server, base DN,
    bind DN and filter come from Administration's LDAP connection; the bind password is
    typed per run or, for scheduled runs, saved encrypted (bind_secret_enc) and never returned."""
    __tablename__ = "grc_itsm_directory_sync"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, unique=True)
    agent_group_dn = Column(String(500), nullable=True)   # blank = contacts only, no agents
    allow_insecure = Column(Boolean, nullable=False, default=False)  # plain ldap:// without StartTLS
    last_run_at = Column(DateTime, nullable=True)
    last_result = Column(JSON, nullable=True)
    updated_by = Column(String(255), nullable=True)
    source = Column(String(10), nullable=True, default="ldap")          # mail-ldap: ldap | entra
    entra_connection_id = Column(Integer, nullable=True)                # mail-ldap: grc_integration_connections.id
    schedule = Column(String(10), nullable=True, default="off")         # mail-ldap: off | hourly | daily (entra only)
    last_status = Column(String(20), nullable=True)                     # mail-ldap: ok | blocked | failed
    last_error = Column(Text, nullable=True)                            # mail-ldap
    last_trigger = Column(String(20), nullable=True)                    # mail-ldap: manual | schedule
    bind_secret_enc = Column(Text, nullable=True)  # r5-directory: encrypted LDAP bind password (connector encryption); never returned


class ItsmDirectoryPerson(Base):
    """What the sync knows about each directory person: lets it deactivate only the agents
    it activated itself, and flag people who left the directory (never deleted)."""
    __tablename__ = "grc_itsm_directory_people"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    email = Column(String(255), nullable=False)
    dn = Column(String(500), nullable=True)
    contact_id = Column(Integer, nullable=True)
    agent_managed = Column(Boolean, nullable=False, default=False)   # this sync activated the agent row
    in_directory = Column(Boolean, nullable=False, default=True)
    last_seen = Column(DateTime, nullable=True)
    department = Column(String(255), nullable=True)      # mail-ldap
    manager_email = Column(String(255), nullable=True)   # mail-ldap

    __table_args__ = (UniqueConstraint("tenant_id", "email", name="uq_itsm_dir_person"),)


class ItsmWebhook(Base):
    __tablename__ = "grc_itsm_webhooks"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    kind = Column(String(20), nullable=False, default="generic")  # generic | teams
    url_enc = Column(Text, nullable=False)                        # encrypted: Teams URLs carry a secret
    secret_enc = Column(Text, nullable=True)                      # encrypted HMAC secret (generic)
    events = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    last_status = Column(String(40), nullable=True)
    last_error = Column(Text, nullable=True)
    last_sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String(255), nullable=True)
