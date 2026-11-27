"""Avacom's provider registry, as the RCA asks it, over CAIVA's own evidence sources.

Avacom asks every installed provider (MSN, Elastic, Splunk, Prometheus, an SSH machine, Teams...).
In CAIVA the evidence providers are the Help Desk's own records (``grc.modules.helpdesk_native.rca.sources``):
tickets and their work notes, changes, the CMDB asset change journal and the SIEM/EDR connector syncs.
There is no SSH, MSN or chat provider: a fix step then has no runner (a person runs it) and an RCA
delivery has no route.
"""
from types import SimpleNamespace


class ProviderException(Exception):
    pass


class ProviderMethod(SimpleNamespace):
    """A provider method's description (only shown on a provider's page in Avacom)."""


def environment_api_url(environment: str) -> str:
    raise ValueError("there is no Dynatrace provider in CAIVA")


class ProvidersFactory:
    @staticmethod
    def _sources() -> dict:
        from grc.modules.helpdesk_native.rca import sources
        return sources.SOURCES

    @staticmethod
    def get_installed_providers(tenant_id, include_details: bool = False) -> list:
        return [SimpleNamespace(id=kind, type=kind, details={"name": cls.LABEL})
                for kind, cls in ProvidersFactory._sources().items()]

    @staticmethod
    def get_provider_class(provider_type: str):
        return ProvidersFactory._sources()[provider_type]

    @staticmethod
    def get_installed_provider(tenant_id, provider_id: str, provider_type: str):
        return ProvidersFactory._sources()[provider_type](tenant_id, provider_id)
