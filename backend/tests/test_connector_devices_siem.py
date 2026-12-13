"""SIEM host lists -> assets -> Risk Posture factors.

Datadog hosts, Elastic Defend endpoints, Sentinel (Log Analytics Heartbeat), Sumo Logic installed
collectors, Graylog sidecars, Splunk `| metadata type=hosts` and InsightIDR assets, each over real
HTTP against a strict vendor mock (tests/vendor_mock.py) shaped like the vendor's API reference,
written by the real sync runner and scored by the real Risk Posture telemetry.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-devices-siem")

import json
from datetime import datetime, timedelta, timezone

import pytest

from grc.models import ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import datadog_siem, elastic_security
from grc.modules.connectors.providers.datadog_siem import DatadogSiemAdapter
from grc.modules.connectors.providers.elastic_security import ElasticSecurityAdapter
from grc.modules.connectors.providers.graylog import GraylogAdapter
from grc.modules.connectors.providers.rapid7_insightidr import InsightIdrAdapter
from grc.modules.connectors.providers.sentinel import SentinelAdapter
from grc.modules.connectors.providers.splunk import SplunkAdapter
from grc.modules.connectors.providers.sumo_logic import SumoLogicAdapter

from tests.test_connector_devices_phase2 import _conn, _factors, db  # noqa: F401 - db is a fixture
from tests.vendor_mock import VendorMock, basic, bearer, header

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
NOW_EPOCH = int(datetime.now(timezone.utc).timestamp())


def _section(db, provider, **match):
    a = db.query(ITAsset).filter_by(**match).one()
    return a, a.platform_properties[f"connector_{provider}"]


def _sync(adapter, provider, db, mock):
    try:
        res = sync_runner._dispatch_sync(adapter, _conn(provider, "siem"), db)
    finally:
        mock.stop()
    assert res.success, res.errors
    assert "devices_error" not in res.details, res.details.get("devices_error")
    return res


# ─── Datadog: GET /api/v1/hosts ───────────────────────────────────────

DD_HOSTS = [
    {"aliases": ["web01.internal"], "apps": ["agent", "nginx"], "aws_name": "web01", "host_name": "i-0abc123",
     "id": 4101, "is_muted": False, "last_reported_time": NOW_EPOCH - 7200, "mute_timeout": None, "name": "web01",
     "meta": {"agent_version": "7.52.0", "platform": "linux", "machine": "x86_64", "processor": "Intel Xeon",
              "nixV": ["Ubuntu", "22.04", "jammy"], "winV": [], "socket-hostname": "web01",
              "gohai": json.dumps({"network": {"ipaddress": "10.2.0.7", "macaddress": "0a:1b:2c:3d:4e:5f"}})},
     "metrics": {"cpu": 3.2, "iowait": 0.1, "load": 0.5}, "sources": ["aws", "agent"],
     "tags_by_source": {"Datadog": ["env:prod"]}, "up": False},
    {"aliases": [], "apps": ["agent"], "host_name": "db02", "id": 4102, "is_muted": False,
     "last_reported_time": NOW_EPOCH, "name": "db02",
     "meta": {"agent_version": "7.52.0", "platform": "windows", "winV": ["Windows Server 2022", "10.0.20348"]},
     "metrics": {"cpu": 9.0, "iowait": 0.0, "load": 1.0}, "sources": ["agent"], "tags_by_source": {}, "up": True},
]


def test_datadog_hosts_land_on_assets_and_score(monkeypatch, db):
    monkeypatch.setattr(datadog_siem, "_HOSTS_PAGE", 1)  # walk the start/count paging
    keys = lambda r: header("DD-API-KEY", "ak")(r) and header("DD-APPLICATION-KEY", "pk")(r)  # noqa: E731
    m = VendorMock("api.datadoghq.eu")
    m.route("POST", "/api/v2/security_monitoring/signals/search", auth=keys, json={"filter", "page"},
            reply={"data": [], "meta": {"page": {}}})
    m.route("GET", "/api/v1/hosts", auth=keys, required={"start", "count", "from", "include_hosts_metadata"},
            query={"filter", "sort_field", "sort_dir", "include_muted_hosts_data"},
            reply=lambda r: {"host_list": DD_HOSTS[int(r.query["start"]):int(r.query["start"]) + 1],
                             "total_matching": 2, "total_returned": 1})
    m.start(monkeypatch)
    ad = DatadogSiemAdapter(console_url=None, credentials={"api_key": "ak", "application_key": "pk"},
                            config={"site": "datadoghq.eu"})
    res = _sync(ad, "datadog_siem", db, m)
    assert res.details["assets"] == {"devices": 2, "created": 2, "updated": 0}
    sent = m.requests_to("/api/v1/hosts")[0].query
    assert sent["include_hosts_metadata"] == "true" and int(sent["from"]) < NOW_EPOCH - 6 * 86400  # 7-day window

    web, sec = _section(db, "datadog_siem", host_name="web01")
    assert (web.ip_address, web.primary_mac, web.os_version) == ("10.2.0.7", "0a:1b:2c:3d:4e:5f", "Ubuntu 22.04 jammy")
    assert sec["agent_status"] == "offline" and sec["record_id"] == "4101"
    assert sec["data"].items() >= {"up": False, "agent_version": "7.52.0", "platform": "linux", "muted": False,
                                   "sources": ["aws", "agent"], "apps": ["agent", "nginx"], "aws_name": "web01",
                                   "unix_version": ["Ubuntu", "22.04", "jammy"], "cpu_pct": 3.2}.items()
    assert sec["data"]["last_reported"] == datetime.fromtimestamp(NOW_EPOCH - 7200, timezone.utc).isoformat()
    assert "windows_version" not in sec["data"]                              # empty list left out
    assert _factors(web)["datadog_siem__up"]["score"] == 1.0
    db02, _ = _section(db, "datadog_siem", host_name="db02")
    assert db02.ip_address is None and _factors(db02)["datadog_siem__up"]["score"] == 0.0


# ─── Elastic Security: GET /api/endpoint/metadata ─────────────────────

def _endpoint(agent_id, hostname, ips, status, policy_status, isolated):
    return {"host_status": status, "last_checkin": NOW,
            "policy_info": {"agent": {"configured": {"id": "ap1", "revision": 3}, "applied": {"id": "ap1", "revision": 3}},
                            "endpoint": {"id": "p1", "revision": 5}},
            "metadata": {"@timestamp": NOW_EPOCH * 1000, "agent": {"id": agent_id, "version": "8.15.2", "type": "endpoint"},
                         "elastic": {"agent": {"id": agent_id}},
                         "Endpoint": {"status": "enrolled", "state": {"isolation": isolated},
                                      "configuration": {"isolation": isolated},
                                      "policy": {"applied": {"id": "p1", "name": "Protect servers", "status": policy_status,
                                                             "endpoint_policy_version": 5, "version": 7}}},
                         "host": {"id": f"h-{agent_id}", "hostname": hostname, "name": hostname, "ip": ips,
                                  "mac": [f"00-50-56-AA-BB-{agent_id[-1]}0"], "architecture": "x86_64",
                                  "os": {"name": "Windows", "full": "Windows Server 2022 Datacenter", "version": "21H2",
                                         "platform": "windows", "family": "windows"}}}}


EL_HOSTS = [_endpoint("a1", "dc01", ["127.0.0.1", "::1", "fe80::1", "10.3.0.21"], "offline", "failure", True),
            _endpoint("a2", "app02", ["10.3.0.22"], "healthy", "success", False)]


def test_elastic_defend_endpoints(monkeypatch, db):
    monkeypatch.setattr(elastic_security, "_HOST_PAGE", 1)
    auth = header("authorization", "ApiKey ek")
    m = VendorMock("kibana.example.com")
    m.route("POST", "/s/sec/api/detection_engine/signals/search", auth=auth, json={"query", "size"},
            reply={"hits": {"hits": []}})
    m.route("GET", "/s/sec/api/endpoint/metadata", auth=auth,
            query={"page", "pageSize", "kuery", "hostStatuses", "sortField", "sortDirection"},
            reply=lambda r: {"data": EL_HOSTS[int(r.query["page"]):int(r.query["page"]) + 1], "total": 2,
                             "page": int(r.query["page"]), "pageSize": 1, "sortField": "enrolled_at",
                             "sortDirection": "desc"})
    m.start(monkeypatch)
    ad = ElasticSecurityAdapter(console_url="https://kibana.example.com:5601", credentials={"api_key": "ek"},
                                config={"space_id": "sec"})
    res = _sync(ad, "elastic_security", db, m)
    assert res.details["assets"]["created"] == 2
    assert [c.query["page"] for c in m.requests_to("/s/sec/api/endpoint/metadata")] == ["0", "1"]  # 0-based

    dc, sec = _section(db, "elastic_security", host_name="dc01")
    assert dc.ip_address == "10.3.0.21" and dc.os_version == "Windows Server 2022 Datacenter"  # not loopback / IPv6
    assert sec["isolated"] is True and sec["agent_status"] == "offline"
    assert sec["data"]["policy"] == "Protect servers" and sec["data"]["agent_version"] == "8.15.2"
    by = _factors(dc)
    assert by["elastic_security__host_status"]["score"] == 0.7
    assert by["elastic_security__policy_status"]["score"] == 1.0
    app = _factors(db.query(ITAsset).filter_by(host_name="app02").one())
    assert app["elastic_security__host_status"]["score"] == 0.0 and app["elastic_security__policy_status"]["score"] == 0.0


# ─── Microsoft Sentinel: Log Analytics Heartbeat ──────────────────────

WS = "/subscriptions/sub-1/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/ws-sec"
HB_COLUMNS = [("Computer", "string"), ("ComputerIP", "string"), ("ComputerPrivateIPs", "dynamic"),
              ("OSType", "string"), ("OSName", "string"), ("OSMajorVersion", "string"), ("OSMinorVersion", "string"),
              ("Version", "string"), ("Category", "string"), ("ComputerEnvironment", "string"),
              ("ResourceType", "string"), ("ResourceId", "string"), ("VMUUID", "string"), ("TimeGenerated", "datetime")]
HB_ROWS = [
    ["vm-web01.contoso.local", "20.10.1.5", '["10.5.0.4"]', "Linux", "Ubuntu", "22", "04", "1.33.1",
     "Azure Monitor Agent", "Azure", "virtualMachines",
     "/subscriptions/sub-1/resourceGroups/rg-web/providers/Microsoft.Compute/virtualMachines/vm-web01",
     "4c4c4544-0042", (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.123Z")],
    ["FILESRV", "198.51.100.7", "[]", "Windows", "Windows Server 2019 Datacenter", "10", "0", "10.20.18069.0",
     "Direct Agent", "Non-Azure", "", "", "", NOW],
]


def _sentinel_mock(monkeypatch, query_status=200):
    m = VendorMock("login.microsoftonline.com", "management.azure.com", "api.loganalytics.azure.com")
    m.route("POST", "/ten-1/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "client_id": "app", "client_secret": "s", "scope": None},
            reply=lambda r: {"token_type": "Bearer", "expires_in": 3599,
                             "access_token": {"https://management.azure.com/.default": "arm-tok",
                                              "https://api.loganalytics.azure.com/.default": "la-tok"}[r.form["scope"]]})
    m.route("GET", WS + "/providers/Microsoft.SecurityInsights/incidents", auth=bearer("arm-tok"),
            required={"api-version"}, query={"$filter", "$orderby", "$top"}, reply={"value": []})

    def query(r):
        if query_status != 200:
            return query_status, {"error": {"code": "InsufficientAccessError", "message": "no access to read logs"}}
        if not r.json["query"].startswith("Heartbeat"):  # the optional tables: not in this workspace
            return 400, {"error": {"code": "BadArgumentError", "message": "Failed to resolve table expression"}}
        assert r.json["timespan"] == "P730D"                   # every machine the workspace still holds
        return {"tables": [{"name": "PrimaryResult", "columns": [{"name": n, "type": t} for n, t in HB_COLUMNS],
                            "rows": HB_ROWS}]}
    m.route("POST", "/v1" + WS + "/query", auth=bearer("la-tok"), json={"query"}, reply=query)
    m.start(monkeypatch)
    return m


def _sentinel():
    return SentinelAdapter(console_url=None, credentials={"client_id": "app", "client_secret": "s"},
                           config={"tenant_id": "ten-1", "subscription_id": "sub-1", "resource_group": "rg-sec",
                                   "workspace_name": "ws-sec"})


def test_sentinel_heartbeat_machines(monkeypatch, db):
    m = _sentinel_mock(monkeypatch)
    res = _sync(_sentinel(), "sentinel", db, m)
    assert res.details["assets"]["created"] == 2

    web, sec = _section(db, "sentinel", host_name="vm-web01.contoso.local")
    assert web.ip_address == "10.5.0.4" and web.os_version == "Ubuntu 22.04"  # private IP, never the public one
    assert sec["agent_status"] == "stale"                                      # last heartbeat 10 days ago
    assert sec["data"]["environment"] == "Azure" and sec["data"]["public_ip"] == "20.10.1.5"
    assert sec["data"]["agent_category"] == "Azure Monitor Agent" and sec["data"]["agent_version"] == "1.33.1"
    fs, fsec = _section(db, "sentinel", host_name="FILESRV")
    assert fs.ip_address is None and fsec["agent_status"] == "online"
    assert "azure_resource_id" not in fsec["data"]                            # empty values are left out
    # nothing measured: the update / protection tables this workspace lacks were not read
    assert not [k for k, f in _factors(fs).items() if k.startswith("sentinel__") and f["state"] == "measured"]


def test_sentinel_without_log_access_still_syncs_incidents(monkeypatch, db):
    m = _sentinel_mock(monkeypatch, query_status=403)
    try:
        res = sync_runner._dispatch_sync(_sentinel(), _conn("sentinel", "siem"), db)
    finally:
        m.stop()
    assert res.success and not res.errors and "403" in res.details["devices_error"]
    assert db.query(ITAsset).count() == 0


# ─── Sumo Logic: GET /api/v1/collectors?filter=installed ──────────────

SUMO_COLLECTORS = [
    {"id": 101, "name": "web01-collector", "hostName": "web01.corp.local", "collectorType": "Installable",
     "alive": False, "lastSeenAlive": (NOW_EPOCH - 3 * 86400) * 1000, "collectorVersion": "19.470-4",
     "ephemeral": False, "description": "", "osName": "Linux", "osVersion": "5.15.0-1051-aws", "osArch": "amd64",
     "osTime": 1765350000000, "category": "prod/web", "timeZone": "UTC", "sourceSyncMode": "UI",
     "fields": {}, "links": [{"rel": "sources", "href": "/v1/collectors/101/sources"}]},
    {"id": 102, "name": "FIN-PC-12", "collectorType": "Installable", "alive": True,
     "lastSeenAlive": NOW_EPOCH * 1000, "collectorVersion": "19.470-4", "ephemeral": False,
     "osName": "Windows 10", "osVersion": "10.0", "osArch": "amd64", "category": "workstations",
     "links": [{"rel": "sources", "href": "/v1/collectors/102/sources"}]},
]


def test_sumo_installed_collectors(monkeypatch, db):
    auth = basic("sid", "skey")
    m = VendorMock("api.us2.sumologic.com")
    m.route("POST", "/api/v1/search/jobs", auth=auth, json={"query", "from", "to"}, reply=(202, {"id": "J1"}))
    m.route("GET", "/api/v1/search/jobs/J1", auth=auth, reply={"state": "DONE GATHERING RESULTS", "messageCount": 0})
    m.route("DELETE", "/api/v1/search/jobs/J1", auth=auth, reply={})
    m.route("GET", "/api/v1/collectors", auth=auth, query={"filter", "limit", "offset"},
            reply=lambda r: {"collectors": SUMO_COLLECTORS if r.query.get("filter") == "installed"
                             and r.query.get("offset", "0") == "0" else []})
    m.start(monkeypatch)
    ad = SumoLogicAdapter(console_url="https://api.us2.sumologic.com",
                          credentials={"access_id": "sid", "access_key": "skey"})
    res = _sync(ad, "sumo_logic", db, m)
    assert res.details["assets"]["created"] == 2

    web, sec = _section(db, "sumo_logic", host_name="web01.corp.local")
    assert sec["agent_status"] == "offline" and web.os_version == "Linux 5.15.0-1051-aws"
    assert sec["data"].items() >= {"alive": False, "collector_version": "19.470-4", "os_arch": "amd64",
                                   "category": "prod/web", "ephemeral": False, "collector_type": "Installable",
                                   "os_name": "Linux", "time_zone": "UTC", "sync_mode": "UI"}.items()
    assert "last_seen_alive" in sec["data"] and "description" not in sec["data"]
    assert _factors(web)["sumo_logic__alive"]["score"] == 1.0
    pc = db.query(ITAsset).filter_by(host_name="FIN-PC-12").one()                 # no hostName: the collector name
    assert _factors(pc)["sumo_logic__alive"]["score"] == 0.0


# ─── Graylog: GET /api/sidecars ───────────────────────────────────────

def _sidecar(node_id, name, ip, os_name, code, msg, active):
    return {"node_id": node_id, "node_name": name, "sidecar_version": "1.5.0", "active": active,
            "last_seen": NOW, "assignments": [], "collectors": ["5f1e0c8a1d41c8a3b7e7a111"],
            "node_details": {"operating_system": os_name, "ip": ip, "collector_configuration_directory": None,
                             "metrics": {"disks_75": [], "cpu_idle": 97.5, "load_1": 0.2}, "log_file_list": None,
                             "tags": ["dc", "windows"] if os_name == "Windows" else [],
                             "status": {"status": code, "message": msg,
                                        "collectors": [{"collector_id": "5f1e0c8a1d41c8a3b7e7a111", "status": code,
                                                        "message": msg, "verbose_message": ""}]}}}


GL_SIDECARS = [_sidecar("8a7f-1", "dc01", "10.4.0.10", "Windows", 2, "1 collector failing", True),
               _sidecar("8a7f-2", "proxy01", "10.4.0.11", "Linux", 0, "Received no ping signal", False)]


def test_graylog_sidecars(monkeypatch, db):
    auth = basic("gtok", "token")
    m = VendorMock("graylog.example.com")
    m.route("POST", "/api/events/search", auth=auth, json={"page", "per_page", "filter", "timerange"},
            reply={"events": [], "total_events": 0, "context": {"event_definitions": {}}})
    m.route("GET", "/api/sidecars", auth=auth, query={"page", "per_page", "query", "sort", "order", "only_active"},
            reply=lambda r: {"query": "", "total": 2, "only_active": False, "sort": "node_name", "order": "asc",
                             "pagination": {"total": 2, "count": 2, "page": 1, "per_page": 500},
                             "sidecars": GL_SIDECARS if r.query.get("page") == "1" else [], "filters": None})
    m.start(monkeypatch)
    ad = GraylogAdapter(console_url="https://graylog.example.com:9000", credentials={"api_token": "gtok"})
    res = _sync(ad, "graylog", db, m)
    assert res.details["assets"]["created"] == 2 and len(m.requests_to("/api/sidecars")) == 1

    dc, sec = _section(db, "graylog", host_name="dc01")
    assert dc.ip_address == "10.4.0.10" and sec["agent_status"] == "online"
    assert sec["data"]["collector_status"] == "failing" and sec["data"]["tags"] == ["dc", "windows"]
    assert _factors(dc)["graylog__collector_status"]["score"] == 1.0
    by = _factors(db.query(ITAsset).filter_by(host_name="proxy01").one())
    assert by["graylog__active"]["score"] == 1.0 and by["graylog__collector_status"]["score"] == 0.0


# ─── Splunk: | metadata type=hosts ────────────────────────────────────

def test_splunk_metadata_hosts(monkeypatch, db):
    auth = bearer("stok")
    m = VendorMock("splunk.example.com")
    m.route("POST", "/services/search/jobs", auth=auth,
            form={"search": None, "exec_mode": "blocking", "output_mode": "json", "earliest_time": None,
                  "latest_time": "now"},
            reply=lambda r: (201, {"sid": "hosts_1" if r.form["search"].startswith("| metadata type=hosts")
                                   else "events_1"}))
    hosts = [{"firstTime": "1730000000", "lastTime": str(NOW_EPOCH - 60), "recentTime": str(NOW_EPOCH),
              "totalCount": "48211", "type": "hosts", "host": "web01"},
             {"firstTime": "1730000000", "lastTime": str(NOW_EPOCH - 120), "recentTime": str(NOW_EPOCH),
              "totalCount": "905", "type": "hosts", "host": "10.9.0.4"}]
    m.route("GET", r"/services/search/jobs/(\w+)/results", auth=auth, required={"output_mode", "offset", "count"},
            reply=lambda r: {"preview": False, "init_offset": 0, "messages": [],
                             "results": hosts if r.match.group(1) == "hosts_1" and r.query["offset"] == "0" else []})
    m.route("DELETE", r"/services/search/jobs/\w+", auth=auth, reply={})
    m.start(monkeypatch)
    res = _sync(SplunkAdapter(console_url="https://splunk.example.com:8089", credentials={"api_token": "stok"}),
                "splunk", db, m)
    assert res.details["assets"]["created"] == 2
    spl = [c.form["search"] for c in m.requests_to("/services/search/jobs", "POST")]
    assert any(s.startswith("| metadata type=hosts index=*") for s in spl)

    web, sec = _section(db, "splunk", host_name="web01")
    assert sec["data"]["first_seen"] == "2024-10-27T03:33:20+00:00" and sec["data"]["total_events"] == "48211"
    assert {"last_event", "last_indexed"} <= set(sec["data"])
    ip_host = db.query(ITAsset).filter_by(ip_address="10.9.0.4").one()          # an address-only host
    assert ip_host.host_name is None and ip_host.name == "10.9.0.4"
    assert not [k for k in _factors(web) if k.startswith("splunk__")]


# ─── Rapid7 InsightIDR: POST /idr/v1/assets/_search ───────────────────

def test_insightidr_assets_match_by_name(monkeypatch, db):
    known = ITAsset(tenant_id=1, name="morbo", asset_type="workstation", host_name="morbo.tor.acme.com")
    db.add(known)
    db.commit()
    key = header("x-api-key", "rk")
    pages = [[{"rrn": "rrn:uba:eu:6bcf:asset:83002c85d7c6", "name": "morbo.tor.acme.com"}],
             [{"rrn": "rrn:uba:eu:6bcf:asset:91aa00be11f2", "name": "fry-laptop"}]]
    m = VendorMock("eu.api.insight.rapid7.com")
    m.route("GET", "/idr/v2/investigations", auth=key, query={"statuses", "size", "index", "sort", "start_time"},
            reply={"data": [], "metadata": {"index": 0, "size": 100, "total_pages": 0, "total_data": 0}})
    m.route("POST", "/idr/v1/assets/_search", auth=key, query={"index", "size"}, json={"search", "sort"},
            reply=lambda r: {"data": pages[int(r.query["index"])],
                             "metadata": {"index": int(r.query["index"]), "size": int(r.query["size"]),
                                          "total_pages": 2, "total_data": 2}})
    m.start(monkeypatch)
    res = _sync(InsightIdrAdapter(console_url=None, credentials={"api_key": "rk"}, config={"region": "eu"}),
                "rapid7_insightidr", db, m)
    assert res.details["assets"] == {"devices": 2, "created": 1, "updated": 1}
    assert [c.query["size"] for c in m.requests_to("/idr/v1/assets/_search")] == ["1000", "1000"]
    db.refresh(known)
    assert known.platform_properties["connector_rapid7_insightidr"]["data"] == {
        "rrn": "rrn:uba:eu:6bcf:asset:83002c85d7c6", "name": "morbo.tor.acme.com"}
