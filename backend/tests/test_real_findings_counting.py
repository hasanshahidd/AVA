"""False positives are not findings and retired-asset closures are not remediations.

Locks (1) `real_findings_only` — drops status 'false_positive', keeps NULL/open/retired; and
(2) the exec dashboard's distinct fold (`distinct_rows`) — a group is open iff any member is open,
its representative is the most severe OPEN member, and member links re-point at the representative,
so the exec headline "open" equals the register's deduped open count.
"""
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import Vulnerability
from grc.modules.exec_dashboard.service import distinct_rows, summarize
from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES, real_findings_only


def test_real_findings_only_drops_false_positives_keeps_null_and_retired():
    engine = create_engine("sqlite://")
    Vulnerability.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    for i, st in enumerate(["open", "false_positive", None, "auto_closed_decommissioned", "remediated"], 1):
        db.add(Vulnerability(id=i, tenant_id=1, vuln_id=f"V-{i}", title=f"t{i}", severity="high", status=st))
    db.commit()
    kept = {v.id for v in db.query(Vulnerability).filter(real_findings_only()).all()}
    assert kept == {1, 3, 4, 5}


def _row(i, sev, status="open"):
    return {"id": i, "severity": sev, "status": status, "source": None, "discovered_at": None,
            "kev_flag": False, "public_exploit_count": 0, "exploitdb_count": 0, "epss_score": None,
            "cve_id": None, "affected_host": None}


def test_exec_distinct_fold_matches_register_open_rule():
    rows = [_row(1, "critical", "remediated"), _row(2, "medium"), _row(3, "high"), _row(4, "low", "closed")]
    reps, links = distinct_rows(rows, [[1, 2], [3], [4]], [(1, 10), (3, 11)], RESOLVED_STATUSES)
    assert [r["id"] for r in reps] == [2, 3, 4]          # open member represents a mixed group
    assert links == [(2, 10), (3, 11)]                    # the closed member's link moves to the rep
    f = summarize(reps, links, {10: ("a", True), 11: ("b", False)}, None, datetime(2026, 1, 1),
                  RESOLVED_STATUSES)["findings"]
    assert (f["total"], f["open"], f["resolved"], f["internet_exposed"]) == (3, 2, 1, 1)
    assert f["by_severity"]["medium"] == 1 and f["by_severity"]["critical"] == 0
