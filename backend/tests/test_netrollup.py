"""Network history tiers: hourly / daily rollup maths, idempotent re-runs, resolution choice, retention per tier."""
from datetime import datetime, timedelta

from grc.modules.netflow import analysis
from grc.modules.netmon import rollup
from tests.pg_scratch import scratch_session

D = datetime(2026, 12, 1)
NOW = datetime(2026, 12, 2, 0, 30)


def _seed(db):
    from grc.models import NetFlowBucket, NetIfSample, Tenant
    db.add_all([Tenant(id=1, name="t1", slug="t1"), Tenant(id=2, name="t2", slug="t2")])
    db.flush()
    s = lambda tid, ts, bps, util, up, err: NetIfSample(  # noqa: E731
        tenant_id=tid, connection_id=7, if_index=3, asset_id=11, if_name="Gi1/0/3", ts=ts, in_bps=bps, out_bps=bps / 2,
        in_util=util, out_util=util / 2, oper_up=up, err_pct=err)
    db.add_all([s(1, D.replace(hour=10), 100, 10, True, 0), s(1, D.replace(hour=10, minute=5), 200, 20, True, 1),
                s(1, D.replace(hour=10, minute=10), 300, 30, False, 2), s(1, D.replace(hour=11), 400, 40, True, 0),
                s(2, D.replace(hour=10), 9e9, 99, True, 0)])
    f = lambda tid, ts, src, b: NetFlowBucket(tenant_id=tid, ts=ts, exporter_asset_id=11, exporter_ip="10.0.0.1", src_ip=src,  # noqa: E731
                                              dst_ip="8.8.8.8", protocol=6, app_port=443, bytes=b, packets=b / 1000, flows=1)
    db.add_all([f(1, D.replace(hour=10), "10.0.0.5", 1000), f(1, D.replace(hour=10, minute=5), "10.0.0.5", 3000),
                f(1, D.replace(hour=11), "10.0.0.6", 500), f(2, D.replace(hour=10), "10.9.0.5", 1e12)])
    db.flush()


def test_rollup_math_and_idempotent_rerun():
    from grc.models import NetFlowRollup, NetIfRollup
    with scratch_session(full_schema=True) as db:
        _seed(db)
        first = rollup.run(db, 1, NOW)
        h = {r.ts.hour: r for r in db.query(NetIfRollup).filter(NetIfRollup.res == "hour").all()}
        assert set(h) == {10, 11} and all(r.tenant_id == 1 for r in h.values())           # tenant 2 untouched
        r = h[10]
        assert (r.samples, r.in_bps_avg, r.in_bps_max, r.out_bps_avg) == (3, 200, 300, 100)
        assert (r.in_util_avg, r.in_util_max, r.err_pct_avg, r.err_pct_max) == (20, 30, 1, 2)
        assert r.in_bytes == 600 * 300 / 8 and round(r.up_pct, 2) == 66.67 and r.if_name == "Gi1/0/3"
        day = db.query(NetIfRollup).filter(NetIfRollup.res == "day").one()
        assert day.ts == D and day.samples == 4 and day.in_bps_avg == (200 * 3 + 400) / 4 and day.in_bps_max == 400
        assert day.in_bytes == 1000 * 300 / 8 and round(day.up_pct, 2) == round((66.666 * 3 + 100) / 4, 2)
        fh = {(x.ts.hour, x.src_ip): x.bytes for x in db.query(NetFlowRollup).filter(NetFlowRollup.res == "hour").all()}
        assert fh == {(10, "10.0.0.5"): 4000, (11, "10.0.0.6"): 500}
        fd = {x.src_ip: (x.bytes, x.flows) for x in db.query(NetFlowRollup).filter(NetFlowRollup.res == "day").all()}
        assert fd == {"10.0.0.5": (4000, 2), "10.0.0.6": (500, 1)}
        assert first["if_hour"] == 2 and first["flow_day"] == 2
        counts = (db.query(NetIfRollup).count(), db.query(NetFlowRollup).count())
        rollup.run(db, 1, NOW)
        rollup.run(db, 1, NOW + timedelta(minutes=15))
        assert (db.query(NetIfRollup).count(), db.query(NetFlowRollup).count()) == counts      # no duplicates
        assert db.query(NetIfRollup).filter(NetIfRollup.res == "day").one().in_bps_avg == 250


def test_resolution_choice_and_series():
    with scratch_session(full_schema=True) as db:
        _seed(db)
        rollup.run(db, 1, NOW)
        assert [rollup.pick(h) for h in (1, 24, 25, 24 * 30, 24 * 30 + 1, 24 * 365)] == ["raw", "raw", "hour", "hour", "day", "day"]
        raw = rollup.if_series(db, [1], 7, 3, 24, now=NOW)
        assert raw["resolution"] == "raw" and len(raw["points"]) == 4 and raw["label"] == "5-minute samples"
        wk = rollup.if_series(db, [1], 7, 3, 24 * 7, now=NOW)
        assert wk["label"] == "hourly averages" and [p["in_bps"] for p in wk["points"]] == [200, 400]
        assert wk["points"][0]["max_util"] == 30
        yr = rollup.if_series(db, [1], 7, 3, 24 * 365, now=NOW)
        assert yr["resolution"] == "day" and [p["in_bps"] for p in yr["points"]] == [250]
        t2 = rollup.if_series(db, [2], 7, 3, 24 * 7, now=NOW)                                # no rollups yet: raw answers
        assert t2["resolution"] == "raw" and [p["in_bps"] for p in t2["points"]] == [9e9]       # its own data only
        s = analysis.summary(db, [1], 24 * 7, now=NOW)
        assert s["resolution"] == "hour" and s["resolution_label"] == "hourly averages" and s["totals"]["bytes"] == 4500
        assert [x["ip"] for x in s["by_source"]] == ["10.0.0.5", "10.0.0.6"]
        s = analysis.summary(db, [1], 24 * 90, now=NOW)
        assert s["resolution"] == "day" and s["totals"]["bytes"] == 4500 and len(s["series"]) == 1


def test_retention_per_tier():
    from grc.models import NetFlowRollup, NetIfRollup
    from grc.modules.netmon import alarms
    with scratch_session(full_schema=True) as db:
        _seed(db)
        rollup.run(db, 1, NOW)
        alarms.save_settings(db, 1, {"hourly_retention_days": 30, "daily_retention_days": 365}, "admin")
        rollup.purge(db, 1, NOW + timedelta(days=31))
        assert db.query(NetIfRollup).filter(NetIfRollup.res == "hour").count() == 0
        assert db.query(NetFlowRollup).filter(NetFlowRollup.res == "hour").count() == 0
        assert db.query(NetIfRollup).filter(NetIfRollup.res == "day").count() == 1           # daily kept longer
        rollup.purge(db, 1, NOW + timedelta(days=366))
        assert db.query(NetIfRollup).count() == 0 and db.query(NetFlowRollup).count() == 0
        try:
            alarms.save_settings(db, 1, {"daily_retention_days": 5}, "admin")
            raise AssertionError("too short a daily history must be refused")
        except ValueError as exc:
            assert "Daily history" in str(exc)
