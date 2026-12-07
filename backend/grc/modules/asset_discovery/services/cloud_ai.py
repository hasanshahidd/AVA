"""Cloud AI inventory (F14, plan §8.13): Azure OpenAI / Foundry, Amazon Bedrock + SageMaker, Vertex AI.

Runs as one extra status section ("ai_services") inside the AWS / Azure / GCP account collectors. READ-ONLY:
list / get / describe calls only. Each sub-section reports discovered | permission_denied | not_supported |
error honestly; one region / account that fails is recorded in the section, never fails the collect.

Section shape: {"status", "data": {"sections": {name: {status, count, note?, truncated?, failed?}},
"items": [item, ...]}}. An item is one cloud resource in the §8.1 collector shape (key = catalogue key) plus a
"cloud" dict with provider, region, resource_id, name, model, model_version, sku, capacity,
public_network_access, private_endpoint, guardrail_attached, key_auth_enabled, logging_enabled (None =
not measured), scope_id / scope_name (the account / region a setting belongs to), status, access.

After the collector's properties are merged onto the account asset, ingest_cloud_ai() pops the items, hands
them to ai_inventory (source "cloud") and keeps only the sub-section statuses on the asset.

The requirements.txt pins (azure-mgmt-cognitiveservices, google-cloud-aiplatform) are UNVERIFIED against
google-cloud-securitycenter and must be resolved in a throwaway venv at deploy.
"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .platform_collectors.status import DISCOVERED, NOT_SUPPORTED, ERROR, classify_error, section

logger = logging.getLogger(__name__)

MAX_ITEMS = 200                 # per sub-section
MAX_AVAILABILITY_CALLS = 400    # Bedrock get_foundation_model_availability calls per collect
MAX_LOCATIONS = 10              # Vertex locations swept
VERTEX_LOCATIONS = ("us-central1", "us-east1", "us-east4", "us-west1", "europe-west1", "europe-west2",
                    "europe-west4", "asia-northeast1", "asia-southeast1", "australia-southeast1")
HTTP_TIMEOUT = 15
_RETRY_STATUS = {429, 500, 502, 503, 504}
_OPENAI_KINDS = {"openai", "aiservices"}
_AZ_ASSISTANTS_API = "2024-05-01-preview"
_AZ_DIAG_API = "2021-05-01-preview"
_AZ_FILTER_ON = {"microsoft.default", "microsoft.defaultv2"}   # built-in content filters (blocking)
_AZ_FILTER_OFF = {"microsoft.nil"}                              # built-in "no content filter"

# sub-section -> catalogue keys it collects (a failed sub-section never counts its keys as missed)
SECTION_KEYS: Dict[str, Tuple[str, ...]] = {
    "azure_openai_deployments": ("azure_openai.deployment",),
    "azure_assistants": ("azure_openai.assistant",),
    "bedrock_models": ("aws.bedrock.model",),
    "bedrock_guardrails": (),
    "bedrock_agents": ("aws.bedrock.agent",),
    "sagemaker_endpoints": ("aws.sagemaker.endpoint",),
    "vertex_endpoints": ("gcp.vertex.endpoint",),
    "vertex_models": ("gcp.vertex.model",),
}
CLOUD_FIELDS = ("provider", "region", "resource_id", "name", "model", "model_version", "sku", "capacity",
                "public_network_access", "private_endpoint", "guardrail_attached", "key_auth_enabled",
                "logging_enabled", "scope_id", "scope_name", "status", "access")


class SdkMissing(Exception):
    """An optional SDK is not installed -> not_supported."""


def item(key: str, **cloud: Any) -> Dict[str, Any]:
    """One cloud resource as a collector item."""
    model = cloud.get("model")
    return {"key": key, "models": [{"name": str(model)}] if model else [],
            "cloud": {f: cloud.get(f) for f in CLOUD_FIELDS}}


def _ev(v: Any) -> str:
    """An SDK enum or string, lower-case ('' for None)."""
    return str(getattr(v, "value", v) or "").lower()


# ─── sub-section runner ──────────────────────────────────────────────────────

class _Run:
    """Collects sub-sections. Each body returns its items; `failed` entries record a region / account that
    could not be read while others could (the sub-section is then partial, still discovered)."""

    def __init__(self) -> None:
        self.sections: Dict[str, Dict[str, Any]] = {}
        self.items: List[Dict[str, Any]] = []

    def run(self, name: str, body: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]], note: str = "") -> None:
        failed: List[Dict[str, Any]] = []
        try:
            got = body(failed)
        except SdkMissing as e:
            self.sections[name] = {"status": NOT_SUPPORTED, "count": 0, "note": str(e)[:200]}
            return
        except Exception as e:  # noqa: BLE001 - one sub-section never fails the collect
            self.sections[name] = {"status": classify_error(e), "count": 0,
                                   "note": " ".join(x for x in (str(e)[:200], note) if x)[:400]}
            return
        sec: Dict[str, Any] = {"status": DISCOVERED, "count": len(got)}
        if len(got) >= MAX_ITEMS:
            sec["truncated"] = True
        if failed:
            sec["failed"] = failed[:50]
        if note:
            sec["note"] = note[:300]
        self.sections[name] = sec
        self.items.extend(got[:MAX_ITEMS])

    def result(self) -> Dict[str, Any]:
        ok = any(s["status"] == DISCOVERED for s in self.sections.values())
        status = DISCOVERED if ok or not self.sections else next(iter(self.sections.values()))["status"]
        return section(status, {"sections": self.sections, "items": self.items})


def _each(scopes: Iterable[Any], fn: Callable[[Any], List[Dict[str, Any]]], failed: List[Dict[str, Any]],
          label: str, ident: Callable[[Any], Any] = lambda sc: sc) -> List[Dict[str, Any]]:
    """fn(scope) for every region / account. A scope that fails is recorded; if EVERY scope fails the first
    error is raised so the whole sub-section is classified (permission_denied, ...)."""
    out: List[Dict[str, Any]] = []
    scopes = list(scopes)
    first: Optional[Exception] = None
    for sc in scopes:
        if len(out) >= MAX_ITEMS:
            break
        try:
            out += fn(sc)
        except SdkMissing:
            raise
        except Exception as e:  # noqa: BLE001
            first = first or e
            failed.append({label: ident(sc), "status": classify_error(e), "note": str(e)[:160]})
    if first is not None and len(failed) == len(scopes):
        raise first
    return out[:MAX_ITEMS]


def _guard(provider: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - AI discovery never fails the account collect
        logger.info("cloud_ai: %s AI collection failed", provider, exc_info=True)
        return section(ERROR, {"sections": {}, "items": []}, note=str(e)[:200])


# ─── HTTP (Azure data plane + ARM diagnostic settings), GET only ─────────────

def _http_get(url: str, token: str) -> Tuple[int, Any]:
    """GET with a bearer token; retries 429 / 5xx / connection errors twice. Returns (status, json-or-None)."""
    import requests
    last: Optional[Exception] = None
    for attempt in range(3):
        try:
            r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=HTTP_TIMEOUT)
        except requests.RequestException as e:
            last = e
        else:
            if r.status_code not in _RETRY_STATUS or attempt == 2:
                try:
                    return r.status_code, r.json()
                except ValueError:
                    return r.status_code, None
        time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"GET failed after retries: {last}")


def _get_json(url: str, token: str) -> Any:
    status, body = _http_get(url, token)
    if status in (401, 403):
        raise PermissionError(f"HTTP {status}: access denied ({url.split('?')[0]})")
    if status == 404:
        raise LookupError(f"HTTP 404: not supported ({url.split('?')[0]})")
    if status >= 400:
        raise RuntimeError(f"HTTP {status} from {url.split('?')[0]}")
    return body


# ─── Azure ───────────────────────────────────────────────────────────────────

def _rg(resource_id: str) -> Optional[str]:
    parts = (resource_id or "").split("/")
    for i, p in enumerate(parts):
        if p.lower() == "resourcegroups" and i + 1 < len(parts):
            return parts[i + 1]
    return None


def _az_account(a: Any, cred: Any) -> Dict[str, Any]:
    """Account-level settings every deployment of the account inherits."""
    p = getattr(a, "properties", None)
    acls = getattr(p, "network_acls", None)
    pna = _ev(getattr(p, "public_network_access", None)) or "enabled"          # Azure default: Enabled
    restricted = acls is not None and _ev(getattr(acls, "default_action", None)) == "deny"
    pecs = getattr(p, "private_endpoint_connections", None) or []
    private = any(_ev(getattr(getattr(getattr(c, "properties", None), "private_link_service_connection_state",
                                      None), "status", None)) == "approved" for c in pecs)
    return {"provider": "azure", "region": getattr(a, "location", None), "scope_id": a.id, "scope_name": a.name,
            "public_network_access": pna != "disabled" and not restricted, "private_endpoint": private,
            "key_auth_enabled": getattr(p, "disable_local_auth", None) is not True,   # default: keys on
            "logging_enabled": _az_diagnostics(cred, a.id)}


def _az_diagnostics(cred: Any, resource_id: str) -> Optional[bool]:
    """Diagnostic settings sending the account's logs anywhere (ARM GET). None = not readable."""
    try:
        token = cred.get_token("https://management.azure.com/.default").token
        body = _get_json(f"https://management.azure.com{resource_id}/providers/Microsoft.Insights/"
                         f"diagnosticSettings?api-version={_AZ_DIAG_API}", token)
    except Exception:  # noqa: BLE001
        return None
    for s in (body or {}).get("value") or []:
        if any(l.get("enabled") for l in (s.get("properties") or {}).get("logs") or []):
            return True
    return False


def _az_rai(client: Any, rg: str, account: str) -> Dict[str, Optional[bool]]:
    """Custom content-filter policy name -> does it block anything. Unreadable -> {} (unknown)."""
    out: Dict[str, Optional[bool]] = {}
    try:
        for pol in client.rai_policies.list(rg, account):
            filters = getattr(getattr(pol, "properties", None), "content_filters", None) or []
            out[(pol.name or "").lower()] = any(getattr(f, "enabled", False) and getattr(f, "blocking", False)
                                                for f in filters)
    except Exception:  # noqa: BLE001
        return {}
    return out


def _az_guardrail(name: Optional[str], rai: Dict[str, Optional[bool]]) -> Optional[bool]:
    n = (name or "").lower()
    if not n:
        return None
    if n in _AZ_FILTER_ON:
        return True
    if n in _AZ_FILTER_OFF:
        return False
    return rai.get(n)


def _az_deployments(client: Any, cred: Any, accounts: List[Any], failed: List[Dict[str, Any]]):
    def one(a: Any) -> List[Dict[str, Any]]:
        rg, acct = _rg(a.id), _az_account(a, cred)
        rai = _az_rai(client, rg, a.name)
        out = []
        for d in client.deployments.list(rg, a.name):
            dp, sku = getattr(d, "properties", None), getattr(d, "sku", None)
            m = getattr(dp, "model", None)
            out.append(item("azure_openai.deployment", **acct, resource_id=d.id, name=d.name,
                            model=getattr(m, "name", None), model_version=getattr(m, "version", None),
                            sku=getattr(sku, "name", None), capacity=getattr(sku, "capacity", None),
                            guardrail_attached=_az_guardrail(getattr(dp, "rai_policy_name", None), rai),
                            status=_ev(getattr(dp, "provisioning_state", None)) or None))
        return out
    return _each(accounts, one, failed, "account", lambda a: a.id)


def _az_endpoint(a: Any, label: str) -> Optional[str]:
    p = getattr(a, "properties", None)
    eps = getattr(p, "endpoints", None) or {}
    return (eps.get(label) if isinstance(eps, dict) else None) or getattr(p, "endpoint", None)


def _az_assistants(client: Any, cred: Any, accounts: List[Any], failed: List[Dict[str, Any]]):
    """Data plane: assistants on each account, plus Foundry project agents. Needs a data-plane role
    (Cognitive Services OpenAI User / Azure AI User); without it the account is permission_denied."""
    def listed(a: Any, url: str, token: str, project: Optional[str] = None) -> List[Dict[str, Any]]:
        body = _get_json(url, token) or {}
        return [item("azure_openai.assistant", provider="azure", region=getattr(a, "location", None),
                      resource_id=f"{a.id}/{'projects/' + project + '/' if project else ''}assistants/{x.get('id')}",
                      name=x.get("name") or x.get("id"), model=x.get("model"), scope_id=a.id, scope_name=a.name)
                for x in body.get("data") or [] if isinstance(x, dict) and x.get("id")]

    def one(a: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        ep = _az_endpoint(a, "OpenAI Language Model Instance API")
        if ep:
            tok = cred.get_token("https://cognitiveservices.azure.com/.default").token
            out += listed(a, f"{ep.rstrip('/')}/openai/assistants?api-version={_AZ_ASSISTANTS_API}&limit=100", tok)
        foundry = _az_endpoint(a, "AI Foundry API") if _ev(getattr(a, "kind", None)) == "aiservices" else None
        if foundry and hasattr(client, "projects"):
            tok = cred.get_token("https://ai.azure.com/.default").token
            for p in client.projects.list(_rg(a.id), a.name):
                proj = (p.name or "").split("/")[-1]
                out += listed(a, f"{foundry.rstrip('/')}/api/projects/{proj}/assistants?api-version=v1&limit=100",
                              tok, proj)
        return out
    return _each(accounts, one, failed, "account", lambda a: a.id)


def collect_azure_ai(cred: Any, subscription_id: str) -> Dict[str, Any]:
    """Azure OpenAI / AI Services (Foundry) accounts: deployments (management plane) and assistants /
    agents (data plane, own sub-section). Never raises."""
    def go() -> Dict[str, Any]:
        run = _Run()
        try:
            from azure.mgmt.cognitiveservices import CognitiveServicesManagementClient  # type: ignore
        except ImportError:
            def missing(_f):
                raise SdkMissing("azure-mgmt-cognitiveservices not installed")
            run.run("azure_openai_deployments", missing)
            run.run("azure_assistants", missing)
            return run.result()
        client = CognitiveServicesManagementClient(cred, subscription_id, retry_total=3,
                                                   connection_timeout=10, read_timeout=30)
        cache: Dict[str, List[Any]] = {}

        def accounts() -> List[Any]:
            if "a" not in cache:
                cache["a"] = [a for a in client.accounts.list() if _ev(getattr(a, "kind", None)) in _OPENAI_KINDS]
            return cache["a"]
        run.run("azure_openai_deployments", lambda f: _az_deployments(client, cred, accounts(), f))
        run.run("azure_assistants", lambda f: _az_assistants(client, cred, accounts(), f),
                note="Data plane: needs the Cognitive Services OpenAI User (or Azure AI User) role.")
        return run.result()
    return _guard("azure", go)


# ─── AWS ─────────────────────────────────────────────────────────────────────

def _boto_config() -> Any:
    try:
        from botocore.config import Config  # type: ignore
    except ImportError:
        return None
    return Config(connect_timeout=5, read_timeout=20, retries={"max_attempts": 3, "mode": "standard"})


def _aws_regions(session: Any, service: str, sweep: List[str]) -> List[str]:
    """The swept regions where the service exists (botocore's endpoint data, no API call)."""
    try:
        avail = set(session.get_available_regions(service))
    except Exception:  # noqa: BLE001
        return list(sweep)
    if not avail:
        raise SdkMissing(f"this boto3 does not know the {service} service (upgrade boto3)")
    return [r for r in sweep if r in avail]


def _bedrock_logging(b: Any) -> Optional[bool]:
    try:
        lc = b.get_model_invocation_logging_configuration().get("loggingConfig") or {}
    except Exception:  # noqa: BLE001 - not readable = not measured
        return None
    dest = lc.get("cloudWatchConfig") or lc.get("s3Config")
    return bool(dest) and any(v for k, v in lc.items() if k.endswith("DataDeliveryEnabled"))


def _entitled(a: Dict[str, Any]) -> bool:
    return (a.get("authorizationStatus") == "AUTHORIZED" and a.get("entitlementAvailability") == "AVAILABLE"
            and a.get("regionAvailability") == "AVAILABLE"
            and (a.get("agreementAvailability") or {}).get("status") == "AVAILABLE")


class _Budget:
    def __init__(self, n: int) -> None:
        self.left = n


def _bedrock_models(session, cfg, regions, account, budget: _Budget, notes: List[str], failed):
    def one(r: str) -> List[Dict[str, Any]]:
        b = session.client("bedrock", region_name=r, **cfg)
        models = b.list_foundation_models().get("modelSummaries") or []
        check = hasattr(b, "get_foundation_model_availability") and budget.left >= len(models)
        avail: Dict[str, Optional[Dict[str, Any]]] = {}
        if check:
            budget.left -= len(models)
            with ThreadPoolExecutor(max_workers=8) as pool:
                got = list(pool.map(lambda m: _availability(b, m["modelId"]), models))
            avail = {m["modelId"]: a for m, a in zip(models, got)}
            check = all(a is not None for a in got)   # denied for any model -> label instead of guessing
        if not check:
            notes.append(f"{r}: model access not checked; models are labelled 'available in region'")
        logging_on = _bedrock_logging(b) if check else None
        scope = f"bedrock-invocation-logging:{account}:{r}"
        return [item("aws.bedrock.model", provider="aws", region=r, resource_id=m.get("modelArn") or m["modelId"],
                     name=m.get("modelName") or m["modelId"], model=m["modelId"],
                     status=_ev((m.get("modelLifecycle") or {}).get("status")) or None,
                     access="entitled" if check else "available in region",
                     logging_enabled=logging_on, scope_id=scope, scope_name=f"Bedrock invocation logging ({r})")
                for m in models if not check or _entitled(avail.get(m["modelId"]) or {})]
    return _each(regions, one, failed, "region")


def _availability(b: Any, model_id: str) -> Optional[Dict[str, Any]]:
    try:
        return b.get_foundation_model_availability(modelId=model_id)
    except Exception:  # noqa: BLE001
        return None


def _pages(client: Any, op: str, key: str, **kw: Any) -> Iterable[Dict[str, Any]]:
    for page in client.get_paginator(op).paginate(**kw):
        yield from page.get(key) or []


def _bedrock_agents(session, cfg, regions, failed):
    def one(r: str) -> List[Dict[str, Any]]:
        c = session.client("bedrock-agent", region_name=r, **cfg)
        out = []
        for s in _pages(c, "list_agents", "agentSummaries"):
            if len(out) >= MAX_ITEMS:
                break
            a = c.get_agent(agentId=s["agentId"]).get("agent") or {}
            g = a.get("guardrailConfiguration") or s.get("guardrailConfiguration") or {}
            out.append(item("aws.bedrock.agent", provider="aws", region=r,
                            resource_id=a.get("agentArn") or s["agentId"], name=a.get("agentName") or s.get("agentName"),
                            model=a.get("foundationModel"), model_version=a.get("agentVersion"),
                            guardrail_attached=bool(g.get("guardrailIdentifier")),
                            status=_ev(a.get("agentStatus") or s.get("agentStatus")) or None))
        return out
    return _each(regions, one, failed, "region")


def _bedrock_guardrails(session, cfg, regions, failed):
    def one(r: str) -> List[Dict[str, Any]]:
        c = session.client("bedrock", region_name=r, **cfg)
        return [{"region": r} for _ in _pages(c, "list_guardrails", "guardrails")]
    return _each(regions, one, failed, "region")


def _sagemaker(session, cfg, regions, failed):
    def one(r: str) -> List[Dict[str, Any]]:
        c = session.client("sagemaker", region_name=r, **cfg)
        out = []
        for e in _pages(c, "list_endpoints", "Endpoints"):
            if len(out) >= MAX_ITEMS:
                break
            ep = c.describe_endpoint(EndpointName=e["EndpointName"])
            conf = c.describe_endpoint_config(EndpointConfigName=ep["EndpointConfigName"])
            v = (conf.get("ProductionVariants") or [{}])[0]
            serverless = v.get("ServerlessConfig") or {}
            capture = conf.get("DataCaptureConfig") or ep.get("DataCaptureConfig") or {}
            out.append(item("aws.sagemaker.endpoint", provider="aws", region=r,
                            resource_id=e.get("EndpointArn") or e["EndpointName"], name=e["EndpointName"],
                            model=v.get("ModelName"), sku=v.get("InstanceType") or ("serverless" if serverless else None),
                            capacity=v.get("InitialInstanceCount") or serverless.get("MaxConcurrency"),
                            logging_enabled=bool(capture.get("EnableCapture")),
                            status=_ev(e.get("EndpointStatus")) or None))
        return out
    return _each(regions, one, failed, "region")


def collect_aws_ai(session: Any, sweep: List[str], account_id: Optional[str]) -> Dict[str, Any]:
    """Bedrock foundation models (+ access, + region invocation logging), guardrails, agents, and SageMaker
    endpoints in the swept regions. Never raises."""
    def go() -> Dict[str, Any]:
        run, notes, budget = _Run(), [], _Budget(MAX_AVAILABILITY_CALLS)
        c = _boto_config()
        cfg = {"config": c} if c is not None else {}
        run.run("bedrock_models", lambda f: _bedrock_models(
            session, cfg, _aws_regions(session, "bedrock", sweep), account_id, budget, notes, f))
        if notes:
            run.sections["bedrock_models"]["note"] = "; ".join(notes)[:300]
        run.run("bedrock_guardrails", lambda f: _bedrock_guardrails(session, cfg, _aws_regions(session, "bedrock", sweep), f))
        guardrails = [i for i in run.items if "key" not in i]                 # counted, not inventoried
        run.items = [i for i in run.items if "key" in i]
        run.sections["bedrock_guardrails"]["by_region"] = _count_by(guardrails, "region")
        run.run("bedrock_agents", lambda f: _bedrock_agents(session, cfg, _aws_regions(session, "bedrock-agent", sweep), f))
        run.run("sagemaker_endpoints", lambda f: _sagemaker(session, cfg, _aws_regions(session, "sagemaker", sweep), f))
        return run.result()
    return _guard("aws", go)


def _count_by(rows: List[Dict[str, Any]], field: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for r in rows:
        out[r[field]] = out.get(r[field], 0) + 1
    return out


# ─── GCP (Vertex AI) ─────────────────────────────────────────────────────────

def vertex_locations(raw: Any) -> List[str]:
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",")]
    locs = [x for x in (raw or []) if isinstance(x, str) and x] or list(VERTEX_LOCATIONS)
    return locs[:MAX_LOCATIONS]


def _vertex_endpoint(e: Any, loc: str) -> List[Dict[str, Any]]:
    psc = bool(getattr(getattr(e, "private_service_connect_config", None), "enable_private_service_connect", False))
    private = bool(getattr(e, "network", "")) or psc
    logging_on = bool(getattr(getattr(e, "predict_request_response_logging_config", None), "enabled", False))
    deployed = list(getattr(e, "deployed_models", None) or []) or [None]
    out = []
    for dm in deployed:       # one resource per deployed model (an endpoint with none is still listed)
        res = getattr(dm, "dedicated_resources", None)
        out.append(item("gcp.vertex.endpoint", provider="gcp", region=loc,
                        resource_id=e.name + (f"/deployedModels/{dm.id}" if dm is not None else ""),
                        name=getattr(e, "display_name", None) or e.name.split("/")[-1],
                        model=(getattr(dm, "display_name", None) or getattr(dm, "model", None)) if dm else None,
                        model_version=getattr(dm, "model_version_id", None) if dm else None,
                        sku=getattr(getattr(res, "machine_spec", None), "machine_type", None) or None,
                        capacity=getattr(res, "min_replica_count", None) or None,
                        public_network_access=not private, private_endpoint=private, logging_enabled=logging_on,
                        scope_id=e.name, scope_name=getattr(e, "display_name", None) or e.name.split("/")[-1]))
    return out


def collect_gcp_ai(credentials: Any, project: str, locations: List[str]) -> Dict[str, Any]:
    """Vertex AI endpoints (with their deployed models) and the model registry per location. Never raises."""
    def go() -> Dict[str, Any]:
        run = _Run()
        try:
            from google.cloud import aiplatform_v1  # type: ignore
        except ImportError:
            def missing(_f):
                raise SdkMissing("google-cloud-aiplatform not installed")
            run.run("vertex_endpoints", missing)
            run.run("vertex_models", missing)
            return run.result()

        def opts(loc: str) -> Dict[str, Any]:
            return {"credentials": credentials, "client_options": {"api_endpoint": f"{loc}-aiplatform.googleapis.com"}}

        def endpoints(loc: str) -> List[Dict[str, Any]]:
            c = aiplatform_v1.EndpointServiceClient(**opts(loc))
            out: List[Dict[str, Any]] = []
            for e in c.list_endpoints(parent=f"projects/{project}/locations/{loc}", timeout=30):
                out += _vertex_endpoint(e, loc)
                if len(out) >= MAX_ITEMS:
                    break
            return out

        def models(loc: str) -> List[Dict[str, Any]]:
            c = aiplatform_v1.ModelServiceClient(**opts(loc))
            out = []
            for m in c.list_models(parent=f"projects/{project}/locations/{loc}", timeout=30):
                out.append(item("gcp.vertex.model", provider="gcp", region=loc, resource_id=m.name,
                                name=getattr(m, "display_name", None) or m.name.split("/")[-1],
                                model=getattr(m, "display_name", None), model_version=getattr(m, "version_id", None)))
                if len(out) >= MAX_ITEMS:
                    break
            return out
        swept = f"Locations swept: {', '.join(locations)}."
        run.run("vertex_endpoints", lambda f: _each(locations, endpoints, f, "region"), note=swept)
        run.run("vertex_models", lambda f: _each(locations, models, f, "region"), note=swept)
        return run.result()
    return _guard("gcp", go)


# ─── ingest (after the collector's properties are merged onto the account asset) ──

def _plan(data: Dict[str, Any], previous: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], set]:
    """(items to ingest, keys NOT collected this time). A sub-section that failed outright keeps its keys as
    they were (no miss counted). A partial one (some regions / accounts unreadable) carries the previous
    resources of the unreadable regions / accounts forward, so a transient denial never drops them."""
    sections = data.get("sections") or {}
    skip = {k for name, s in sections.items() if s.get("status") != DISCOVERED for k in SECTION_KEYS.get(name, ())}
    items = [i for i in data.get("items") or [] if isinstance(i, dict) and i.get("key")]
    prev = {i["key"]: i for i in previous if isinstance(i, dict) and i.get("key")}
    for name, s in sections.items():
        regions = {f.get("region") for f in s.get("failed") or []} - {None}
        accounts = {f.get("account") for f in s.get("failed") or []} - {None}
        if s.get("status") != DISCOVERED or not (regions or accounts):
            continue
        for key in SECTION_KEYS.get(name, ()):
            for r in (prev.get(key) or {}).get("resources") or []:
                if r.get("region") in regions or r.get("scope_id") in accounts:
                    items.append(item(key, **r))
    return items, skip


CLOUD_AI_TYPES = ("aws_readonly", "azure_readonly", "gcp_readonly")


def with_ai_switch(db: Any, tenant_id: Optional[int], integration_type: str, creds: Dict[str, Any]) -> Dict[str, Any]:
    """The collector credentials plus the tenant's ai_discovery_enabled, so a cloud collector makes no AI
    call when the tenant switched AI discovery off. Other integration types are returned unchanged."""
    if integration_type not in CLOUD_AI_TYPES:
        return creds
    try:
        from grc.modules.ai_inventory.service import ai_discovery_enabled
        on = ai_discovery_enabled(db, tenant_id)
    except ImportError:
        on = False
    return {**creds, "ai_discovery_enabled": on}


def ingest_cloud_ai(db: Any, asset: Any, previous: Optional[Dict[str, Any]] = None) -> bool:
    """Pop the collector's AI items off asset.platform_properties["ai_services"] (only the sub-section statuses
    stay), restore the AI items a wholesale property replace dropped (`previous` = the properties before the
    merge), then ingest them as source "cloud" in a SAVEPOINT. Never commits, never raises. Returns True when
    the caller must run the findings sync after its own commit."""
    pp = asset.platform_properties if isinstance(asset.platform_properties, dict) else {}
    block = pp.get("ai_services")
    data = block.get("data") if isinstance(block, dict) else None
    if not isinstance(data, dict) or "items" not in data:
        return False
    keep = {k: previous[k] for k in ("ai_items", "ai_rollup") if isinstance(previous, dict) and k in previous
            and k not in pp}
    asset.platform_properties = {**pp, **keep, "ai_services": {**block, "data": {"sections": data.get("sections") or {}}}}
    try:
        from grc.modules.ai_inventory.service import ai_discovery_enabled, ingest_ai_items
    except ImportError:
        return False
    try:
        if not ai_discovery_enabled(db, asset.tenant_id):
            return False
        items, skip = _plan(data, (asset.platform_properties or {}).get("ai_items") or [])
        with db.begin_nested():
            out = ingest_ai_items(db, asset, items, "cloud", not_collected=skip)
        return bool(out.get("findings_due"))
    except Exception:  # noqa: BLE001 - AI never fails the connect
        logger.warning("cloud_ai: ingest failed for asset %s", getattr(asset, "id", None), exc_info=True)
        return False


def parse_service_account(raw: Any) -> Dict[str, Any]:
    """The GCP service-account key (JSON text or dict). Raises ValueError when it is not one."""
    info = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(info, dict) or info.get("type") != "service_account" or not info.get("private_key"):
        raise ValueError("a GCP service-account JSON key is required")
    return info
