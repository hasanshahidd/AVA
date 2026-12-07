"""Cloud AI inventory (F14): Azure OpenAI / Foundry, Bedrock + SageMaker, Vertex. No network: boto3 sessions,
Azure clients, the Vertex GAPIC clients and the HTTP GET are fakes."""
import sys
import types
from types import SimpleNamespace as NS

import pytest

from grc.models import Vulnerability
from grc.modules.ai_inventory.service import sync_ai_findings
from grc.modules.asset_discovery.services import cloud_ai
from tests.ai_inventory_db import host, make_db, stub_pentest

DENIED = RuntimeError("An error occurred (AccessDeniedException) when calling the ListFoundationModels "
                      "operation: User is not authorized to perform: bedrock:ListFoundationModels")


# ─── fakes ───────────────────────────────────────────────────────────────────

class Pager:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kw):
        return iter(self.pages)


class Bedrock:
    """bedrock client WITHOUT get_foundation_model_availability (an older boto3)."""

    def __init__(self, models, logging=None, guardrails=(), raises=None):
        self.models, self.logging, self.guardrails, self.raises = models, logging, guardrails, raises

    def list_foundation_models(self):
        if self.raises:
            raise self.raises
        return {"modelSummaries": self.models}

    def get_model_invocation_logging_configuration(self):
        return {"loggingConfig": self.logging} if self.logging else {}

    def get_paginator(self, op):
        assert op == "list_guardrails"
        return Pager([{"guardrails": [{"id": g} for g in self.guardrails]}])


class BedrockAvail(Bedrock):
    def __init__(self, *a, avail=None, **kw):
        super().__init__(*a, **kw)
        self.avail = avail or {}

    def get_foundation_model_availability(self, modelId):
        return self.avail[modelId]


class Agents:
    def __init__(self, agents):
        self.agents = agents

    def get_paginator(self, op):
        assert op == "list_agents"
        return Pager([{"agentSummaries": [{"agentId": a["agentId"], "agentName": a["agentName"]} for a in self.agents]}])

    def get_agent(self, agentId):
        return {"agent": next(a for a in self.agents if a["agentId"] == agentId)}


class SageMaker:
    def __init__(self, n=1, capture=False):
        self.n, self.capture = n, capture

    def get_paginator(self, op):
        assert op == "list_endpoints"
        return Pager([{"Endpoints": [{"EndpointName": f"ep{i}", "EndpointArn": f"arn:aws:sagemaker:us-east-1:111:endpoint/ep{i}",
                                      "EndpointStatus": "InService"} for i in range(self.n)]}])

    def describe_endpoint(self, EndpointName):
        return {"EndpointConfigName": f"{EndpointName}-cfg"}

    def describe_endpoint_config(self, EndpointConfigName):
        return {"ProductionVariants": [{"ModelName": "llama-3-8b", "InstanceType": "ml.g5.2xlarge",
                                        "InitialInstanceCount": 2}],
                "DataCaptureConfig": {"EnableCapture": self.capture}}


class Session:
    def __init__(self, clients, regions=("us-east-1", "eu-west-1")):
        self.clients, self.regions = clients, list(regions)
        self.configs = []

    def get_available_regions(self, svc):
        return self.regions

    def client(self, svc, region_name=None, config=None):
        self.configs.append(config)
        c = self.clients.get((svc, region_name))
        if c is None:
            raise RuntimeError(f"no fake for {svc} {region_name}")
        return c


MODELS = [{"modelId": "anthropic.claude-3-5-sonnet-20240620-v1:0", "modelName": "Claude 3.5 Sonnet",
           "modelArn": "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-3-5-sonnet-20240620-v1:0",
           "modelLifecycle": {"status": "ACTIVE"}},
          {"modelId": "meta.llama3-70b-instruct-v1:0", "modelName": "Llama 3 70B",
           "modelArn": "arn:aws:bedrock:us-east-1::foundation-model/meta.llama3-70b-instruct-v1:0"}]
OK = {"authorizationStatus": "AUTHORIZED", "entitlementAvailability": "AVAILABLE", "regionAvailability": "AVAILABLE",
      "agreementAvailability": {"status": "AVAILABLE"}}
AGENTS = [{"agentId": "A1", "agentName": "helpdesk-bot", "agentArn": "arn:aws:bedrock:us-east-1:111:agent/A1",
           "foundationModel": "anthropic.claude-3-5-sonnet-20240620-v1:0", "agentStatus": "PREPARED",
           "guardrailConfiguration": {"guardrailIdentifier": "gr-1", "guardrailVersion": "1"}},
          {"agentId": "A2", "agentName": "raw-bot", "agentArn": "arn:aws:bedrock:us-east-1:111:agent/A2",
           "foundationModel": "meta.llama3-70b-instruct-v1:0", "agentStatus": "PREPARED"}]


def aws_session(bedrock=None, sagemaker=None, eu_bedrock=DENIED):
    b = bedrock or BedrockAvail(MODELS, guardrails=["gr-1"], avail={MODELS[0]["modelId"]: OK, MODELS[1]["modelId"]: {
        **OK, "authorizationStatus": "NOT_AUTHORIZED"}})
    return Session({("bedrock", "us-east-1"): b,
                    ("bedrock", "eu-west-1"): Bedrock([], raises=eu_bedrock) if eu_bedrock else Bedrock([]),
                    ("bedrock-agent", "us-east-1"): Agents(AGENTS), ("bedrock-agent", "eu-west-1"): Agents([]),
                    ("sagemaker", "us-east-1"): sagemaker or SageMaker(), ("sagemaker", "eu-west-1"): SageMaker(0)})


def _by(block, key):
    return [i["cloud"] for i in block["data"]["items"] if i["key"] == key]


# ─── AWS ─────────────────────────────────────────────────────────────────────

def test_aws_normalises_bedrock_agents_sagemaker_and_reports_a_denied_region():
    s = aws_session()
    block = cloud_ai.collect_aws_ai(s, ["us-east-1", "eu-west-1"], "111")
    secs = block["data"]["sections"]
    assert block["status"] == "discovered"
    assert secs["bedrock_models"]["status"] == "discovered"
    assert secs["bedrock_models"]["failed"] == [{"region": "eu-west-1", "status": "permission_denied",
                                                 "note": str(DENIED)[:160]}]
    (m,) = _by(block, "aws.bedrock.model")          # the NOT_AUTHORIZED model is not inventoried
    assert m["model"] == MODELS[0]["modelId"] and m["access"] == "entitled" and m["region"] == "us-east-1"
    assert m["logging_enabled"] is False and m["scope_id"] == "bedrock-invocation-logging:111:us-east-1"
    assert m["public_network_access"] is None and m["key_auth_enabled"] is None   # not measured, never guessed
    assert secs["bedrock_guardrails"]["by_region"] == {"us-east-1": 1}
    agents = {a["name"]: a for a in _by(block, "aws.bedrock.agent")}
    assert agents["helpdesk-bot"]["guardrail_attached"] is True and agents["raw-bot"]["guardrail_attached"] is False
    assert agents["raw-bot"]["model"] == "meta.llama3-70b-instruct-v1:0"
    (ep,) = _by(block, "aws.sagemaker.endpoint")
    assert (ep["sku"], ep["capacity"], ep["logging_enabled"], ep["model"]) == ("ml.g5.2xlarge", 2, False, "llama-3-8b")
    assert all(c is not None for c in s.configs)     # every client gets the timeout / retry config


def test_bedrock_without_the_availability_api_is_labelled_available_in_region_never_enabled():
    block = cloud_ai.collect_aws_ai(aws_session(bedrock=Bedrock(MODELS, logging={"s3Config": {"bucketName": "b"},
                                                                                 "textDataDeliveryEnabled": True})),
                                    ["us-east-1"], "111")
    models = _by(block, "aws.bedrock.model")
    assert len(models) == 2 and {m["access"] for m in models} == {"available in region"}
    assert {m["logging_enabled"] for m in models} == {None}      # no finding when use is unknown
    assert "available in region" in block["data"]["sections"]["bedrock_models"]["note"]


def test_a_section_denied_in_every_region_is_permission_denied_and_the_rest_still_collect():
    s = aws_session(bedrock=Bedrock([], raises=DENIED))
    block = cloud_ai.collect_aws_ai(s, ["us-east-1", "eu-west-1"], "111")
    secs = block["data"]["sections"]
    assert secs["bedrock_models"]["status"] == "permission_denied" and secs["bedrock_models"]["count"] == 0
    assert secs["sagemaker_endpoints"]["status"] == "discovered" and _by(block, "aws.sagemaker.endpoint")


def test_unknown_service_in_this_boto3_is_not_supported():
    s = aws_session()
    s.get_available_regions = lambda svc: [] if svc == "bedrock-agent" else ["us-east-1"]
    secs = cloud_ai.collect_aws_ai(s, ["us-east-1"], "111")["data"]["sections"]
    assert secs["bedrock_agents"]["status"] == "not_supported"


def test_each_section_is_capped_at_200():
    block = cloud_ai.collect_aws_ai(aws_session(sagemaker=SageMaker(250)), ["us-east-1"], "111")
    sec = block["data"]["sections"]["sagemaker_endpoints"]
    assert sec["count"] == 200 and sec["truncated"] is True and len(_by(block, "aws.sagemaker.endpoint")) == 200


# ─── Azure ───────────────────────────────────────────────────────────────────

ACCT = "/subscriptions/s1/resourceGroups/rg1/providers/Microsoft.CognitiveServices/accounts"


def _account(name, kind="OpenAI", pna="Enabled", local_auth_off=None, pec=False):
    pecs = [NS(properties=NS(private_link_service_connection_state=NS(status="Approved")))] if pec else []
    return NS(id=f"{ACCT}/{name}", name=name, kind=kind, location="eastus",
              properties=NS(public_network_access=pna, network_acls=None, private_endpoint_connections=pecs,
                            disable_local_auth=local_auth_off, endpoint=f"https://{name}.openai.azure.com/", endpoints={}))


def _dep(acct, name, rai, model="gpt-4o"):
    return NS(id=f"{acct.id}/deployments/{name}", name=name, sku=NS(name="GlobalStandard", capacity=50),
              properties=NS(model=NS(name=model, version="2024-08-06"), rai_policy_name=rai,
                            provisioning_state="Succeeded"))


def fake_azure(monkeypatch, accounts, deployments, http):
    class Client:
        def __init__(self, cred, sub, **kw):
            assert kw["retry_total"] == 3 and kw["read_timeout"] == 30
            self.accounts = NS(list=lambda: accounts)
            self.deployments = NS(list=lambda rg, name: deployments.get(name, []))
            self.rai_policies = NS(list=lambda rg, name: [NS(name="loose", properties=NS(
                content_filters=[NS(enabled=True, blocking=False)]))])
    mod = types.ModuleType("azure.mgmt.cognitiveservices")
    mod.CognitiveServicesManagementClient = Client
    monkeypatch.setitem(sys.modules, "azure.mgmt.cognitiveservices", mod)
    monkeypatch.setattr(cloud_ai, "_http_get", http)


CRED = NS(get_token=lambda scope: NS(token="t"))


def test_azure_normalises_deployments_and_reports_the_data_plane_role_missing(monkeypatch):
    a = _account("oai1")
    deps = {"oai1": [_dep(a, "chat", "Microsoft.DefaultV2"), _dep(a, "loose", "loose"), _dep(a, "nil", "Microsoft.Nil"),
                     _dep(a, "old", None)]}
    fake_azure(monkeypatch, [a, NS(id="x", name="speech", kind="SpeechServices")], deps,
               lambda url, tok: (200, {"value": []}) if "diagnosticSettings" in url else (403, {"error": "no role"}))
    block = cloud_ai.collect_azure_ai(CRED, "s1")
    d = {x["name"]: x for x in _by(block, "azure_openai.deployment")}
    assert set(d) == {"chat", "loose", "nil", "old"}                       # SpeechServices is not AI inventory
    assert (d["chat"]["guardrail_attached"], d["loose"]["guardrail_attached"], d["nil"]["guardrail_attached"],
            d["old"]["guardrail_attached"]) == (True, False, False, None)
    c = d["chat"]
    assert (c["model"], c["model_version"], c["sku"], c["capacity"]) == ("gpt-4o", "2024-08-06", "GlobalStandard", 50)
    assert (c["public_network_access"], c["private_endpoint"], c["key_auth_enabled"], c["logging_enabled"]) == \
        (True, False, True, False)
    assert c["scope_id"] == a.id and c["region"] == "eastus" and c["provider"] == "azure"
    sec = block["data"]["sections"]["azure_assistants"]
    assert sec["status"] == "permission_denied" and "Cognitive Services OpenAI User" in sec["note"]


def test_azure_assistants_listed_when_the_role_is_there_and_private_account_is_not_public(monkeypatch):
    a = _account("oai2", kind="AIServices", pna="Disabled", local_auth_off=True, pec=True)

    def http(url, tok):
        if "diagnosticSettings" in url:
            return 200, {"value": [{"properties": {"logs": [{"category": "Audit", "enabled": True}]}}]}
        return 200, {"data": [{"id": "asst_1", "name": "HR helper", "model": "gpt-4o-mini"}]}
    fake_azure(monkeypatch, [a], {"oai2": [_dep(a, "mini", "Microsoft.Default", "gpt-4o-mini")]}, http)
    block = cloud_ai.collect_azure_ai(CRED, "s1")
    (dep,) = _by(block, "azure_openai.deployment")
    assert (dep["public_network_access"], dep["private_endpoint"], dep["key_auth_enabled"], dep["logging_enabled"]) == \
        (False, True, False, True)
    (asst,) = _by(block, "azure_openai.assistant")
    assert asst["name"] == "HR helper" and asst["model"] == "gpt-4o-mini" and asst["resource_id"].endswith("assistants/asst_1")
    assert block["data"]["sections"]["azure_assistants"]["status"] == "discovered"


def test_azure_sdk_missing_is_not_supported(monkeypatch):
    monkeypatch.setitem(sys.modules, "azure.mgmt.cognitiveservices", None)
    secs = cloud_ai.collect_azure_ai(CRED, "s1")["data"]["sections"]
    assert secs["azure_openai_deployments"]["status"] == secs["azure_assistants"]["status"] == "not_supported"


# ─── GCP (Vertex) ────────────────────────────────────────────────────────────

def fake_vertex(monkeypatch, endpoints, models=(), denied=()):
    def loc_of(opts):
        return opts["api_endpoint"].split("-aiplatform")[0]

    class EndpointServiceClient:
        def __init__(self, credentials=None, client_options=None):
            self.loc = loc_of(client_options)

        def list_endpoints(self, parent, timeout=None):
            if self.loc in denied:
                raise RuntimeError("403 Permission 'aiplatform.endpoints.list' denied")
            return iter(endpoints.get(self.loc, []))      # a GAPIC pager is an iterable of messages

    class ModelServiceClient(EndpointServiceClient):
        def list_models(self, parent, timeout=None):
            return iter(m for m in models if self.loc == "us-central1")
    mod = types.ModuleType("google.cloud.aiplatform_v1")
    mod.EndpointServiceClient, mod.ModelServiceClient = EndpointServiceClient, ModelServiceClient
    monkeypatch.setitem(sys.modules, "google.cloud.aiplatform_v1", mod)


P = "projects/p1/locations/us-central1"


def _endpoint(i, *, psc=False, logging=False, deployed=True):
    dm = NS(id="d1", model=f"{P}/models/9", model_version_id="2", display_name="gemma-2b",
            dedicated_resources=NS(machine_spec=NS(machine_type="g2-standard-8"), min_replica_count=1))
    return NS(name=f"{P}/endpoints/{i}", display_name=f"ep-{i}", deployed_models=[dm] if deployed else [], network="",
              private_service_connect_config=NS(enable_private_service_connect=psc),
              predict_request_response_logging_config=NS(enabled=logging))


def test_vertex_normalises_endpoints_and_models_and_records_a_denied_location(monkeypatch):
    fake_vertex(monkeypatch, {"us-central1": [_endpoint(1), _endpoint(2, psc=True, logging=True, deployed=False)]},
                models=[NS(name=f"{P}/models/9", display_name="gemma-2b", version_id="2")], denied=("europe-west4",))
    block = cloud_ai.collect_gcp_ai(object(), "p1", ["us-central1", "europe-west4"])
    e = {x["name"]: x for x in _by(block, "gcp.vertex.endpoint")}
    assert (e["ep-1"]["public_network_access"], e["ep-1"]["logging_enabled"], e["ep-1"]["model"], e["ep-1"]["sku"]) == \
        (True, False, "gemma-2b", "g2-standard-8")
    assert e["ep-1"]["resource_id"] == f"{P}/endpoints/1/deployedModels/d1"
    assert (e["ep-2"]["public_network_access"], e["ep-2"]["private_endpoint"], e["ep-2"]["logging_enabled"]) == (False, True, True)
    secs = block["data"]["sections"]
    assert secs["vertex_endpoints"]["failed"][0]["region"] == "europe-west4"
    assert secs["vertex_endpoints"]["failed"][0]["status"] == "permission_denied"
    (m,) = _by(block, "gcp.vertex.model")
    assert m["model_version"] == "2" and m["region"] == "us-central1"


def test_vertex_sdk_missing_is_not_supported(monkeypatch):
    monkeypatch.setitem(sys.modules, "google.cloud.aiplatform_v1", None)
    secs = cloud_ai.collect_gcp_ai(object(), "p1", ["us-central1"])["data"]["sections"]
    assert secs["vertex_endpoints"]["status"] == secs["vertex_models"]["status"] == "not_supported"


def test_vertex_locations_are_bounded():
    assert cloud_ai.vertex_locations(None)[0] == "us-central1"
    assert cloud_ai.vertex_locations("a, b") == ["a", "b"]
    assert len(cloud_ai.vertex_locations([f"l{i}" for i in range(30)])) == cloud_ai.MAX_LOCATIONS


# ─── collectors: AI never fails the connect; switch respected ────────────────

def _fake_boto3(monkeypatch, session):
    mod = types.ModuleType("boto3")
    mod.session = NS(Session=lambda **kw: session)
    monkeypatch.setitem(sys.modules, "boto3", mod)


class _AwsBase(Session):
    """Enough of an account for collect_aws: identity works, every other call fails (sections error)."""

    def client(self, svc, region_name=None, config=None):
        if svc == "sts":
            return NS(get_caller_identity=lambda: {"Account": "111", "Arn": "arn:aws:iam::111:user/ro"})
        if (svc, region_name) in self.clients:
            return self.clients[(svc, region_name)]
        return NS()


def test_aws_collector_survives_an_ai_crash_and_skips_ai_when_switched_off(monkeypatch):
    from grc.modules.asset_discovery.services.platform_collectors import aws
    _fake_boto3(monkeypatch, _AwsBase({}))
    monkeypatch.setattr(cloud_ai._Run, "result", lambda self: (_ for _ in ()).throw(RuntimeError("ai boom")))
    props = aws.collect_aws({"aws_region": "us-east-1"})
    assert props["account_id"] == "111" and props["ai_services"]["status"] == "error"
    assert "ai boom" in props["ai_services"]["note"]
    assert "ai_services" not in aws.collect_aws({"aws_region": "us-east-1", "ai_discovery_enabled": False})


def test_gcp_collector_registered_as_cloud_and_needs_a_service_account():
    from grc.modules.asset_discovery.services import platform_collectors as pc
    assert pc.PLATFORM_KINDS["gcp_readonly"] == "cloud" and pc.has_collector("gcp_readonly")
    with pytest.raises(RuntimeError, match="service-account"):
        pc.collect_platform("gcp_readonly", {"gcp_service_account_json": '{"type": "user"}'})


# ─── ingest + findings ───────────────────────────────────────────────────────

@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def _account_asset(db):
    return host(db, name="aws-111", host_name="aws-111", ip_address=None, platform_kind="cloud")


def _ingest(db, a, block, previous=None):
    a.platform_properties = {**(a.platform_properties or {}), "provider": "AWS", "ai_services": block}
    due = cloud_ai.ingest_cloud_ai(db, a, previous)
    db.commit()
    if due:
        sync_ai_findings(db, a)
    return due


def _open(db):
    return {v.title: v for v in db.query(Vulnerability).filter(Vulnerability.status == "open").all()}


def test_ingest_stores_items_on_the_account_and_raises_cloud_findings_idempotently(db):
    a = _account_asset(db)
    block = cloud_ai.collect_aws_ai(aws_session(), ["us-east-1", "eu-west-1"], "111")
    assert _ingest(db, a, block)
    pp = a.platform_properties
    assert "items" not in pp["ai_services"]["data"] and pp["ai_services"]["data"]["sections"]["bedrock_models"]
    items = {i["key"]: i for i in pp["ai_items"]}
    assert set(items) == {"aws.bedrock.model", "aws.bedrock.agent", "aws.sagemaker.endpoint"}
    assert len(items["aws.bedrock.agent"]["resources"]) == 2 and items["aws.bedrock.agent"]["sources"].keys() == {"cloud"}
    assert items["aws.bedrock.agent"]["category"] == "cloud_ai_platform"
    found = _open(db)
    assert {t.split(":")[0]: v.severity for t, v in found.items()} == {
        "Cloud AI model without a content filter": "medium", "Cloud AI calls are not logged": "low"}
    nog = next(v for t, v in found.items() if t.startswith("Cloud AI model without"))
    assert "arn:aws:bedrock:us-east-1:111:agent/A2" in nog.evidence and nog.source == "cloud:ai"
    assert len([t for t in found if t.startswith("Cloud AI calls are not logged")]) == 2   # Bedrock region + SageMaker
    first_seen = items["aws.bedrock.agent"]["sources"]["cloud"]["first_seen"]
    n = db.query(Vulnerability).count()
    _ingest(db, a, cloud_ai.collect_aws_ai(aws_session(), ["us-east-1", "eu-west-1"], "111"))
    again = {i["key"]: i for i in a.platform_properties["ai_items"]}
    assert db.query(Vulnerability).count() == n and len(again["aws.bedrock.agent"]["resources"]) == 2
    assert again["aws.bedrock.agent"]["sources"]["cloud"]["first_seen"] == first_seen


def test_azure_findings_public_key_auth_and_factors_then_close_when_fixed(db, monkeypatch):
    a = _account_asset(db)
    acct = _account("oai1")
    fake_azure(monkeypatch, [acct], {"oai1": [_dep(acct, "chat", "Microsoft.DefaultV2"), _dep(acct, "nil", "Microsoft.Nil")]},
               lambda url, tok: (200, {"value": []}) if "diagnosticSettings" in url else (403, None))
    _ingest(db, a, cloud_ai.collect_azure_ai(CRED, "s1"))
    found = _open(db)
    sev = {t.split(":")[0]: v.severity for t, v in found.items()}
    assert sev == {"Cloud AI endpoint open to the internet": "high", "Cloud AI service accepts API keys": "medium",
                   "Cloud AI model without a content filter": "medium", "Cloud AI calls are not logged": "low"}
    pub = next(v for t, v in found.items() if t.startswith("Cloud AI endpoint open"))
    assert acct.id in pub.evidence and "chat" in pub.evidence and "nil" in pub.evidence   # one per account, not per deployment
    (it,) = [i for i in a.platform_properties["ai_items"] if i["key"] == "azure_openai.deployment"]
    assert it["exposed"] is True and it["factor_scores"] == {"exposure": 1.0, "secrets_exposure": 1.0}
    assert a.platform_properties["ai_rollup"]["factor_scores"]["exposure"] == 1.0
    # the account is locked down: public access off, keys off -> those two findings close
    fixed = _account("oai1", pna="Disabled", local_auth_off=True, pec=True)
    fake_azure(monkeypatch, [fixed], {"oai1": [_dep(fixed, "chat", "Microsoft.DefaultV2"), _dep(fixed, "nil", "Microsoft.Nil")]},
               lambda url, tok: (200, {"value": []}) if "diagnosticSettings" in url else (403, None))
    _ingest(db, a, cloud_ai.collect_azure_ai(CRED, "s1"))
    assert {t.split(":")[0] for t in _open(db)} == {"Cloud AI model without a content filter", "Cloud AI calls are not logged"}
    (it,) = [i for i in a.platform_properties["ai_items"] if i["key"] == "azure_openai.deployment"]
    assert it["exposed"] is False and it["factor_scores"] == {"exposure": 0.0, "secrets_exposure": 0.0}


def test_a_denied_section_keeps_its_items_and_a_denied_region_keeps_its_resources(db):
    a = _account_asset(db)
    s = aws_session(eu_bedrock=None)
    s.clients[("bedrock", "eu-west-1")] = BedrockAvail([{**MODELS[0], "modelArn": "arn:eu/claude"}], avail={MODELS[0]["modelId"]: OK})
    _ingest(db, a, cloud_ai.collect_aws_ai(s, ["us-east-1", "eu-west-1"], "111"))
    models = next(i for i in a.platform_properties["ai_items"] if i["key"] == "aws.bedrock.model")
    assert {r["region"] for r in models["resources"]} == {"us-east-1", "eu-west-1"}
    for _ in range(3):   # eu-west-1 denied three runs in a row: its model is carried, not dropped
        _ingest(db, a, cloud_ai.collect_aws_ai(aws_session(), ["us-east-1", "eu-west-1"], "111"))
    models = next(i for i in a.platform_properties["ai_items"] if i["key"] == "aws.bedrock.model")
    assert {r["region"] for r in models["resources"]} == {"us-east-1", "eu-west-1"} and models["status"] == "present"
    for _ in range(3):   # agents denied everywhere three runs in a row: the item stays present (no miss counted)
        s2 = aws_session()
        s2.clients[("bedrock-agent", "us-east-1")] = s2.clients[("bedrock-agent", "eu-west-1")] = NS(
            get_paginator=lambda op: (_ for _ in ()).throw(DENIED))
        _ingest(db, a, cloud_ai.collect_aws_ai(s2, ["us-east-1", "eu-west-1"], "111"))
    agents = next(i for i in a.platform_properties["ai_items"] if i["key"] == "aws.bedrock.agent")
    assert agents["status"] == "present" and agents["sources"]["cloud"]["last_missed_count"] == 0
    assert a.platform_properties["ai_services"]["data"]["sections"]["bedrock_agents"]["status"] == "permission_denied"


def test_items_lost_by_a_wholesale_property_replace_are_restored_before_ingest(db):
    a = _account_asset(db)
    _ingest(db, a, cloud_ai.collect_aws_ai(aws_session(), ["us-east-1"], "111"))
    before = dict(a.platform_properties)
    first = before["ai_items"][0]["sources"]["cloud"]["first_seen"]
    a.platform_properties = {"provider": "AWS"}          # what keep_tracking() returns for an untracked account
    _ingest(db, a, cloud_ai.collect_aws_ai(aws_session(), ["us-east-1"], "111"), previous=before)
    assert a.platform_properties["ai_items"][0]["sources"]["cloud"]["first_seen"] == first


def test_switch_off_strips_items_and_ingests_nothing(db, monkeypatch):
    from grc.modules.ai_inventory import service
    monkeypatch.setattr(service, "ai_discovery_enabled", lambda db, tid: False)
    a = _account_asset(db)
    assert not _ingest(db, a, cloud_ai.collect_aws_ai(aws_session(), ["us-east-1"], "111"))
    assert "ai_items" not in a.platform_properties and "items" not in a.platform_properties["ai_services"]["data"]


def test_ingest_failure_never_raises(db, monkeypatch):
    from grc.modules.ai_inventory import service
    monkeypatch.setattr(service, "ingest_ai_items", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    a = _account_asset(db)
    assert _ingest(db, a, cloud_ai.collect_aws_ai(aws_session(), ["us-east-1"], "111")) is False


def test_with_ai_switch_only_touches_cloud_types(db, monkeypatch):
    from grc.modules.ai_inventory import service
    monkeypatch.setattr(service, "ai_discovery_enabled", lambda db, tid: False)
    assert cloud_ai.with_ai_switch(db, 1, "aws_readonly", {"k": 1}) == {"k": 1, "ai_discovery_enabled": False}
    assert cloud_ai.with_ai_switch(db, 1, "postgres_sql", {"k": 1}) == {"k": 1}


def test_promote_observation_typed_ingests_cloud_ai_after_the_merge(db, monkeypatch):
    from grc.modules.asset_discovery.services import deep_collect as dc
    from grc.modules.asset_discovery.services import platform_collectors as pc
    a = _account_asset(db)
    a.platform_properties = {"discovery_note": "kept"}
    seen = {}
    monkeypatch.setattr(dc, "_resolve_or_create_asset", lambda db, obs: (a, False))
    monkeypatch.setattr(dc, "link_orphan_vulns_to_asset", lambda db, asset: None)

    def collect(itype, creds):
        seen["creds"] = creds
        return "cloud", {"provider": "AWS", "ai_services": cloud_ai.collect_aws_ai(aws_session(), ["us-east-1"], "111")}
    monkeypatch.setattr(pc, "collect_platform", collect)
    obs = NS(raw={}, resolution=None, resolved_asset_id=None, resolution_note=None)
    dc.promote_observation_typed(db, obs, "aws", "aws_readonly", {"aws_region": "us-east-1"})
    db.commit()
    dc._sync_ai_findings(db, a)
    assert seen["creds"]["ai_discovery_enabled"] is True
    assert a.platform_properties["discovery_note"] == "kept" and a.platform_properties["ai_items"]
    assert "items" not in a.platform_properties["ai_services"]["data"]
    assert db.query(Vulnerability).filter(Vulnerability.source == "cloud:ai").count() >= 1
