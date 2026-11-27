"""Avacom's provider registry, as the RCA asks it, over CAIVA's own evidence sources.

Avacom asks its installed providers for evidence, for an SSH machine to run a fix step on, for MSN to keep
the fix audit, and for a chat or ticketing channel to send an RCA to. CAIVA's evidence comes from its own
records (``compat.collector`` over ``rca.sources``), and it has no SSH, MSN or chat provider: a fix step then has no runner (a person runs it) and an RCA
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
    """No provider is installed in CAIVA: the evidence comes from ``compat.collector``."""

    @staticmethod
    def get_installed_providers(tenant_id, include_details: bool = False, **_) -> list:
        return []

    @staticmethod
    def get_installed_provider(tenant_id, provider_id: str, provider_type: str):
        raise LookupError("no such provider in CAIVA")
