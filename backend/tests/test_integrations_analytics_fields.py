"""The scanner analytics service must only use columns the Vulnerability model really has.

It used to read Vulnerability.ava_severity / ava_risk_score / time_to_remediate_hours, none of which
exist, so GET /integrations/analytics/* answered 500 and the Integrations page never loaded.
"""
import inspect
import re

import grc.models as models
from grc.models import Vulnerability
from grc.modules.integrations.services import analytics_service


def test_every_vulnerability_column_the_service_reads_exists_on_the_model():
    source = inspect.getsource(analytics_service)
    used = set(re.findall(r"\bVulnerability\.([a-z_]+)", source))
    missing = sorted(name for name in used if not hasattr(Vulnerability, name))
    assert used, "the service should read Vulnerability columns"
    assert missing == []


def test_severity_score_and_time_to_remediate_map_onto_real_columns():
    assert analytics_service._SEVERITY is Vulnerability.severity
    assert analytics_service._SCORE is Vulnerability.composite_priority
    assert "closed_at" in str(analytics_service._TTR_HOURS)


def test_findings_filter_whitelists_state_and_severity():
    # unknown severities never reach SQL; states are a closed list the router validates
    assert analytics_service.FINDING_STATES == ("open", "closed", "overdue")
    assert [s for s in "critical,DROP TABLE,high".lower().split(",") if s in analytics_service.SEVERITIES] == ["critical", "high"]


def test_every_model_column_the_service_reads_exists():
    # the asset side read ITAsset.scanner_source / scanner_connection_id / total_vulns / is_assessed /
    # last_scan_date, none of which exist either
    source = inspect.getsource(analytics_service)
    for name in ("ITAsset", "IntegrationConnection", "SyncHistory", "VulnerabilityAssetLink", "OutboundExceptionRequest"):
        cls = getattr(models, name)
        missing = sorted(a for a in set(re.findall(r"\b%s\.([a-z_]+)" % name, source)) if not hasattr(cls, a))
        assert missing == [], f"{name}: {missing}"
