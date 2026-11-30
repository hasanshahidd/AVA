"""Avacom's provider registry, as the RCA asks it, over CAIVA's own records and connectors.

Avacom asks its installed providers for evidence, for an SSH machine to run a fix step on, for MSN to keep
the fix audit, and for a chat or ticketing channel to send an RCA to. CAIVA's evidence comes from its own
records (``compat.collector`` over ``rca.sources``), and it has no SSH or MSN provider: a fix step then has no
runner (a person runs it). The channels an RCA goes to are the tenant's connected CAIVA connectors
(Administration → Integrations): Microsoft Teams, Slack, Jira Service Management and ServiceNow. Each one is
offered as an installed provider of Avacom's type, and ``ConnectorChannel.notify`` takes what Avacom's
provider took (``rca.delivery.render``) and sends it through that connector's own client and credentials.
"""
from types import SimpleNamespace

from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session

# the CAIVA connector -> the Avacom provider type ``rca.delivery`` knows
CHANNELS = {"msteams": "teams", "slack": "slack", "jira_service_management": "jira", "servicenow": "servicenow"}
SERVICENOW_TABLE = "incident"


class ProviderException(Exception):
    pass


class ProviderMethod(SimpleNamespace):
    """A provider method's description (only shown on a provider's page in Avacom)."""


def environment_api_url(environment: str) -> str:
    raise ValueError("there is no Dynatrace provider in CAIVA")


def _connections(session, tenant_id, connection_id=None) -> list:
    """The tenant's active, connected Teams / Slack / Jira / ServiceNow connections."""
    from grc.models import IntegrationConnection as C

    query = session.query(C).filter(C.tenant_id == tenant_id, C.integration_type.in_(list(CHANNELS)),
                                    C.is_active.is_(True), C.status == "connected")
    if connection_id is not None:
        if not str(connection_id).isdigit():
            return []
        query = query.filter(C.id == int(connection_id))
    return query.order_by(C.connection_name).all()


def route_options(tenant_id, provider_id: str) -> dict:
    """The options of the route to a connection, from the connection's own settings."""
    with existed_or_new_session() as session:
        found = _connections(session, tenant_id, provider_id)
        if not found:
            return {}
        conn = found[0]
        config = conn.provider_config or {}
        kind = CHANNELS[conn.integration_type]
    if kind == "slack":
        return {"channel": str(config.get("default_channel") or "")}
    if kind == "jira":
        return {"project_key": str(config.get("project_key") or "").strip(),
                "issue_type": str(config.get("issue_type") or "").strip()}
    if kind == "servicenow":
        return {"table": SERVICENOW_TABLE}
    return {}


class ConnectorChannel:
    """One CAIVA connection, with the ``notify`` and ``dispose`` of an Avacom provider."""

    def __init__(self, conn):
        from grc.modules.connectors.registry import build_adapter
        from grc.services.connector_credentials import decrypt_credentials

        self.kind = CHANNELS[conn.integration_type]
        self.adapter = build_adapter(provider=conn.integration_type, console_url=conn.console_url,
                                     credentials=decrypt_credentials(conn.encrypted_credentials) or {},
                                     config=conn.provider_config or {},
                                     oauth_tokens=decrypt_credentials(conn.oauth_tokens) or {})

    def notify(self, **kwargs):
        try:
            return getattr(self, f"_{self.kind}")(**kwargs)
        except ProviderException:
            raise
        except Exception as exc:  # the connector's own error text; rca.delivery strips servers out of it
            raise ProviderException(str(exc)) from exc

    def dispose(self) -> None:
        pass

    def _teams(self, attachments, **_):
        from grc.modules.connectors.providers._saas_http import base_url, check, http

        webhook = self.adapter.credentials.get("webhook_url")
        if not webhook:  # Graph refuses app-only channel posts: the connector's channel webhook is the way
            raise ProviderException("the Teams connection has no channel webhook URL; add one to the connection")
        label = "Microsoft Teams webhook"
        check(http("POST", base_url(webhook, label), label=label, verify=self.adapter.verify_ssl,
                   json={"type": "message", "attachments": attachments}), label, "post")
        return {}

    def _slack(self, message, blocks, channel="", **_):
        channel = channel or self.adapter.config.get("default_channel")
        if not channel:
            raise ProviderException("the Slack connection has no default channel; set one on the connection")
        self.adapter._call("chat.postMessage", {"channel": channel, "text": message, "blocks": blocks})
        return {}

    def _jira(self, summary, description, issue_type, project_key, labels=(), **_):
        # Avacom writes Jira wiki markup, which the v2 API takes as it is
        fields = {"project": {"key": project_key}, "issuetype": {"name": issue_type}, "summary": summary,
                  "description": description, "labels": list(labels)}
        key = self.adapter._call("POST", "/rest/api/2/issue", "create_issue", json={"fields": fields}).json().get("key")
        if not key:
            raise ProviderException("Jira created no issue")
        return {"issue": {"key": key}, "ticket_url": f"{self.adapter.console_url}/browse/{key}"}

    def _servicenow(self, table_name, payload, **_):
        resp = self.adapter._request("POST", f"/api/now/table/{table_name}", json=payload)
        if resp.status_code not in (200, 201):
            raise ProviderException(f"creating the {table_name} record failed ({resp.status_code})")
        record = resp.json().get("result") or {}
        sys_id = record.get("sys_id")
        link = f"{self.adapter.console_url}/nav_to.do?uri={table_name}.do?sys_id={sys_id}" if sys_id else None
        return {"number": record.get("number"), "sys_id": sys_id, "link": link}


class ProvidersFactory:
    """CAIVA's installed providers: its connected Teams, Slack, Jira and ServiceNow connections."""

    @staticmethod
    def get_installed_providers(tenant_id, include_details: bool = False, **_) -> list:
        with existed_or_new_session() as session:
            return [SimpleNamespace(id=str(c.id), type=CHANNELS[c.integration_type],
                                    details={"name": c.connection_name})
                    for c in _connections(session, tenant_id)]

    @staticmethod
    def get_installed_provider(tenant_id, provider_id: str, provider_type: str):
        """The connection as a channel; None when it is gone, disconnected or of another type."""
        with existed_or_new_session() as session:
            found = _connections(session, tenant_id, provider_id)
            if not found or CHANNELS[found[0].integration_type] != provider_type:
                return None
            return ConnectorChannel(found[0])
