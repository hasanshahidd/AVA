"""GCP project collector (identity + AI only, plan §8.13).

Credential keys: gcp_service_account_json (the key file, JSON text or dict), optional gcp_project_id
(default: the key's project_id) and gcp_locations (Vertex locations, list or comma text; default a bounded
list of the main Vertex regions). READ-ONLY: a token refresh, one project GET and Vertex list calls.
The private key is used to sign the token request only; it is never put in the properties.
"""
from __future__ import annotations

from typing import Any, Dict

from . import register, collect_section

_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]


@register("gcp_readonly")
def collect_gcp(creds: Dict[str, Any]) -> Dict[str, Any]:
    from ..cloud_ai import collect_gcp_ai, parse_service_account, vertex_locations
    try:
        from google.oauth2 import service_account  # type: ignore
        from google.auth.transport.requests import AuthorizedSession, Request  # type: ignore
    except ImportError:
        raise RuntimeError("google-auth not installed on this server")
    try:
        info = parse_service_account(creds.get("gcp_service_account_json"))
    except ValueError as e:
        raise RuntimeError(str(e))
    project = (creds.get("gcp_project_id") or info.get("project_id") or "").strip()
    if not project:
        raise RuntimeError("GCP project id is required (not in the service-account key)")

    # Connect signal: the key must mint a token; a hard failure here = connect failed.
    gcreds = service_account.Credentials.from_service_account_info(info, scopes=_SCOPES)
    try:
        gcreds.refresh(Request())
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"GCP credential validation failed: {e}")

    props: Dict[str, Any] = {"provider": "GCP", "project_id": project, "service_account": info.get("client_email")}

    def _project():
        r = AuthorizedSession(gcreds).get(f"https://cloudresourcemanager.googleapis.com/v1/projects/{project}",
                                          timeout=15)
        if r.status_code in (401, 403):
            raise PermissionError(f"HTTP {r.status_code}: permission denied on project {project}")
        r.raise_for_status()
        p = r.json()
        return {"project_id": p.get("projectId"), "project_number": p.get("projectNumber"),
                "name": p.get("name"), "state": p.get("lifecycleState")}
    props["project"] = collect_section(_project)

    if creds.get("ai_discovery_enabled", True) is not False:
        props["ai_services"] = collect_gcp_ai(gcreds, project, vertex_locations(creds.get("gcp_locations")))
    return props
