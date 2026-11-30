"""Guard: the outside-in (EASM) exploitability evidence counts DISTINCT findings (dedup_key fold),
not raw link rows. Before the fix an asset with 26 distinct open findings read "27 linked finding(s)"
on Risk Posture while its findings list showed 26."""
from types import SimpleNamespace

from grc.modules.risk_posture.service import _easm_cve_counts


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def join(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def all(self):
        return self.rows


class _Db:
    def __init__(self, rows):
        self.rows = rows

    def query(self, *cols):
        return _Query(self.rows)


# (id, cve_id, title, severity, affected_url, affected_component, kev_flag)
ROWS = [
    (1, None, "SQL Injection", "high", "https://x.test/a", "q", False),
    (2, None, "SQL Injection", "high", "https://x.test/a", "q", False),      # same finding, second link row
    (3, "CVE-2024-0001", "Old TLS", "medium", None, None, True),
]


def test_duplicate_rows_count_once():
    asset = SimpleNamespace(id=7, asset_type="web")
    cve, kev = _easm_cve_counts(asset, {}, db=_Db(ROWS))
    assert cve == 2
    assert kev == 1


def test_without_db_uses_probe_counts():
    asset = SimpleNamespace(id=7, asset_type="web")
    assert _easm_cve_counts(asset, {"cve_count": 4, "kev_count": 1}) == (4, 1)
