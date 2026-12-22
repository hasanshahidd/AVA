"""Google Apigee (X / hybrid) connector: management API, read-only.

    GET https://apigee.googleapis.com/v1/organizations/{org}
        /apis?includeRevisions=true&includeMetaData=true   every API proxy
        /deployments                                        what runs where
        /envgroups (+ /attachments)                         public host names per environment (paged)
        /apis/{proxy}/revisions/{rev}                       base paths, policies, endpoints
        /apis/{proxy}/revisions/{rev}?format=bundle         the policy XML: which auth policies the proxy has
        /environments/{env}/stats/apiproxy                  calls, 4xx, 5xx and calls with no app, last day

Service account roles: Apigee Read-only Admin (roles/apigee.readOnlyAdmin) and Apigee Analytics Viewer.
Auth = the proxy carries a VerifyAPIKey / OAuthV2 / VerifyJWT / VerifyJWS / ValidateSAMLAssertion /
HMAC / VerifyIAM policy. shortcut: a policy present in the bundle is counted even if no flow attaches it;
reading the flow steps would tighten this. An unreadable bundle gives auth "unknown", never "none".
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .api_gateway_base import (MAX_PAGES, TIMEOUT, TRAFFIC_WINDOW_HOURS, ApiGatewayConnector, GatewayApi,
                               get_json, http, owner_from, version_from)
from .base import ConnectorCredentialsInvalid

BASE = "https://apigee.googleapis.com/v1/organizations"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"  # Apigee has no narrower scope; the IAM role keeps it read-only
AUTH_POLICIES = {"VerifyAPIKey": "api-key", "OAuthV2": "oauth2", "OAuthV1": "oauth1", "VerifyJWT": "jwt",
                 "VerifyJWS": "jwt", "ValidateSAMLAssertion": "saml", "HMAC": "hmac", "VerifyIAM": "iam"}
_ORG = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_STATS = {"calls": None, "5xx": "(response_status_code ge 500)",
          "4xx": "(response_status_code ge 400 and response_status_code lt 500)",
          "unknown_callers": "(developer_app eq '(not set)')"}


def policy_types_from_bundle(data: bytes) -> List[str]:
    """Root element of every apiproxy/policies/*.xml in a proxy bundle (the policy type)."""
    types = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            if re.search(r"(^|/)policies/[^/]+\.xml$", name):
                m = re.search(rb"<\s*([A-Za-z][\w-]*)", re.sub(rb"<\?.*?\?>|<!--.*?-->", b"", z.read(name), flags=re.S))
                if m:
                    types.append(m.group(1).decode())
    return types


class ApigeeConnector(ApiGatewayConnector):
    provider = "apigee"
    display_label = "Google Apigee"
    gateway_label = "Apigee"
    finding_prefix = "APIGEE-"
    required_fields = ("service_account_json", "organization")
    credentials_schema = {
        "type": "object",
        "required": ["service_account_json", "organization"],
        "properties": {"service_account_json": {"type": "string"}, "organization": {"type": "string"},
                       "internet_facing": {"type": "boolean"}},
    }
    credentials_template = {"service_account_json": "<paste the whole service-account JSON key here>",
                            "organization": "<apigee-org>", "internet_facing": True, "api_discovery": True}
    setup_summary = ("Create a service account with the Apigee Read-only Admin and Apigee Analytics Viewer roles, "
                     "create a JSON key and paste it with the Apigee organization name. internet_facing says whether "
                     "the environment-group host names are reachable from the internet. Encrypted at rest.")

    def check_credentials(self, payload: Dict[str, Any]) -> None:
        if not _ORG.match(str(payload.get("organization") or "").strip()):
            raise ConnectorCredentialsInvalid("organization must be the Apigee organization name.")
        try:
            info = self._key(payload)
        except ValueError as exc:
            raise ConnectorCredentialsInvalid("service_account_json must be the service-account JSON key.") from exc
        if info.get("type") != "service_account" or not info.get("private_key") or not info.get("client_email"):
            raise ConnectorCredentialsInvalid("service_account_json must be a service-account JSON key.")

    @staticmethod
    def _key(payload: Dict[str, Any]) -> Dict[str, Any]:
        sa = payload.get("service_account_json")
        return sa if isinstance(sa, dict) else json.loads(str(sa))

    def _token(self) -> str:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(self._key(self.credentials), scopes=[SCOPE])
        creds.refresh(Request())
        return creds.token

    def _org(self) -> str:
        return f"{BASE}/{self.credentials['organization'].strip()}"

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        return get_json(f"{self._org()}{path}", headers=self._auth, params=params) or {}

    def probe(self) -> str:
        self._auth = {"Authorization": f"Bearer {self._token()}"}
        org = self._get("")
        return f"Apigee organization {org.get('name') or self.credentials['organization']} is readable."

    def _paged(self, path: str, key: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        params: Dict[str, Any] = {"pageSize": 1000}
        for _ in range(MAX_PAGES):
            page = self._get(path, params)
            out.extend(page.get(key) or [])
            if not page.get("nextPageToken"):
                break
            params = {"pageSize": 1000, "pageToken": page["nextPageToken"]}
        return out

    def _optional(self, what: str, fn, default):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — optional reads never fail the sync
            self.notes.append(f"{what}: {str(exc)[:150]}")
            return default

    def _bundle_policy_types(self, proxy: str, rev: str) -> List[str]:
        resp = http.get(f"{self._org()}/apis/{quote(proxy)}/revisions/{rev}", headers=self._auth,
                        params={"format": "bundle"}, timeout=TIMEOUT)
        if resp.status_code != 200:
            raise RuntimeError(f"bundle of {proxy} r{rev} returned HTTP {resp.status_code}")
        return policy_types_from_bundle(resp.content)

    def fetch_apis(self) -> List[GatewayApi]:
        self._auth = {"Authorization": f"Bearer {self._token()}"}
        proxies = self._get("/apis", {"includeRevisions": "true", "includeMetaData": "true"}).get("proxies") or []
        deployments = self._get("/deployments").get("deployments") or []
        groups = self._optional("environment groups", lambda: self._paged("/envgroups", "environmentGroups"), [])
        hosts: Dict[str, List[str]] = {}
        for g in groups:
            for a in self._optional(f"envgroup {g.get('name')} attachments", lambda g=g: self._paged(
                    f"/envgroups/{g.get('name')}/attachments", "environmentGroupAttachments"), []):
                hosts.setdefault(a.get("environment"), []).extend(g.get("hostnames") or [])
        traffic = self._traffic(sorted({d.get("environment") for d in deployments if d.get("environment")}))
        facing = self.credentials.get("internet_facing")
        return [self._proxy(p, [d for d in deployments if d.get("apiProxy") == p.get("name")], groups, hosts,
                            traffic, facing if isinstance(facing, bool) else None) for p in proxies]

    def _proxy(self, p, deps, groups, hosts, traffic, facing) -> GatewayApi:
        name = p.get("name") or ""
        dep = deps[0] if deps else {}
        rev, env = str(dep.get("revision") or ""), dep.get("environment")
        revision, types, auth = {}, [], "unknown"
        if rev:
            revision = self._optional(f"{name} r{rev}", lambda: self._get(f"/apis/{quote(name)}/revisions/{rev}"), {})
            read = self._optional(f"{name} r{rev} bundle", lambda: self._bundle_policy_types(name, rev), None)
            if read is not None:
                types = read
                auth = "+".join(sorted({AUTH_POLICIES[t] for t in types if t in AUTH_POLICIES})) or "none"
        paths = revision.get("basepaths") or ([dep["basePath"]] if dep.get("basePath") else [])
        routes = [{"path": bp, "methods": ["ANY"], "auth_type": auth} for bp in paths] if rev else []
        host = (hosts.get(env) or [None])[0]
        labels = p.get("labels") or {}
        t = traffic.get(name) if traffic is not None else None
        return GatewayApi(
            resource_id=f"{self.credentials['organization'].strip()}/apis/{name}", name=name,
            base_url=f"https://{host}{paths[0] if paths else ''}" if host else None,
            version=version_from(*paths), auth_type=auth if rev else "unknown",
            internet_facing=facing if deps else False,  # an undeployed proxy answers no one
            owner=owner_from(labels), routes=routes,
            traffic=(t or {"calls": 0, "4xx": 0, "5xx": 0, "unknown_callers": 0}) if traffic is not None and deps else None,
            details={"deployed_revision": rev or None, "environments": sorted({d.get("environment") for d in deps}),
                     "latest_revision": (p.get("revision") or [None])[-1], "proxy_type": p.get("apiProxyType"),
                     "policy_types": types, "hosts": sorted({h for d in deps for h in hosts.get(d.get("environment"), [])})},
            raw={"proxy": p, "deployments": deps, "revision": revision,
                 "environment_groups": [g for g in groups if any(h in (g.get("hostnames") or []) for h in hosts.get(env, []))]})

    def _traffic(self, envs: List[str]) -> Optional[Dict[str, Dict[str, float]]]:
        if not envs:
            return {}
        end = datetime.utcnow()
        span = f"{(end - timedelta(hours=TRAFFIC_WINDOW_HOURS)).strftime('%m/%d/%Y %H:%M')}~{end.strftime('%m/%d/%Y %H:%M')}"
        out: Dict[str, Dict[str, float]] = {}
        try:
            for env in envs:
                for key, flt in _STATS.items():
                    params = {"select": "sum(message_count)", "timeRange": span, **({"filter": flt} if flt else {})}
                    body = self._get(f"/environments/{quote(env)}/stats/apiproxy", params)
                    for e in body.get("environments") or []:
                        for d in e.get("dimensions") or []:
                            row = out.setdefault(d.get("name"), {"calls": 0.0, "4xx": 0.0, "5xx": 0.0, "unknown_callers": 0.0})
                            row[key] += sum(_num(v) for m in d.get("metrics") or [] for v in m.get("values") or [])
        except Exception as exc:  # noqa: BLE001 — analytics are optional; the proxy list stands
            self.notes.append(f"analytics: {str(exc)[:150]}")
            return None
        return out


def _num(v: Any) -> float:
    try:
        return float(v.get("value") if isinstance(v, dict) else v)
    except (TypeError, ValueError):
        return 0.0
