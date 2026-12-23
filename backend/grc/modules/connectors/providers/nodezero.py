"""Horizon3.ai NodeZero adapter — autonomous pen-test inbound.

Pulls weaknesses NodeZero PROVED during its autonomous pentests (has_proof =
true — it exploited them and captured proof) and maps each to an
ExploitConfirmation, the same signal metasploit.py / core_impact.py feed.

Auth: POST {api}/v1/auth {"key": <API key>} -> {"token"} (a short-lived JWT),
then GraphQL at POST {api}/v1/graphql with `Authorization: Bearer <token>`.
Queries used: pentests_page (every page; ops completed since the last sync) and weaknesses_page (per op, every
page; a host's weaknesses come from the newest of those ops that reached it, which is its whole open set), each
weakness with every documented scalar, its MITRE mappings, its Vuln (description, impact, mitigations,
references, KEV / ransomware / exploit flags) and its proofs; a NodeZero that rejects a selection steps down.
Docs: https://docs.horizon3.ai/api/ (GraphQL schema in the H3 API explorer).
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import (aware, FETCH_TIMEOUT, TEST_TIMEOUT, CachedToken, cves_in, finding_of, finding_severity,
                           note_read, ok, parse_ts, probe)

logger = logging.getLogger(__name__)

VENDOR = "NodeZero"
_REGIONS = {"us": "https://api.gateway.horizon3ai.com", "eu": "https://api.gateway.horizon3ai.eu"}
_PAGE = 100  # PageInput.page_size maximum

PENTESTS_Q = """query Pentests($page: PageInput) {
  pentests_page(page_input: $page) { pentests { op_id name state completed_at } }
}"""
WEAKNESSES_Q = """query Weaknesses($op: OpInput!, $page: PageInput) {
  weaknesses_page(input: $op, page_input: $page) {
    weaknesses { uuid created_at vuln_id vuln_name vuln_category ip has_proof score severity }
  }
}"""
# Every documented Weakness scalar (docs.horizon3.ai/api/graphql); the base query is the fallback
# for a NodeZero that rejects one of them.
WEAKNESSES_FULL_Q = WEAKNESSES_Q.replace(
    "ip has_proof score severity }",
    "ip has_proof score severity vuln_aliases vuln_short_name vuln_cisa_kev "
    "vuln_known_ransomware_campaign_use op_id proof_failure_code proof_failure_reason base_score "
    "base_severity context_score context_severity context_score_description time_to_finding_hms "
    "time_to_finding_s affected_asset_display_name affected_asset_short_name downstream_impact_types "
    "attack_paths_count affected_credentials_count portal_url weakness_ref }")
# Weakness.vuln (description / remediation live there), mitre_mappings and proofs (docs.horizon3.ai/api/graphql)
WEAKNESSES_VULN_Q = WEAKNESSES_FULL_Q.replace(
    "portal_url weakness_ref }",
    "portal_url weakness_ref context_score_description_md diff_status "
    "mitre_mappings { mitre_tactic_id mitre_technique_id mitre_subtechnique_id } "
    "vuln { id name short_name aliases category description impact base_score base_severity cisa_kev "
    "known_ransomware_campaign_use has_exploit one_click_verify impact_categories "
    "mitigations { description } references { name url } } }")
WEAKNESSES_PROOF_Q = WEAKNESSES_VULN_Q.replace(
    "references { name url } } }", "references { name url } } "
    "proofs { uuid created_at proof_type collected_at annotation proven_entity_labels } }")
_WEAKNESS_QUERIES = (WEAKNESSES_PROOF_Q, WEAKNESSES_VULN_Q, WEAKNESSES_FULL_Q, WEAKNESSES_Q)


class NodeZeroAdapter(PenTestAdapter):
    provider = "nodezero"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tokens = CachedToken(self._fetch_token)

    def _api(self) -> str:
        region = (self.config.get("region") or "us").strip().lower()
        if region not in _REGIONS:
            raise ValueError(f"Unknown NodeZero region {region!r}")
        return _REGIONS[region]

    def _fetch_token(self):
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("NodeZero API key missing")
        resp = requests.post(f"{self._api()}/v1/auth", json={"key": key},
                             verify=self.verify_ssl, timeout=TEST_TIMEOUT)
        return ok(VENDOR, resp, "API-key exchange").json().get("token"), 3000

    def _gql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        for force in (False, True):
            resp = requests.post(f"{self._api()}/v1/graphql", json={"query": query, "variables": variables},
                                 headers={"Authorization": f"Bearer {self._tokens.get(force=force)}"},
                                 verify=self.verify_ssl, timeout=FETCH_TIMEOUT)
            if resp.status_code != 401:
                break
        body = ok(VENDOR, resp, "GraphQL query").json() or {}
        if body.get("errors"):
            raise RuntimeError(f"NodeZero GraphQL error: {str(body['errors'][0].get('message'))[:200]}")
        return body.get("data") or {}

    def _weaknesses(self, variables: Dict[str, Any]) -> Dict[str, Any]:
        tier = getattr(self, "_weakness_tier", 0)
        while tier < len(_WEAKNESS_QUERIES) - 1:
            try:
                return self._gql(_WEAKNESS_QUERIES[tier], variables)
            except RuntimeError as exc:
                if "GraphQL error" not in str(exc):
                    raise
                tier = self._weakness_tier = tier + 1  # an older NodeZero: a smaller selection from now on
                note_read(self, "weakness fields", f"not read: {('proofs', 'vuln / MITRE mappings', 'newer scalars')[tier - 1]}"
                                                   f" (this NodeZero rejects them: {str(exc)[:150]})")
        return self._gql(_WEAKNESS_QUERIES[-1], variables)

    def _pentests(self, size: int, page: int = 1) -> List[Dict[str, Any]]:
        data = self._gql(PENTESTS_Q, {"page": {"page_num": page, "page_size": size}})
        return (data.get("pentests_page") or {}).get("pentests") or []

    def _all_pentests(self):
        page = 1
        while True:
            ops = self._pentests(_PAGE, page)
            yield from ops
            if len(ops) < _PAGE:
                return
            page += 1

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: {"pentests_visible": len(self._pentests(1))})

    def fetch_exploits(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[ExploitConfirmation]:
        since = aware(since)
        self.open_scope = None
        out: List[ExploitConfirmation] = []
        ops = [op for op in self._all_pentests()  # skip running ones and those pulled by an earlier sync
               if op.get("completed_at") and not (since and parse_ts(op["completed_at"]) < since)]
        reached: set = set()  # hosts a newer op already speaks for
        for op in sorted(ops, key=lambda o: parse_ts(o["completed_at"]), reverse=True):
            hosts: set = set()
            page = 0
            while True:
                page += 1
                data = self._weaknesses({"op": {"op_id": op["op_id"]},
                                         "page": {"page_num": page, "page_size": _PAGE}})
                rows = (data.get("weaknesses_page") or {}).get("weaknesses") or []
                for w in rows:
                    if w.get("ip") in reached:
                        continue
                    hosts.add(w.get("ip"))
                    if w.get("has_proof"):
                        out.append(_to_confirmation(w, op))
                        if len(out) >= limit:
                            return out
                if len(rows) < _PAGE:
                    break
            reached |= hosts
        # shortcut: a host the newest op reached with nothing proven keeps its older count; needs the op's host list
        self.open_scope = "target"  # each host's rows are its whole open set
        return out


def _to_confirmation(w: Dict[str, Any], op: Dict[str, Any]) -> ExploitConfirmation:
    return ExploitConfirmation(
        source_id=str(w.get("uuid")),
        timestamp=parse_ts(w.get("created_at") or op.get("completed_at")),
        cve_ids=cves_in(w.get("vuln_id"), w.get("vuln_aliases") or []),
        target_ip=w.get("ip"),
        exploit_name=w.get("vuln_name") or w.get("vuln_id"),
        payload=f"NodeZero pentest {op.get('name') or op.get('op_id')}",
        raw={"weakness": w, "op_id": op.get("op_id")},
        severity=finding_severity(w.get("severity")),  # INFO .. CRITICAL
        finding=_finding(w),
    )


def _finding(w: Dict[str, Any]) -> Dict[str, Any]:
    """A weakness + its Vuln and proofs -> the register's columns (NodeZero publishes no CVSS vector / CWE)."""
    v = w.get("vuln") or {}
    desc = "\n\n".join(str(x) for x in (v.get("description"), f"Impact: {v['impact']}" if v.get("impact") else None,
                                         w.get("context_score_description")) if x)
    fixes = [m.get("description") for m in v.get("mitigations") or [] if isinstance(m, dict) and m.get("description")]
    refs = [r.get("url") for r in v.get("references") or [] if isinstance(r, dict) and r.get("url")]
    proofs = [f"{p.get('proof_type')}: {p.get('annotation') or ''}".strip(": ") for p in w.get("proofs") or []
              if isinstance(p, dict)]
    return finding_of(title=w.get("vuln_name") or v.get("name"), description=desc[:4000] or None,
                      recommendation="\n".join([*fixes, *(f"Reference: {r}" for r in refs)])[:4000] or None,
                      kev=bool(w.get("vuln_cisa_kev") or v.get("cisa_kev")),
                      evidence="\n".join(proofs)[:4000] or (f"Proven on {w.get('ip')}" if w.get("has_proof") else None))


META = ProviderMeta(
    provider="nodezero",
    label="Horizon3.ai NodeZero",
    category="pentest",
    description="Pull weaknesses NodeZero proved exploitable in its autonomous pentests. Proven "
                "exploits boost the linked vulnerabilities' composite priority.",
    auth_method="api_key",
    fields=[
        ProviderField(key="region", label="Region", kind="select", required=True, is_credential=False,
                      options=[{"value": "us", "label": "US (horizon3ai.com)"},
                               {"value": "eu", "label": "EU (horizon3ai.eu)"}]),
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="NodeZero portal → User → API keys."),
    ],
    adapter_cls=NodeZeroAdapter,
    docs_url="https://docs.horizon3.ai/api/",
)
