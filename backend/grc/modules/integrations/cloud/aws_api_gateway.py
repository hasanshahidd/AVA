"""AWS API Gateway connector: REST APIs (v1) and HTTP / WebSocket APIs (v2), read-only, via boto3.

Auth is the same as AWS Inspector: cross-account STS assume-role with an External ID, temporary
credentials only. Per region:
    apigateway    get_rest_apis, get_resources(embed=methods), get_stages, get_authorizers
    apigatewayv2  get_apis, get_routes, get_stages, get_authorizers
    cloudwatch    get_metric_data: Count / 4XXError / 5XXError (REST, by ApiName) and Count / 4xx / 5xx
                  (HTTP, by ApiId), summed over the last day
Role permissions: apigateway:GET, cloudwatch:GetMetricData, sts:GetCallerIdentity.
CloudWatch metrics carry no caller identity, so AWS gives no unknown-caller signal (access logs would).
OPTIONS methods are left out of the no-auth check: they are CORS preflights, unauthenticated by design.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Tuple

from .api_gateway_base import (TRAFFIC_WINDOW_HOURS, ApiGatewayConnector, GatewayApi, owner_from,
                               summarise_auth, version_from)
from .aws_inspector import AwsInspectorConnector, _try_import_boto3

_V1_AUTH = {"AWS_IAM": "iam", "CUSTOM": "lambda-authorizer", "COGNITO_USER_POOLS": "cognito"}
_V2_AUTH = {"AWS_IAM": "iam", "CUSTOM": "lambda-authorizer", "JWT": "jwt"}
_METRICS = {"REST": ("ApiName", ("Count", "4XXError", "5XXError")), "HTTP": ("ApiId", ("Count", "4xx", "5xx"))}
_QUERY_BATCH = 160  # APIs per get_metric_data call (3 queries each, AWS allows 500)


def _pages(client: Any, op: str, key: str, **kw: Any) -> Iterable[Dict[str, Any]]:
    for page in client.get_paginator(op).paginate(**kw):
        yield from page.get(key) or []


class AwsApiGatewayConnector(ApiGatewayConnector, AwsInspectorConnector):
    provider = "aws_api_gateway"
    display_label = "AWS API Gateway"
    gateway_label = "AWS API Gateway"
    finding_prefix = "AWSAPI-"
    credentials_schema = AwsInspectorConnector.credentials_schema
    credentials_template = {"role_arn": "arn:aws:iam::<your-aws-account>:role/CAIVA-ApiGateway-Reader",
                            "external_id": "", "regions": ["us-east-1"], "api_discovery": True}
    setup_summary = ("Same model as AWS Inspector: we never store an AWS key. Create a read-only IAM role trusted "
                     "by the platform account with the External ID below, allow apigateway:GET, "
                     "cloudwatch:GetMetricData and sts:GetCallerIdentity, and paste the role ARN and regions.")

    def check_credentials(self, payload: Dict[str, Any]) -> None:
        AwsInspectorConnector.validate_credentials(self, payload)

    def _session(self):
        boto3, _errs = _try_import_boto3()
        if boto3 is None:
            raise RuntimeError("boto3 is not installed on this backend")
        return boto3.Session(**self._assume_role(boto3))

    def probe(self) -> str:
        ident = self._session().client("sts").get_caller_identity()
        return f"Assumed {ident.get('Arn', '?')}"

    def fetch_apis(self) -> List[GatewayApi]:
        session = self._session()
        out: List[GatewayApi] = []
        for region in self.credentials.get("regions") or []:
            v1 = session.client("apigateway", region_name=region)
            v2 = session.client("apigatewayv2", region_name=region)
            found: List[Tuple[GatewayApi, str, str]] = []
            for api in _pages(v1, "get_rest_apis", "items"):
                found.append((self._rest(v1, api, region), "REST", api.get("name") or api["id"]))
            for api in _pages(v2, "get_apis", "Items"):
                found.append((self._http(v2, api, region), "HTTP", api["ApiId"]))
            try:
                self._traffic(session.client("cloudwatch", region_name=region), found)
            except Exception as exc:  # noqa: BLE001 — metrics are optional; the API list stands
                self.notes.append(f"{region} CloudWatch metrics: {str(exc)[:150]}")
            out.extend(a for a, _, _ in found)
        return out

    def _rest(self, v1: Any, api: Dict[str, Any], region: str) -> GatewayApi:
        rid = api["id"]
        resources = list(_pages(v1, "get_resources", "items", restApiId=rid, embed=["methods"]))
        stages = v1.get_stages(restApiId=rid).get("item") or []
        authorizers = v1.get_authorizers(restApiId=rid, limit=500).get("items") or []  # shortcut: first 500
        routes = []
        for res in resources:
            for method, spec in (res.get("resourceMethods") or {}).items():
                if method == "OPTIONS":
                    continue
                kind = _V1_AUTH.get(spec.get("authorizationType") or "NONE") or (
                    "api-key" if spec.get("apiKeyRequired") else "none")
                routes.append({"path": res.get("path") or "/", "methods": [method], "auth_type": kind})
        types = (api.get("endpointConfiguration") or {}).get("types") or []
        stage = stages[0]["stageName"] if stages else ""
        return GatewayApi(
            resource_id=f"arn:aws:apigateway:{region}::/restapis/{rid}", name=api.get("name") or rid,
            base_url=f"https://{rid}.execute-api.{region}.amazonaws.com/{stage}".rstrip("/"),
            version=api.get("version") or version_from(*(r["path"] for r in routes)),
            auth_type=summarise_auth(routes), internet_facing="PRIVATE" not in types,
            owner=owner_from(api.get("tags")), routes=routes,
            details={"region": region, "api_type": "REST", "endpoint_types": types,
                     "stages": [s.get("stageName") for s in stages],
                     "waf": any(s.get("webAclArn") for s in stages),
                     "access_logging": bool(stages) and all(s.get("accessLogSettings") for s in stages),
                     "resource_policy": bool(api.get("policy")),
                     "execute_api_endpoint_disabled": api.get("disableExecuteApiEndpoint")},
            raw={"api": api, "resources": resources, "stages": stages, "authorizers": authorizers})

    def _http(self, v2: Any, api: Dict[str, Any], region: str) -> GatewayApi:
        aid = api["ApiId"]
        routes_raw = list(_pages(v2, "get_routes", "Items", ApiId=aid))
        stages = list(_pages(v2, "get_stages", "Items", ApiId=aid))
        authorizers = list(_pages(v2, "get_authorizers", "Items", ApiId=aid))
        routes = []
        for r in routes_raw:
            key = r.get("RouteKey") or "$default"
            method, _, path = key.partition(" ") if " " in key else ("ANY", "", key)
            if method == "OPTIONS":
                continue
            kind = _V2_AUTH.get(r.get("AuthorizationType") or "NONE") or (
                "api-key" if r.get("ApiKeyRequired") else "none")
            routes.append({"path": path, "methods": [method], "auth_type": kind})
        stage = next((s["StageName"] for s in stages if s.get("StageName") != "$default"), "")
        endpoint = api.get("ApiEndpoint") or ""
        return GatewayApi(
            resource_id=f"arn:aws:apigateway:{region}::/apis/{aid}", name=api.get("Name") or aid,
            base_url=(f"{endpoint}/{stage}".rstrip("/") if endpoint else None),
            version=api.get("Version") or version_from(*(r["path"] for r in routes)),
            auth_type=summarise_auth(routes),
            # the default endpoint is public; with it switched off only a custom domain serves the API (unknown here)
            internet_facing=None if api.get("DisableExecuteApiEndpoint") else True,
            owner=owner_from(api.get("Tags")), routes=routes,
            details={"region": region, "api_type": api.get("ProtocolType") or "HTTP",
                     "stages": [s.get("StageName") for s in stages],
                     "access_logging": bool(stages) and all(s.get("AccessLogSettings") for s in stages)},
            raw={"api": api, "routes": routes_raw, "stages": stages, "authorizers": authorizers})

    def _traffic(self, cw: Any, found: List[Tuple[GatewayApi, str, str]]) -> None:
        end = datetime.utcnow()
        start = end - timedelta(hours=TRAFFIC_WINDOW_HOURS)
        for i in range(0, len(found), _QUERY_BATCH):
            batch = found[i:i + _QUERY_BATCH]
            queries = []
            for n, (_api, kind, dim_value) in enumerate(batch):
                dim, names = _METRICS.get(kind, _METRICS["HTTP"])
                for key, metric in zip(("calls", "c4", "c5"), names):
                    queries.append({"Id": f"a{n}_{key}", "ReturnData": True, "MetricStat": {
                        "Metric": {"Namespace": "AWS/ApiGateway", "MetricName": metric,
                                   "Dimensions": [{"Name": dim, "Value": dim_value}]},
                        "Period": TRAFFIC_WINDOW_HOURS * 3600, "Stat": "Sum"}})
            sums: Dict[str, float] = {}
            for page in cw.get_paginator("get_metric_data").paginate(
                    MetricDataQueries=queries, StartTime=start, EndTime=end):
                for r in page.get("MetricDataResults") or []:
                    sums[r["Id"]] = sums.get(r["Id"], 0.0) + sum(r.get("Values") or [])
            for n, (api, _kind, _dim) in enumerate(batch):
                api.traffic = {"calls": sums.get(f"a{n}_calls", 0.0), "4xx": sums.get(f"a{n}_c4", 0.0),
                               "5xx": sums.get(f"a{n}_c5", 0.0), "unknown_callers": None}
