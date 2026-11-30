"""Contract: Lansweeper Data API (developer.lansweeper.com/docs/data-api). GraphQL POST to
https://api.lansweeper.com/api/v2/graphql with `Authorization: Token <PAT>`; authorizedSites { sites { id } };
site(id).assetResources(assetPagination: {limit, page: FIRST|NEXT, cursor}, fields: [...]) ->
{total, pagination {next}, items} with items nested by the requested field paths."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import re

import pytest

from grc.modules.connectors.providers.lansweeper import LansweeperAdapter
from tests.vendor_mock import VendorMock, header

PAT, SITE = "ls-pat-1", "site-123"
URL = "/api/v2/graphql"


def _item(i):
    return {"key": f"asset-{i}", "assetBasicInfo": {"name": f"ws{i:04d}", "type": "Windows", "ipAddress": f"10.8.0.{i % 250}",
                                                     "mac": "00:50:56:aa:bb:cc", "fqdn": f"ws{i:04d}.corp.local"},
            "assetCustom": {"serialNumber": f"LS-{i}", "manufacturer": "Lenovo", "model": "ThinkPad T14",
                            "location": "HQ", "stateName": "Active"},
            "operatingSystem": {"caption": "Microsoft Windows 11 Enterprise"}}


@pytest.fixture()
def ls(monkeypatch):
    items = [_item(i) for i in range(1, 1201)]
    m = VendorMock("api.lansweeper.com")

    def gql(r):
        q = r.json["query"]
        if "authorizedSites" in q:
            return {"data": {"authorizedSites": {"sites": [{"id": SITE, "name": "HQ"}]}}}
        site = re.search(r'site\(id: "([^"]+)"\)', q).group(1)
        if site != SITE:
            return {"errors": [{"message": "Site not found"}]}
        limit = int(re.search(r"limit: (\d+)", q).group(1))
        page = re.search(r"page: (FIRST|NEXT)", q).group(1)
        cur = re.search(r'cursor: "([^"]+)"', q)
        if limit > 500 or (page == "NEXT") != bool(cur):
            return {"errors": [{"message": "Invalid assetPagination"}]}
        start = int(cur.group(1)) if cur else 0
        chunk = items[start:start + limit]
        nxt = str(start + limit) if start + limit < len(items) else None
        return {"data": {"site": {"assetResources": {"total": len(items), "pagination": {"next": nxt},
                                                     "items": chunk}}}}

    m.route("POST", URL, auth=header("Authorization", f"Token {PAT}"), json={"query"}, reply=gql)
    m.start(monkeypatch)
    yield m
    m.stop()


def _a(token=PAT, site=SITE):
    return LansweeperAdapter(console_url=None, credentials={"api_token": token}, config={"site_id": site})


def test_test_connection_ok_bad_token_and_wrong_site(ls):
    assert _a().test_connection().success
    bad = _a(token="bad-pat").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-pat" not in bad.message
    assert "no access to site" in _a(site="other").test_connection().message


def test_cursor_paged_import_with_telemetry(ls):
    cis = _a().fetch_cis()
    assert len(cis) == 1200 and len(ls.requests_to(URL)) == 3
    assert {c.host for c in ls.calls} == {"api.lansweeper.com"}
    c = cis[0]
    assert (c.source_id, c.host_name, c.fqdn, c.ip_address, c.serial_number, c.model, c.os_name) == \
        ("asset-1", "ws0001", "ws0001.corp.local", "10.8.0.1", "LS-1", "ThinkPad T14", "Microsoft Windows 11 Enterprise")
    assert (c.status, c.owner, c.criticality, c.environment) == ("Active", None, None, None)


def test_graphql_error_is_clean(ls):
    with pytest.raises(RuntimeError, match="GraphQL error: Site not found"):
        _a(site="gone").fetch_cis()
