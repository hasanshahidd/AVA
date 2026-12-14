"""AI tools across the estate (one row per catalogue key) with the decision and a suggested one.

The suggestion is rules-based and deterministic, from what CAIVA already scans: where the tool's data goes (local
model vs a vendor's cloud), whether its API is open on the network, MCP tools with shell / file access, whether the
vendor is in the catalogue, how many PCs and people use it, sensitive-data rule hits in its chats, and what kind of
tool it is (browser extension, SDK in code). Risk points add up:
    0 -> Approve · 1-4 -> Approve with conditions (the conditions are suggested too) · 5 or more -> Reject.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from .catalogue import entry, mcp_is_shell
from .repo_scan import NOT_SDK_CATEGORIES

REJECT_AT = 5
_PLURAL = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"  # noqa: E731


def recommend(t: Dict[str, Any]) -> Dict[str, Any]:
    """t: key, name, category, provider, deployment, known, hosts, users, exposed_hosts, shell_hosts, rule_hits,
    sdk. Returns {suggested, points, reasons (2-4 plain sentences), conditions (for approve with conditions)}."""
    risks: List[tuple] = []          # (points, reason, condition or None)
    fine: List[str] = []
    who = t.get("provider") if t.get("provider") not in (None, "", "various") else "the vendor"   # "various": a catalogue entry for many vendors
    if not t.get("known"):
        risks.append((3, "Not a vendor CAIVA knows: nobody has checked where its data goes.", None))
    if t.get("exposed_hosts"):
        risks.append((3, f"Its AI API is open to the network on {_PLURAL(t['exposed_hosts'], 'PC')}; local AI APIs "
                         f"have no login, so anyone who reaches the port can use it.", "Bind it to 127.0.0.1 only"))
    if t.get("shell_hosts"):
        risks.append((2, f"It has MCP tools with shell or file access on {_PLURAL(t['shell_hosts'], 'PC')}: the AI "
                         f"can run commands and read files.", "No shell or file-system MCP servers"))
    if t.get("rule_hits"):
        risks.append((2, f"{_PLURAL(t['rule_hits'], 'sensitive-data rule hit')} (passwords, personal data, secrets) "
                         f"in its chats.", "No customer or confidential data in prompts"))
    dep = t.get("deployment")
    if dep == "cloud":
        risks.append((1, f"Prompts and anything pasted go to {who}'s cloud.", "No customer or confidential data in prompts"))
    elif dep == "hybrid":
        risks.append((1, f"Can send prompts to {who}'s cloud as well as run on the PC.", "No customer or confidential data in prompts"))
    elif dep == "local":
        fine.append("Runs on the PC: prompts stay on the machine.")
    if t.get("category") == "browser_extension":
        risks.append((1, "A browser extension: it can read the pages people open.", "Not on pages with customer data"))
    if t.get("sdk"):
        risks.append((1, "An AI SDK in code: the application sends its data to the AI.", "Only approved data flows in the code"))
    if t.get("known") and not risks:
        fine.append(f"A known vendor ({who}) with nothing risky seen.")
    points = sum(p for p, _, _ in risks)
    suggested = "rejected" if points >= REJECT_AT else "approved_with_conditions" if points else "approved"
    usage = f"Used on {_PLURAL(t.get('hosts') or 0, 'PC')} by {_PLURAL(t.get('users') or 0, 'person')}." \
        if t.get("users") else f"Used on {_PLURAL(t.get('hosts') or 0, 'PC')}."
    reasons = [r for _, r, _ in sorted(risks, key=lambda x: -x[0])] + fine
    reasons = reasons[:3] + [usage]
    conditions = list(dict.fromkeys(c for _, _, c in risks if c)) if suggested == "approved_with_conditions" else []
    return {"suggested": suggested, "points": points, "reasons": reasons, "conditions": "; ".join(conditions) or None}


def _rule_hits(db, tenant_id: int) -> Dict[str, int]:
    """Sensitive-data rule hits per catalogue key, from AI Observability's sessions. {} when unreadable."""
    try:
        from sqlalchemy import func
        from ..ai_observability.models import AiObsSession, AiObsSource
        with db.begin_nested():
            q = (db.query(AiObsSource.catalogue_key, func.sum(AiObsSession.rule_hits))
                 .join(AiObsSession, AiObsSession.source_id == AiObsSource.id)
                 .filter(AiObsSource.tenant_id == tenant_id, AiObsSource.catalogue_key.isnot(None))
                 .group_by(AiObsSource.catalogue_key).all())
        return {k: int(n or 0) for k, n in q}
    except Exception:  # noqa: BLE001 — the tool list must show without AI Observability
        logging.getLogger(__name__).warning("AI tools: rule hits not read", exc_info=True)
        return {}


def tools(db, tenant_id: int, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per tool someone decides on (`rows` = the host AI rows): its estate decision, the PCs with their own
    decision (exceptions), usage and the suggestion."""
    from .approval import approval_for, approval_map
    amap = approval_map(db, tenant_id)
    hits = _rule_hits(db, tenant_id)
    by_key: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        # an AI library in code, or installed on a PC (the asset's AI tab lists those too, owner 2026-12-14)
        sdk = r.get("category") not in NOT_SDK_CATEGORIES and (
            "repo" in (r.get("sources") or []) or str(r.get("category") or "").endswith("_library"))
        if r.get("status") == "removed" or not (r.get("needs_approval") or sdk):
            continue
        by_key.setdefault(r["key"], []).append({**r, "_sdk": sdk})
    out = []
    for key, rs in by_key.items():
        e = entry(key)
        users = {u for r in rs for u in r.get("users") or []}
        t = {"key": key, "name": rs[0].get("name") or (e or {}).get("name") or key, "category": rs[0].get("category"),
             "category_label": rs[0].get("category_label"), "provider": (e or {}).get("provider"),
             "deployment": (e or {}).get("deployment"), "known": e is not None,
             "hosts": len({r["host_asset_id"] for r in rs}), "users": len(users),
             "exposed_hosts": len({r["host_asset_id"] for r in rs if r.get("exposed")}),
             "shell_hosts": len({r["host_asset_id"] for r in rs if any(mcp_is_shell(m) for m in r.get("mcp_servers") or [])}),
             "rule_hits": hits.get(key, 0), "sdk": any(r["_sdk"] for r in rs)}
        names = {r["host_asset_id"]: r.get("host_name") for r in rs}
        exceptions = [{"host_asset_id": a, "host_name": names.get(a) or f"asset #{a}", "status": row.status,
                       "conditions": row.conditions}
                      for (k, a), row in amap.items() if k == key and a is not None and row.status != "unreviewed"]
        out.append({**t, "decision": approval_for(db, tenant_id, key, None, _map=amap), "exceptions": exceptions,
                    "host_list": [{"host_asset_id": a, "host_name": n} for a, n in sorted(names.items(), key=lambda x: str(x[1]))],
                    "recommendation": recommend(t)})
    order = {"rejected": 0, "approved_with_conditions": 1, "approved": 2}
    out.sort(key=lambda t: (t["decision"]["status"] != "unreviewed", order[t["recommendation"]["suggested"]], -t["hosts"], t["name"].lower()))
    return out
