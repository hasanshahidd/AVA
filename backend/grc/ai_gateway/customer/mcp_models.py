"""MCP gateway tables (registered by one star-import in grc/models/__init__.py; create_all builds them).

grc_ai_gateway_mcp_servers  remote MCP servers (Streamable HTTP) an administrator registered. The upstream auth
                            header's value is stored encrypted, bound to the server's address (as provider keys are).
grc_ai_gateway_mcp_grants   which gateway key may use which server, and which of its tools (an allow-list: a tool
                            the server adds later stays off until ticked). No row = the key may not use the server.
grc_ai_gateway_mcp_calls    one row per tools/call (allowed, refused, blocked or failed): key, calling PC, tool,
                            timing, guardrail hits, and the arguments and result masked (secrets always, personal
                            data per the gateway's capture setting).
"""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint

from grc.models._00_base import Base

__all__ = ["AiGatewayMcpServer", "AiGatewayMcpGrant", "AiGatewayMcpCall"]


class AiGatewayMcpServer(Base):
    __tablename__ = "grc_ai_gateway_mcp_servers"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(64), nullable=False)                 # the address apps use: /ai-gateway/mcp/<name>
    url = Column(String(500), nullable=False)                 # the server's Streamable HTTP endpoint
    description = Column(String(300), nullable=True)
    auth_header = Column(String(64), nullable=True)           # e.g. Authorization, X-API-Key
    auth_enc = Column(Text, nullable=True)                    # grc.crypto: {"value", "header", "url"}
    auth_hint = Column(String(8), nullable=True)              # last four characters
    allow_private_network = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=True)
    tools = Column(JSON, nullable=True)                       # last tools/list seen: [{name, description}]
    tools_at = Column(DateTime, nullable=True)
    tools_error = Column(String(300), nullable=True)          # why the last refresh failed
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_gateway_mcp_server_name"),)

    def seal(self, header: str | None, value: str | None) -> None:
        """Store the upstream auth header's value encrypted, bound to this row's address (None: no auth)."""
        from grc.crypto import encrypt_secret
        if not header or not value:
            self.auth_header = self.auth_enc = self.auth_hint = None
            return
        self.auth_header = header
        self.auth_enc = encrypt_secret(json.dumps({"value": value, "header": header, "url": self.url}))
        self.auth_hint = value[-4:] if len(value) >= 8 else None

    def auth(self) -> dict:
        """{header: value} for the upstream call, only for the address and header it was entered for. Raises
        ValueError (safe text) when it cannot be read."""
        if not self.auth_enc:
            return {}
        from grc.crypto import decrypt_secret
        try:
            stored = json.loads(decrypt_secret(self.auth_enc))
        except Exception as exc:  # noqa: BLE001 - rotated SESSION_SECRET, tampered row: never the details
            raise ValueError("The saved MCP server credential cannot be read: enter it again.") from exc
        if stored.get("url") != self.url or stored.get("header") != self.auth_header or not stored.get("value"):
            raise ValueError("The saved MCP server credential was entered for another address: enter it again.")
        return {self.auth_header: stored["value"]}


class AiGatewayMcpGrant(Base):
    __tablename__ = "grc_ai_gateway_mcp_grants"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    key_id = Column(Integer, nullable=False, index=True)
    server_id = Column(Integer, nullable=False, index=True)
    allowed_tools = Column(JSON, nullable=False, default=list)   # tool names; empty = none (the server only)
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("key_id", "server_id", name="uq_ai_gateway_mcp_grant"),)


class AiGatewayMcpCall(Base):
    __tablename__ = "grc_ai_gateway_mcp_calls"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    request_id = Column(String(40), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    key_id = Column(Integer, nullable=True)
    key_name = Column(String(120), nullable=True)             # at the time of the call
    server_id = Column(Integer, nullable=True)
    server_name = Column(String(64), nullable=True)
    tool = Column(String(200), nullable=True)
    client_ip = Column(String(45), nullable=True)
    host_asset_id = Column(Integer, nullable=True)
    outcome = Column(String(8), nullable=False)               # allowed | refused | blocked | error
    reason = Column(String(300), nullable=True)               # why refused, blocked or failed (safe text)
    latency_ms = Column(Integer, nullable=True)
    guardrail_hits = Column(JSON, nullable=True)              # [{stage: arguments|result, guardrail, action, ...}]
    arguments_json = Column(Text, nullable=True)              # masked, at most content.PAYLOAD_CAP
    result_json = Column(Text, nullable=True)

    __table_args__ = (Index("ix_ai_gw_mcp_call_tenant_time", "tenant_id", "created_at"),)
