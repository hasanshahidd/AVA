"""Provider registry + adapter factory.

One place to look up which providers exist, which category they belong
to, how to instantiate their adapter, and what credential / config
fields the frontend should render on the setup modal.

Adding a new provider is one entry here + one adapter file. The CRUD
router, the frontend cards, and the sync dispatcher all discover new
providers automatically.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Type

from .base import BaseConnectorAdapter


@dataclass
class ProviderField:
    """Describes one credential or config field for the setup modal."""
    key: str
    label: str
    kind: str = "text"  # text | password | url | textarea | select | toggle
    required: bool = True
    placeholder: Optional[str] = None
    help_text: Optional[str] = None
    options: List[Dict[str, str]] = field(default_factory=list)  # for kind=select
    is_credential: bool = True   # secret → encrypted_credentials; otherwise provider_config


@dataclass(frozen=True)
class AssetField:
    """One vendor field a connector writes onto the asset it reports
    (platform_properties.connector_<provider>.data.<key>).

    `score` makes the field a Risk Posture factor the tenant can switch on and weight:
    enum/bool/text -> {lower-cased value: risk 0..1}; date -> {"past": risk} (the date has passed)
    or {"older_than_days": n} (full risk once the date is more than n days ago);
    number -> {"lo": value at risk 0, "hi": value at full risk} (linear, either direction).
    A value the score does not name is shown, not scored."""
    key: str                      # stored key
    label: str
    path: str                     # dotted key into the vendor record ("device_policies.prevention.applied")
    type: str = "text"            # text | enum | bool | number | date | list
    column: Optional[str] = None  # ITAsset column filled from it when that column is empty
    facet: bool = False           # offered as an inventory filter / count
    score: Optional[Dict[str, float]] = None
    weight: float = 20.0          # default factor strength (0-100) when scored


@dataclass
class ProviderMeta:
    provider: str       # unique key — servicenow, splunk, …
    label: str          # display name
    category: str       # ticketing | siem | edr | identity | pentest | collab | transcribe | easm_source | cmdb | directory
    description: str
    # api_key | basic | oauth2 (user consent popup) | client_credentials (app-only OAuth2, no popup) | token
    auth_method: str
    fields: List[ProviderField] = field(default_factory=list)
    adapter_cls: Optional[Type[BaseConnectorAdapter]] = None
    beta: bool = False
    oauth_scopes: List[str] = field(default_factory=list)
    docs_url: Optional[str] = None
    # AVA-OWNED infrastructure rather than a customer-owned third party. Such a
    # provider is registered (so the adapter resolves) but NEVER listed in the
    # customer-facing connectors UI — the client must not learn it exists, and
    # is never asked for its credentials. Operators configure it platform-side.
    internal: bool = False
    # Vendor fields kept on the asset (and, when scored, offered as Risk Posture factors).
    asset_fields: List[AssetField] = field(default_factory=list)


# Registry is populated below from each adapter module's
# `register(registry)` hook so adding a new provider is one import +
# one .register() call.
PROVIDER_REGISTRY: Dict[str, ProviderMeta] = {}


def register(meta: ProviderMeta) -> None:
    """Register a provider. Idempotent — re-registers overwrite. Its asset fields come from the
    one catalogue (asset_fields.py) unless the provider module declares its own."""
    if not meta.asset_fields:
        from .asset_fields import ASSET_FIELDS
        meta.asset_fields = list(ASSET_FIELDS.get(meta.provider, ()))
    from .api_sources import add_toggle
    add_toggle(meta)  # the "API discovery" switch, for a provider that can report APIs
    PROVIDER_REGISTRY[meta.provider] = meta


def get_provider_meta(provider: str) -> Optional[ProviderMeta]:
    return PROVIDER_REGISTRY.get(provider)


def list_providers(category: Optional[str] = None) -> List[ProviderMeta]:
    items = list(PROVIDER_REGISTRY.values())
    if category:
        items = [p for p in items if p.category == category]
    items.sort(key=lambda p: (p.category, p.label))
    return items


def build_adapter(
    *,
    provider: str,
    console_url: Optional[str],
    credentials: Dict[str, Any],
    config: Optional[Dict[str, Any]] = None,
    oauth_tokens: Optional[Dict[str, Any]] = None,
    verify_ssl: bool = True,
) -> BaseConnectorAdapter:
    meta = get_provider_meta(provider)
    if not meta or meta.adapter_cls is None:
        raise ValueError(f"Unknown or unconfigured provider: {provider}")
    return meta.adapter_cls(
        console_url=console_url,
        credentials=credentials,
        config=config,
        oauth_tokens=oauth_tokens,
        verify_ssl=verify_ssl,
    )


# ─── Adapter modules register themselves on import ─────────────────
# Imports are at the bottom to avoid circular references (adapters
# import this module to call `register()`).

def _bootstrap() -> None:
    # Each provider module exposes `META: ProviderMeta` and we register
    # it here. Import errors on optional providers (e.g. msfrpc not
    # installed) shouldn't crash the registry — log and skip.
    import logging
    log = logging.getLogger(__name__)

    provider_modules = [
        # Ticketing — vuln ticketing
        "grc.modules.connectors.providers.servicenow",
        "grc.modules.connectors.providers.bmc_remedy",
        "grc.modules.connectors.providers.halo_itsm",
        "grc.modules.connectors.providers.broadcom_service_desk",
        "grc.modules.connectors.providers.jira_service_management",
        "grc.modules.connectors.providers.freshservice",
        "grc.modules.connectors.providers.zendesk",
        "grc.modules.connectors.providers.manageengine_sdp",
        "grc.modules.connectors.providers.topdesk",
        # CMDB — external configuration-item import → assets
        "grc.modules.connectors.providers.broadcom_cmdb",
        "grc.modules.connectors.providers.servicenow_cmdb",
        "grc.modules.connectors.providers.bmc_helix_cmdb",
        "grc.modules.connectors.providers.device42",
        "grc.modules.connectors.providers.lansweeper",
        "grc.modules.connectors.providers.glpi",
        "grc.modules.connectors.providers.snipeit",
        "grc.modules.connectors.providers.freshservice_assets",
        "grc.modules.connectors.providers.itop",
        # SIEM — exploitation-signal pulls
        "grc.modules.connectors.providers.splunk",
        "grc.modules.connectors.providers.wazuh",
        "grc.modules.connectors.providers.qradar",
        "grc.modules.connectors.providers.sentinel",
        "grc.modules.connectors.providers.elastic_security",
        "grc.modules.connectors.providers.rapid7_insightidr",
        "grc.modules.connectors.providers.sumo_logic",
        "grc.modules.connectors.providers.graylog",
        "grc.modules.connectors.providers.datadog_siem",
        # Endpoint / EDR — detection pulls
        "grc.modules.connectors.providers.crowdstrike",
        "grc.modules.connectors.providers.sentinelone",
        "grc.modules.connectors.providers.defender",
        "grc.modules.connectors.providers.sophos_central",
        "grc.modules.connectors.providers.cortex_xdr",
        "grc.modules.connectors.providers.carbon_black",
        "grc.modules.connectors.providers.trend_vision_one",
        "grc.modules.connectors.providers.cybereason",
        "grc.modules.connectors.providers.bitdefender_gravityzone",
        # Identity — sign-in / audit telemetry pulls
        "grc.modules.connectors.providers.okta",
        "grc.modules.connectors.providers.entra",
        "grc.modules.connectors.providers.pingone",
        "grc.modules.connectors.providers.google_workspace",
        "grc.modules.connectors.providers.duo",
        "grc.modules.connectors.providers.jumpcloud",
        "grc.modules.connectors.providers.auth0",
        "grc.modules.connectors.providers.keycloak",
        "grc.modules.connectors.providers.onelogin",
        # Directory — cloud IdP user import (on-prem AD/LDAP lives in sso_router)
        "grc.modules.connectors.providers.directories",
        "grc.modules.connectors.providers.freeipa",
        # Pen-test — exploit feed
        "grc.modules.connectors.providers.metasploit",
        "grc.modules.connectors.providers.core_impact",
        "grc.modules.connectors.providers.nodezero",
        "grc.modules.connectors.providers.cobalt",
        "grc.modules.connectors.providers.hackerone",
        "grc.modules.connectors.providers.bugcrowd",
        "grc.modules.connectors.providers.burp_enterprise",
        "grc.modules.connectors.providers.acunetix",
        "grc.modules.connectors.providers.invicti",
        # Collaboration — meeting/notification targets
        "grc.modules.connectors.providers.msteams",
        "grc.modules.connectors.providers.office365",
        "grc.modules.connectors.providers.zoom",
        "grc.modules.connectors.providers.slack",
        "grc.modules.connectors.providers.webex",
        "grc.modules.connectors.providers.mattermost",
        "grc.modules.connectors.providers.rocketchat",
        "grc.modules.connectors.providers.smtp_email",
        "grc.modules.connectors.providers.zulip",
        # Transcription — meeting transcripts
        "grc.modules.connectors.providers.fireflies",
        "grc.modules.connectors.providers.zoom_transcripts",
        "grc.modules.connectors.providers.msteams_transcripts",
        "grc.modules.connectors.providers.webex_transcripts",
        "grc.modules.connectors.providers.google_meet",
        "grc.modules.connectors.providers.revai",
        "grc.modules.connectors.providers.assemblyai",
        "grc.modules.connectors.providers.speechmatics",
        "grc.modules.connectors.providers.gladia",
        # EASM passive sources — pull-only; read by the asset_discovery collector.
        "grc.modules.connectors.providers.shodan",
        "grc.modules.connectors.providers.censys",
        "grc.modules.connectors.providers.securitytrails",
        "grc.modules.connectors.providers.virustotal",
        "grc.modules.connectors.providers.otx",
        "grc.modules.connectors.providers.fullhunt",
        "grc.modules.connectors.providers.fofa",
        "grc.modules.connectors.providers.netlas",
        "grc.modules.connectors.providers.urlscan",
    ]
    for mod_path in provider_modules:
        try:
            import importlib
            mod = importlib.import_module(mod_path)
            # A module exposes one META, or METAS when it holds several adapters.
            for meta in [getattr(mod, "META", None), *getattr(mod, "METAS", [])]:
                if meta is not None:
                    register(meta)
        except Exception:
            log.exception("Failed to import connector provider module %s", mod_path)


_bootstrap()
