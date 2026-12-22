# APIs from connectors: which CAIVA connectors can feed the API list

Question from the owner: "will API scanning get APIs automatically from connectors?" This page answers it for
every connector CAIVA has today (branch `feat/api-from-connectors-2026-12-21`, built on the API gateway
connectors branch).

CAIVA has two connector frameworks:

* the main framework (admin Connectors page, `backend/grc/modules/connectors`): 91 providers in 10 categories;
* the cloud framework (`/cloud-connectors`, `backend/grc/modules/integrations/cloud`): 12 providers, including
  the 4 API gateways. Plus 2 legacy scanner connections (Nessus, Nexpose).

Marks:

* **has data**: what the connector already reads names APIs. No new call.
* **one extra call**: one more read-only, documented call to the same vendor gives the API list.
* **n/a**: the vendor's API, as CAIVA uses it, has no API / endpoint data.
* **built** / **deferred**: whether this branch maps it.

## Summary

| Group | Connectors | has data | one extra call | n/a | built |
|---|---|---|---|---|---|
| API gateways (cloud) | 4 | 4 | 0 | 0 | 4 |
| Cloud security (cloud) | 8 | 5 | 2 | 1 | 1 (Security Hub) |
| Pen-test / DAST | 9 | 6 | 0 | 3 | 6 |
| CMDB | 9 | 9 (when the CMDB models APIs) | 0 | 0 | 9 |
| Identity | 9 | 0 | 6 | 3 | 3 (Auth0, Okta, Entra) |
| Directory | 10 | 0 | 0 | 10 | 0 |
| EASM sources | 9 | 7 | 0 | 2 | 0 (see note) |
| SIEM | 9 | 0 | 1 | 8 | 0 |
| EDR | 9 | 0 | 0 | 9 | 0 |
| Ticketing | 9 | 0 | 0 | 9 | 0 |
| Collaboration | 9 | 0 | 0 | 9 | 0 |
| Transcription | 9 | 0 | 0 | 9 | 0 |
| Legacy scanners | 2 | 0 | 0 | 2 | 0 |
| **Total** | **105** | **31** | **9** | **65** | **23** |

## Per connector

| Connector | Mark | What gives the APIs | Status |
|---|---|---|---|
| Kong Gateway / Konnect | has data | services + routes + plugins | built (gateway branch); switch + found_by + merge here |
| Azure API Management | has data | APIs + operations + policies | same |
| AWS API Gateway | has data | REST / HTTP APIs, stages, routes | same |
| Google Apigee | has data | proxies, deployments, env-group hosts | same |
| AWS Security Hub | has data | ASFF resources of type AwsApiGatewayRestApi / V2Api / Stage / V2Stage, AwsAppSyncGraphQlApi (V2 ApiEndpoint, execute-api / appsync host) | built |
| Prisma Cloud | has data | alert `resource.data` holds the raw cloud config of API gateway resources | deferred: field names per resource type not confirmed without a tenant; only resources that have an alert |
| Microsoft Defender for Cloud | has data | assessment resource ids (Microsoft.ApiManagement/service, Microsoft.Web/sites) | deferred: resource id only, no API list or URL; the Azure APIM connector reads every API |
| Google Cloud SCC | has data | finding resource names (apigateway / apigee / run / endpoints) | deferred: name only, no URL; Apigee connector reads every proxy |
| Oracle Cloud Guard | has data | problem resource type / id (API Gateway deployments) | deferred: no URL in a problem; only resources with a problem |
| Wiz | one extra call | Wiz inventory (cloudResources) lists API gateways | deferred: needs the read:resources scope and a second GraphQL query |
| AWS Inspector v2 | one extra call | Lambda function URLs (lambda:ListFunctionUrlConfigs) | deferred: needs a new IAM permission on the customer's role |
| Lacework FortiCNAPP | n/a | host CVEs only | — |
| Burp Suite Enterprise | has data | issue origin + path | built (API-looking URLs) |
| Acunetix | has data | vulnerability affects_url | built |
| Invicti Enterprise | has data | issue Url | built |
| Cobalt | has data | finding affected_targets + its Cobalt asset (asset_type "api") | built (an API-type asset is kept even when its URL does not look like one) |
| HackerOne | has data | report structured scope asset_identifier | built (API-looking URLs) |
| Bugcrowd | has data | submission bug_url | built (API-looking URLs) |
| Metasploit, Core Impact, Horizon3.ai NodeZero | n/a | host exploit sessions / weaknesses, no web URL in what CAIVA reads | — |
| ServiceNow CMDB, BMC Helix CMDB, Broadcom CMDB, Device42, Lansweeper, GLPI, Snipe-IT, Freshservice CMDB, iTop | has data (when the CMDB models APIs) | CIs whose class / type is an API, web service or HTTP(S) endpoint (e.g. ServiceNow `cmdb_ci_endpoint_http` set as the CI table); URL from the CI's url / endpoint / address fields, else its FQDN | built |
| Auth0 | one extra call | GET /api/v2/resource-servers (scope read:resource_servers); the Management API itself left out | built |
| Okta | one extra call | GET /api/v1/authorizationServers (audiences) | built |
| Microsoft Entra ID | one extra call | GET /applications, apps exposing scopes or identifier URIs (Application.Read.All or Directory.Read.All) | built |
| Ping Identity (PingOne) | one extra call | GET /environments/{id}/resources (custom resources = APIs) | deferred: same pattern as Auth0, not needed for the first cut |
| OneLogin | one extra call | GET /api/2/api_authorizations | deferred: same |
| Keycloak | one extra call | GET /admin/realms/{realm}/clients (bearer-only / resource-server clients) | deferred: needs the view-clients role; "bearer-only" is deprecated in new Keycloak so the rule is unclear |
| Google Workspace, Cisco Duo, JumpCloud | n/a | sign-in / audit events | — |
| Directory imports (10) | n/a | user lists | — |
| Shodan, Censys, Netlas, FOFA, FullHunt, urlscan.io, SecurityTrails | has data | internet hosts, HTTP banners, host names (api.* names) | deferred here: these feed asset discovery as web assets, and the API catalogue's "probe web assets" (spec at /openapi.json, /swagger.json, /graphql) is the right way to turn a web host into an API with operations; a name-only guess would add noise |
| VirusTotal, AlienVault OTX | n/a | reputation / threat intel | — |
| Datadog Cloud SIEM | one extra call | Datadog API Catalog / APM service definitions | deferred: separate product scopes (apm_service_catalog_read), not part of the SIEM read |
| Splunk, Wazuh, QRadar, Sentinel, Elastic, InsightIDR, Sumo Logic, Graylog | n/a | events / alerts (access logs could be mined, but that is log analytics, not an API list) | — |
| EDR (9), ticketing (9), collaboration (9), transcription (9) | n/a | endpoints, tickets, messages, transcripts | — |
| Nessus, Nexpose (legacy) | n/a | host vulnerabilities | — |

## Not in CAIVA today (would be new connectors)

Cloudflare (API Shield endpoint management), Akamai (API discovery), F5 BIG-IP (virtual servers + iRules), Imperva
API Security, AWS WAF / ALB / CloudFront / AppSync direct, Azure Front Door / Application Gateway / App Service /
Functions, GCP API Gateway / Cloud Endpoints / Cloud Run direct, Kubernetes (Ingress, Gateway API, Services),
service mesh (Istio, Linkerd), Salt / Noname / Traceable / 42Crunch, Qualys WAS, Rapid7 InsightAppSec, GitHub /
GitLab / Bitbucket / Azure DevOps (spec files in repos), Postman, SwaggerHub. Each would follow the same pattern:
a finder returning `GatewayApi` records, written by `upsert_found_apis` (WAF/CDN/cloud/K8s ones default ON).

## How it works

* **Switch.** Main framework: an "API discovery" toggle on the connector's setup form (field `api_discovery`,
  saved in provider_config), shown only on the 18 providers above that have a finder, off by default. Cloud
  framework: `"api_discovery": true` in the credentials JSON template of the 4 gateways and Security Hub, on by
  default; `false` turns it off. Cards show "Finds APIs"; each main-framework connection shows "APIs on / off".
* **Writer.** `integrations/cloud/api_gateway_base.py` (the gateway connectors' writer, extended, not copied):
  `upsert_found_apis()` for non-gateway finders, `upsert_apis()` for gateways. Both find the asset by this
  source's own id, else by normalised base URL (the same rule as the API catalogue), else create it.
* **Fields.** A gateway still owns gateway / routes / auth / traffic / gateway_raw. A finder only fills fields the
  asset lacks and keeps its whole vendor record (secret-looking values masked) under
  `platform_properties.sources.<provider>.raw`, with its own routes and details.
* **Found by.** `platform_properties.found_by` = sorted labels of every source (e.g. ["Burp Suite Enterprise",
  "Kong", "ServiceNow CMDB"]). The API catalogue list (API Security P1 branch) needs one more key in its row
  (`found_by`) and a column to show it; a spec upload / probe there sets `source` ("upload" / "probe"), which the
  column can show next to found_by.
* **No findings from finders.** Only gateways raise API findings (no-auth routes, error rates): a finder does
  not see auth or traffic.
