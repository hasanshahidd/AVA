"""Connectors fall back without losing the sync when a vendor refuses part of a read."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-full-records")

from grc.modules.connectors.providers import trend_vision_one


class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def test_trend_merges_endpoint_details_and_stops_asking_when_still_rate_limited(monkeypatch):
    from grc.modules.connectors.providers import _device_reports
    ad = trend_vision_one.TrendVisionOneAdapter(console_url="https://api.xdr.trendmicro.com",
                                                credentials={"api_token": "t"})
    calls = []
    replies = [_Resp(200, {"interfaces": [{"macAddress": "aa:bb"}]})]
    monkeypatch.setattr(trend_vision_one.requests, "get",
                        lambda *a, **k: calls.append(1) or (replies.pop(0) if replies else _Resp(429)))
    monkeypatch.setattr(_device_reports.time, "sleep", lambda s: None)
    rows = [{"agentGuid": "g1"}, {"agentGuid": "g2"}, {"agentGuid": "g3"}]
    out = ad._with_details(rows)
    assert out[0]["interfaces"][0]["macAddress"] == "aa:bb"
    assert out[1:] == rows[1:]
    assert len(calls) == 1 + 4      # a 429 is waited out and retried; still refused -> no more detail calls
