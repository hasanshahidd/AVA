# Ported from Avacom (avacom/rca/audit.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The audit trail of approved fixes (Phase 6.6).

Every decision and command goes to the incident's activity (action "Incident
fix") and, when an MSN provider has an audit key, to MSN as tamper-evident
events in its own stream. When MSN is the trail, a command does not run unless
its "started" event reached MSN (``grc.modules.helpdesk_native.rca.rca.fix``). Texts are masked and kept
on one line, so a comment cannot hide a secret or fake another entry.
"""

import datetime
import logging

from grc.modules.helpdesk_native.rca.compat.db import add_audit
from grc.modules.helpdesk_native.rca.compat.models import ActionType
from grc.modules.helpdesk_native.rca.compat.providers import ProvidersFactory
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

SYSTEM_USER = "system:fix-runner"  # no person can sign in with it
SINK_MSN, SINK_ACTIVITY = "msn", "activity"
MAX_MESSAGE_CHARS = 2000
logger = logging.getLogger(__name__)


def clean(text: str | None, limit: int = MAX_MESSAGE_CHARS, with_emails: bool = False) -> str:
    """Masked, on one line, at most limit. People's own texts are cleaned with emails masked;
    an audit line keeps them, since it says who acted."""
    text = " ".join(Redactor(skip=("email",) if with_emails else ()).text(str(text or "")).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _msn_providers(tenant_id: str) -> list:
    return [p for p in ProvidersFactory.get_installed_providers(tenant_id=tenant_id, include_details=True)
            if p.type == "msn" and (p.details or {}).get("authentication", {}).get("audit_api_key")]


def sink(tenant_id: str) -> str:
    """Where the trail goes besides the incident activity."""
    return SINK_MSN if _msn_providers(tenant_id) else SINK_ACTIVITY


def event(action: str, message: str, user: str, outcome: str = "success", host: str | None = None,
          severity: str = "notice", **attributes) -> dict:
    """One MSN event about a fix."""
    record = {"@timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
              "service": "caiva_helpdesk_rca", "user": user, "category": "config", "action": action, "outcome": outcome,
              "severity": severity, "message": clean(message, with_emails=True),
              "attributes": Redactor(skip=("email",)).value({k: v for k, v in attributes.items() if v is not None})}
    if host:
        record["host"] = host
    return record


def record(tenant_id: str, incident_id: str, events: list[dict]) -> bool:
    """Write the events to the incident's activity and, when it is the trail, to MSN.
    True when the trail has them: MSN took them, or MSN is not the trail and the activity did."""
    activity_ok = True
    for item in events:
        try:
            add_audit(tenant_id, str(incident_id), item.get("user") or SYSTEM_USER, ActionType.INCIDENT_FIX,
                      item["message"])
        except Exception:
            activity_ok = False
            logger.exception("could not add a fix event to the incident's activity")
    providers = _msn_providers(tenant_id)
    if not providers:
        return activity_ok
    try:
        msn = ProvidersFactory.get_installed_provider(tenant_id=tenant_id, provider_id=providers[0].id,
                                                      provider_type="msn")
        msn.record_events(events)
        return True
    except Exception as exc:
        logger.warning("could not write the fix audit to MSN", extra={"incident_id": str(incident_id),
                                                                      "error": str(exc)})
        return False
