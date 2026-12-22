"""Track A — Cloud connector framework.

The unified pattern any cloud (and later PSIRT) connector implements:

    class MyConnector(CloudConnectorBase):
        provider = "aws_inspector"
        def validate_credentials(self, credentials): ...
        def health_check(self): ...
        def sync(self, db): ...

The orchestrator (not in this PR — lands when the second connector
arrives) reads `provider` off each row and dispatches to the matching
class. For now we have one concrete shell (AWS Inspector) that
demonstrates the contract; Azure Defender + GCP SCC follow the same
template when their real credential testing is feasible.
"""
from __future__ import annotations

from .base import (
    CloudConnectorBase,
    ConnectorHealth,
    ConnectorSyncResult,
    PROVIDER_REGISTRY,
    get_connector_class,
    register_connector,
)
from .aws_inspector import AwsInspectorConnector
from .azure_defender import AzureDefenderConnector
from .gcp_scc import GcpSccConnector
from .aws_security_hub import AwsSecurityHubConnector
from .wiz import WizConnector
from .prisma_cloud import PrismaCloudConnector
from .lacework import LaceworkConnector
from .oci_cloud_guard import OciCloudGuardConnector
from .kong_gateway import KongGatewayConnector
from .azure_apim import AzureApimConnector
from .aws_api_gateway import AwsApiGatewayConnector
from .apigee import ApigeeConnector

# Self-register on import so the orchestrator can look up by provider
# string without each adapter needing manual wiring.
register_connector(AwsInspectorConnector)
register_connector(AzureDefenderConnector)
register_connector(GcpSccConnector)
for _cls in (AwsSecurityHubConnector, WizConnector, PrismaCloudConnector,
             LaceworkConnector, OciCloudGuardConnector,
             KongGatewayConnector, AzureApimConnector, AwsApiGatewayConnector, ApigeeConnector):  # API gateways
    register_connector(_cls)

__all__ = [
    "CloudConnectorBase",
    "ConnectorHealth",
    "ConnectorSyncResult",
    "PROVIDER_REGISTRY",
    "get_connector_class",
    "register_connector",
    "AwsInspectorConnector",
    "AzureDefenderConnector",
    "GcpSccConnector",
    "AwsSecurityHubConnector",
    "WizConnector",
    "PrismaCloudConnector",
    "LaceworkConnector",
    "OciCloudGuardConnector",
]
