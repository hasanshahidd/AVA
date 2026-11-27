# Ported from Avacom (avacom/alert_grouping/dimensions.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""An alert's canonical dimensions: host, service, environment, site, device IP and endpoint.

Each dimension is read from a list of fields, tried in order; the first with a usable value wins.
Every tool starts from GENERIC; a tool with its own habits has PROVIDER lists that replace the
generic one for a dimension (Zabbix puts the host in ``service``, Dynatrace lists its entities,
AppDynamics has applications, tiers and nodes, Checkmk's service is a check); an empty list means
the tool has no such field, so only the tenant's lists are read for it. A tenant edits them per
tool, or for every tool without its own list (``"*"``): tenant[tool] > PROVIDER[tool] >
tenant["*"] > GENERIC.

A field is a dotted path (``labels.instance``; a key with dots in it, ``labels.host.name``, is
found too), a list filter (``impactedEntities[type=HOST].name``: the first item whose ``type``
is HOST) or a tag (``tags:env``: ``env`` in "env:prod, app:x" or in ["env:prod", ...]).

Values are normalized: lower case; a host without its port or domain (an address goes to
device IP instead, so a name and an address never conflict); environments by their usual
aliases (prod and prd are production). Placeholders (unknown, undefined, n/a) count as missing.
An endpoint is what a synthetic test probes, a DNS name taken whole (api.bank.example): the test
target of a ThousandEyes alert, or a URL wherever a host is read (a Blackbox probe's instance).
Fields that change with every pod, process or container (UNSTABLE) are never read, and a host
that looks like a container id or a pod name is not one.

A tool with no service field of its own (LibreNMS, ThousandEyes, Checkmk, Icinga, Wazuh, Azure
Monitor) leaves its alerts' service to what other tools say about their host (``learns_service``;
the grouper looks it up).
"""

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

CANONICAL = ("host", "service", "environment", "site", "device_ip", "endpoint")

GENERIC: dict[str, list[str]] = {
    "host": ["host", "hostname", "hostName", "host_name", "labels.host", "labels.hostname", "labels.host.name",
             "node", "nodeName", "NodeName", "labels.node", "labels.nodename", "entityName", "entity_name",
             "labels.instance", "instance", "server", "computer", "tags:host"],
    "service": ["service", "labels.service", "service_name", "labels.service.name", "app", "labels.app",
                "application", "applicationName", "labels.application", "tier", "tierName", "labels.tier",
                "component", "labels.component", "job", "labels.job", "tags:service"],
    "environment": ["environment", "labels.environment", "labels.env", "env", "labels.deployment_environment",
                    "tags:env", "tags:environment"],
    "site": ["site", "labels.site", "datacenter", "labels.datacenter", "labels.dc", "dc", "region",
             "labels.region", "tags:site", "tags:datacenter", "tags:region"],
    "device_ip": ["device_ip", "ip", "ip_address", "ipAddress", "host_ip", "labels.ip", "labels.device_ip",
                  "labels.ip_address", "nodeIp"],
    "endpoint": ["endpoint", "labels.endpoint", "target", "labels.target"],
}

PROVIDER: dict[str, dict[str, list[str]]] = {
    # problems name their entities: {"type": "HOST", "name": "web01", "entity": "HOST-..."}; tags is "env:prod, app:x"
    "dynatrace": {
        "host": ["impactedEntities[type=HOST].name", "rootCauseEntity.name", "tags:host"],
        "service": ["impactedEntities[type=SERVICE].name", "impactedEntities[type=PROCESS_GROUP].name",
                    "impactedEntities[type=APPLICATION].name", "tags:service", "tags:app"],
        "environment": ["tags:env", "tags:environment"],
        "site": ["tags:site", "tags:datacenter", "tags:region"],
    },
    # the webhook names the application, tier and node (install/appdynamics: httpactiontemplate.json)
    "appdynamics": {"host": ["node", "nodeName", "NodeName"], "service": ["tier", "tierName", "application",
                                                                         "applicationName"]},
    # Zabbix sends its host as "service": its services come from the event's tags
    "zabbix": {"host": ["hostname", "host_name", "hostName", "service"],
               "service": ["tags.service", "tags.application", "tags.app", "tags.component"],
               "device_ip": ["ip_address", "host_ip", "hostIp"]},
    # Splunk's own "app" is the search app (e.g. search), not the monitored application
    "splunk": {"host": ["host", "result.host", "kubernetes.host"], "service": ["service", "result.service"]},
    # labels.stream is an MSN stream (a tool or a host): never a dimension
    "msn": {"host": ["labels.host", "host"], "service": ["service"]},
    # Checkmk's and Icinga's "service" is the check (CPU utilization, NTP time), not an application: none read
    "checkmk": {"service": [], "device_ip": ["address"]},
    "icinga2": {"service": []},
    # a device and its rule; nothing names the service the device carries
    "libre_nms": {"service": []},
    # the agent the rule fired on is the host
    "wazuh": {"host": ["agent_name"], "service": []},
    # the common alert schema names the resources it fired on (a virtual machine's name)
    "azuremonitoring": {"host": ["essentials.configurationItems"], "service": []},
    # an issue's entities with their types (entitiesData.types): a host, an APM application, a synthetic
    # monitor; impactedEntities alone (names, from a workflow template without the types) says none of that
    "newrelic": {"host": ["entities[type=HOST].name"],
                 "service": ["entities[type=APPLICATION].name", "entities[type=SERVICE].name"],
                 "endpoint": ["entities[type=MONITOR].name"]},
    # a test's target: testTargetsDescription lists it, a default test name starts with it ("api.bank.example -
    # HTTP Server"); hostname is the agent's or the device's
    "thousandeyes": {"endpoint": ["testTargetsDescription", "testName"], "service": []},
    "datadog": {"host": ["tags:host", "groups:host", "host"], "service": ["service", "tags:service"],
                "environment": ["tags:env", "tags:environment", "environment"],
                "site": ["tags:datacenter", "tags:site", "tags:region"]},
}

UNSTABLE = re.compile(
    r"^(pod|pods|pod_?name|pod_?uid|pod_?id|container_?id|containerid|pid|process_?id|uid|uuid|guid|id|"
    r"problem_?id|display_?id|event_?id|incident_?id|alert_?id|fingerprint|sid|seq|hash|trace_?id|span_?id|"
    r"request_?id)$", re.IGNORECASE)
_PLACEHOLDERS = {"", "unknown", "undefined", "none", "null", "nil", "n/a", "na", "-", "*", "default", "not set",
                 "localhost", "localhost.localdomain", "ip6-localhost"}
# a host name as DNS has it (an underscore allowed); "/dev/sda1", "10.0.0.0/24" or "010.001.002.003" are not hosts
_HOSTNAME = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?)*$")
_ENVIRONMENTS = {"prod": "production", "prd": "production", "production": "production", "live": "production",
                 "stg": "staging", "stage": "staging", "staging": "staging", "dev": "development",
                 "development": "development", "tst": "test", "testing": "test"}
# Prometheus scrape jobs that name an exporter, not the service it watches
_INFRASTRUCTURE_JOBS = {"node", "node-exporter", "node_exporter", "windows", "windows-exporter", "windows_exporter",
                        "wmi", "blackbox", "blackbox-exporter", "snmp", "snmp-exporter", "prometheus", "kubelet",
                        "cadvisor", "kube-state-metrics", "process-exporter", "pushgateway"}
_CONTAINER_ID = re.compile(r"^([0-9a-f]{12}|[0-9a-f]{64}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
# Kubernetes' random suffixes use these characters: payments-7d9f8c6b5-x2k4q, node-exporter-x2k4q
_K8S = "[bcdfghjklmnpqrstvwxz2456789]"
_POD_NAME = re.compile(rf"^[a-z0-9-]+-{_K8S}{{8,10}}-{_K8S}{{5}}$|^[a-z0-9-]+-(?=[a-z]*\d){_K8S}{{5}}$")
_FILTER = re.compile(r"^(?P<key>[^\[]+)\[(?P<field>[A-Za-z0-9_]+)=(?P<value>[^\]]+)\]$")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://")
_TEST_TYPE = re.compile(r"\s+-\s+.*$")  # "api.bank.example - http server": the target, then the test type


def _last_name(path: str) -> str:
    name = path.split(":", 1)[1] if ":" in path else path
    return _FILTER.sub(r"\g<key>", name.split(".")[-1])


def is_unstable(path: str) -> bool:
    """A field whose value changes with every pod, process, container or occurrence."""
    return bool(UNSTABLE.match(_last_name(path)))


def _get(obj, key: str):
    match = _FILTER.match(key)
    if match:
        items = obj.get(match["key"]) if isinstance(obj, dict) else None
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and str(item.get(match["field"], "")).lower() == match["value"].lower():
                    return item
        return None
    return obj.get(key) if isinstance(obj, dict) else None


def _dotted(obj, parts: list[str]):
    """The value at parts, also when a key itself has dots (labels.host.name as labels -> "host.name")."""
    if not parts:
        return obj
    for end in range(len(parts), 0, -1):
        value = _get(obj, ".".join(parts[:end]))
        if value is not None:
            found = _dotted(value, parts[end:])
            if found is not None:
                return found
    return None


def _tag(value, name: str):
    items = value.split(",") if isinstance(value, str) else value if isinstance(value, list) else []
    if isinstance(value, dict):
        return value.get(name)
    for item in items:
        if isinstance(item, str) and ":" in item:
            key, _, tag_value = item.strip().partition(":")
            if key.strip().lower() == name.lower():
                return tag_value.strip()
    return None


def lookup(alert: dict, path: str):
    """The raw value of a field path in an alert, or None."""
    if ":" in path:
        field, _, name = path.partition(":")
        return _tag(_dotted(alert, field.split(".")), name)
    value = _dotted(alert, path.split("."))
    if isinstance(value, list):  # a list of names (impacted_entity_names): its first
        value = next((item for item in value if isinstance(item, (str, int, float))), None)
    return value if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None


def _address(value: str) -> str | None:
    value = value.strip().strip("[]")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    return None if address.is_loopback or address.is_unspecified else str(address)


def _without_port(value: str) -> str:
    if value.startswith("["):  # [2001:db8::1]:9100
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:  # web01:9100 (an IPv6 address has more colons)
        return re.sub(r":\d{1,5}$", "", value)
    return value


def _endpoint(value: str) -> tuple[str, str] | None:
    """A probed target: an address is the device IP, a one-word name a host, a DNS name the endpoint."""
    value = _TEST_TYPE.sub("", value)
    if _URL.match(value):
        value = urlsplit(value).hostname or ""
    value = _without_port(value).rstrip(".")
    address = _address(value)
    if address:
        return "device_ip", address
    if value in _PLACEHOLDERS or not _HOSTNAME.match(value) or value.replace(".", "").isdigit():
        return None
    return ("endpoint", value) if "." in value else ("host", value)


def normalize(dimension: str, raw) -> tuple[str, str] | None:
    """(dimension, value) after normalization; a host that is an address becomes device_ip, a URL
    an endpoint."""
    value = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(raw))).strip().casefold()
    if value in _PLACEHOLDERS:
        return None
    if dimension == "endpoint" or (dimension == "host" and _URL.match(value)):
        return _endpoint(value)
    if dimension in ("host", "device_ip"):
        value = _without_port(value).rstrip(".")
        address = _address(value)
        if address:
            return "device_ip", address
        if dimension == "device_ip" or value in _PLACEHOLDERS or _CONTAINER_ID.match(value) or _POD_NAME.match(value):
            return None
        if not _HOSTNAME.match(value) or value.replace(".", "").isdigit():
            return None
        return "host", value.split(".", 1)[0]
    if dimension == "environment":
        return dimension, _ENVIRONMENTS.get(value, value)
    return dimension, value


def field_lists(provider_type: str | None, tenant_fields: dict | None = None) -> dict[str, list[str]]:
    """The fields read for each dimension of a tool's alerts."""
    tenant_fields = tenant_fields or {}
    provider = (provider_type or "").lower()
    built_in = PROVIDER.get(provider) or {}
    lists = {}
    for dimension in CANONICAL:
        sources = (tenant_fields.get(provider), built_in, tenant_fields.get("*"), GENERIC)
        if dimension in built_in and not built_in[dimension]:  # the tool has no such field
            sources = (tenant_fields.get(provider), tenant_fields.get("*"))
        for source in sources:
            if source and source.get(dimension):
                lists[dimension] = [path for path in source[dimension] if not is_unstable(path)]
                break
    return lists


def provider_of(alert: dict) -> str | None:
    source = alert.get("source")
    first = source[0] if isinstance(source, list) and source else source if isinstance(source, str) else None
    return alert.get("providerType") or first


def read(alert: dict, tenant_fields: dict | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """The alert's canonical dimensions, and the field each came from."""
    provider = provider_of(alert)
    dimensions: dict[str, str] = {}
    origins: dict[str, str] = {}
    for dimension, paths in field_lists(provider, tenant_fields).items():
        for path in paths:
            raw = lookup(alert, path)
            if raw is None:
                continue
            if dimension == "service" and _last_name(path) == "job" and str(raw).strip().lower() in _INFRASTRUCTURE_JOBS:
                continue
            found = normalize(dimension, raw)
            if found and found[0] not in dimensions:
                dimensions[found[0]] = found[1]
                origins[found[0]] = path
                if found[0] == dimension:
                    break
    return dimensions, origins


def extract(alert: dict, tenant_fields: dict | None = None) -> dict[str, str]:
    return read(alert, tenant_fields)[0]


def learns_service(provider_type: str | None, tenant_fields: dict | None = None) -> bool:
    """A tool with no service field (its built-in list is empty and the tenant gave it none): its
    alerts may take the service other tools name for their host."""
    return "service" not in field_lists(provider_type, tenant_fields)


def has_identity(dimensions: dict) -> bool:
    """Something to group by: a host, a service, a device address or an endpoint (environment and site
    are too broad)."""
    return any(dimensions.get(key) for key in ("host", "service", "device_ip", "endpoint"))
