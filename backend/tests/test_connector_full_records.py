"""Connectors ask the vendor for every documented field, and fall back without losing the sync."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-full-records")

from grc.modules.connectors.providers import lansweeper, trend_vision_one


def test_lansweeper_keeps_the_base_fields_and_the_other_requests_when_a_site_rejects_a_new_path():
    ad = lansweeper.LansweeperAdapter(console_url=None, credentials={"api_token": "t"}, config={"site_id": "s"})
    asked = []

    def gql(query, variables=None):
        asked.append(query)
        if "cloudEnvName" in query:
            raise RuntimeError("Lansweeper: GraphQL error: unknown field")
        return {"site": {"assetResources": {"items": [{"key": "a1", "assetBasicInfo": {"name": "h1"}}],
                                            "pagination": {"next": None}}}}

    ad._gql = gql
    cis = ad.fetch_cis()
    assert [c.source_id for c in cis] == ["a1"]
    assert len(asked) == 1 + len(lansweeper._chunks())          # the base paths, then every further request
    refused = [k for k, v in ad.read_notes.items() if v.startswith("not read")]
    assert len(refused) == 1 and all(len(c) <= 30 for c in lansweeper._chunks())


class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def test_trend_merges_endpoint_details_and_stops_asking_on_rate_limit(monkeypatch):
    ad = trend_vision_one.TrendVisionOneAdapter(console_url="https://api.xdr.trendmicro.com",
                                                credentials={"api_token": "t"})
    replies = iter([_Resp(200, {"interfaces": [{"macAddress": "aa:bb"}]}), _Resp(429)])
    monkeypatch.setattr(trend_vision_one.requests, "get", lambda *a, **k: next(replies))
    rows = [{"agentGuid": "g1"}, {"agentGuid": "g2"}, {"agentGuid": "g3"}]
    out = ad._with_details(rows)
    assert out[0]["interfaces"][0]["macAddress"] == "aa:bb"
    assert out[1:] == rows[1:]
