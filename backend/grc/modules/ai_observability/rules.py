"""Governance rules over AI telemetry (plan §8.27 O5): was the activity ALLOWED?

  model_allowlist  medium  a model call to a model not on the tenant's allow-list ('*' wildcards)
  risky_tool       high    a shell / file-write tool ran on a host that is production, in PCI scope or internet facing
  data_leak        high    a real secret (key, token, password literal) or card / IBAN / CNIC / SSN in a prompt, reply or
                           tool argument (leaks.py; masking stays wider); each value once per session; no text kept
  budget           medium  a source spent more than its monthly budget (the source's own, else the rule's)
  unscanned        low     texts past a batch's scan budget were neither scanned nor kept (once per source per day)
  ai_service       medium  a PC talked to an AI service not on the approved list (network watch, net_usage.py; one
                           per host and service per day; an empty approved list means the rule is off)

Every hit is a grc_ai_obs_rule_hits row (names and counts only: the evidence dataset), at most one per (rule,
source, subject, turn) and 200 per batch. A hit on a source with a linked host (auto from the key's allowed hosts,
or confirmed by an administrator) also raises a finding through the pentest writer, like the AI inventory's
findings: source "otel:ai", on the AI item's tracked child when there is one, else the host. A hit on a source
whose host is only suggested is stored as unconfirmed (risky_tool judges the suggested host) and gets its finding
when a host is linked (sweep): a risky_tool hit only on the host it was judged on. A hit the sweep can never write
(its host is gone, or it was judged on another host) is retired so it leaves the sweep's batch. Unlisted models share one finding per source ("unlisted model", the names in
its evidence), closed automatically once every one of them is allowed; the other findings are past events that
analysts close in the Vulnerabilities register.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from . import keys as K
from .models import AiObsRuleHit, AiObsSession, AiObsSource, AiObsTurn

logger = logging.getLogger(__name__)

RULES = {
    "model_allowlist": ("medium", "OTEL_MODEL", "AI model outside the allow-list"),
    "risky_tool": ("high", "OTEL_RISKY_TOOL", "AI agent ran a risky tool on a sensitive host"),
    "data_leak": ("high", "OTEL_DATA_LEAK", "Secret or personal data sent through an AI tool"),
    "budget": ("medium", "OTEL_BUDGET", "AI tool over its monthly budget"),
    "unscanned": ("low", "OTEL_UNSCANNED", "Some AI content was not scanned (budget)"),
    "ai_service": ("medium", "OTEL_AI_SERVICE", "AI service outside the approved list"),
}
_FIX = {
    "model_allowlist": "Point the tool at an approved model, or add the model to the allow-list in AI Observability > "
                       "Rules after it has been reviewed.",
    "risky_tool": "Confirm the change was intended. Limit the agent's shell and file-write tools on production, PCI and "
                  "internet-facing hosts (deny them in the tool's permission settings or require confirmation per call).",
    "data_leak": "Rotate any exposed secret. Remind the user not to paste credentials or personal data into AI tools, "
                 "and route the tool through the AI gateway so the guardrails redact it before it leaves.",
    "budget": "Review the source's sessions in AI Observability, raise the budget if the spend is expected, or limit "
              "the tool's use.",
    "unscanned": "Send smaller export batches (the exporter's batch size or timeout), so every prompt and reply fits the "
                 "per-batch scan budget and is checked for secrets and personal data.",
    "ai_service": "Confirm whether the service is allowed. If it is, add it to the approved AI services in AI Observability > "
                  "Rules; if not, tell the user and block the service at the web proxy or firewall.",
}
MAX_HITS = 200                    # per batch
MODEL_BUCKET = "unlisted model"
SWEEP_BATCH = 1000
UNCONFIRMED_NOTE = " (host not confirmed yet)"
LEAKS_KEPT = 2000                 # value digests kept per session for the data-leak rule


def month_start(now: Optional[datetime] = None) -> datetime:
    return (now or datetime.utcnow()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def sensitive_host(host) -> List[str]:
    """Why the host is sensitive: production, PCI scope, internet facing (empty = not sensitive)."""
    if host is None:
        return []
    why = []
    if str(getattr(host, "environment", "") or "").lower() in ("production", "prod"):
        why.append("production")
    scope = [str(s).upper() for s in (getattr(host, "compliance_scope", None) or []) if s]
    if getattr(host, "cde_environment", False) or getattr(host, "pci_dss", None) or any("PCI" in s for s in scope) \
            or str(getattr(host, "regulated_data_type", "") or "").lower() == "pci":
        why.append("PCI scope")
    if getattr(host, "internet_facing", False) or getattr(host, "is_internet_facing", False):
        why.append("internet facing")
    return why


def risky(tool: Optional[str], patterns: List[str]) -> bool:
    t = (tool or "").lower()
    return bool(t) and any(fnmatchcase(t, p.lower()) for p in patterns)


def month_usd(src: AiObsSource) -> float:
    """The source's spend this month: its model calls' cost, else its cost metrics (kept at ingest)."""
    if src.month != month_start().strftime("%Y-%m"):
        return 0.0
    return float(src.month_span_usd or 0.0) or float(src.month_metric_usd or 0.0)


class Hits:
    def __init__(self, db: Session, tenant_id: int, max_hits: Optional[int] = MAX_HITS):
        self.db, self.tid, self.max = db, tenant_id, max_hits
        self.rows: List[Tuple[AiObsRuleHit, AiObsSource]] = []
        self.seen: set = set()
        self.dropped = 0

    def add(self, rule: str, src: AiObsSource, subject: str, detail: str, turn: Optional[AiObsTurn] = None,
            span_id: Optional[str] = None, unconfirmed: bool = False, judged_host_id: Optional[int] = None) -> None:
        key = (rule, src.id, subject[:200], turn.id if turn else None)
        if key in self.seen:
            return
        if turn is not None and turn.id is not None and self.db.query(AiObsRuleHit.id).filter(
                AiObsRuleHit.tenant_id == self.tid, AiObsRuleHit.rule == rule, AiObsRuleHit.source_id == src.id,
                AiObsRuleHit.turn_id == turn.id, AiObsRuleHit.subject == subject[:200],
                AiObsRuleHit.superseded.is_(False)).first() is not None:
            self.seen.add(key)                       # already recorded by an earlier send of the same lines
            return
        if self.max is not None and len(self.rows) >= self.max:
            self.dropped += 1
            return
        self.seen.add(key)
        h = AiObsRuleHit(tenant_id=self.tid, rule=rule, severity=RULES[rule][0], source_id=src.id,
                         session_id=turn.session_id if turn else None, turn_id=turn.id if turn else None, span_id=span_id,
                         host_asset_id=src.host_asset_id, host_unconfirmed=unconfirmed, judged_host_id=judged_host_id,
                         ai_item_ref=src.ai_item_ref,
                         subject=subject[:200], detail=detail[:500], created_at=datetime.utcnow())
        self.db.add(h)
        if turn is not None:
            turn.rule_hits = (turn.rule_hits or 0) + 1
        self.rows.append((h, src))


def evaluate(db: Session, batch, max_hits: Optional[int] = MAX_HITS) -> Hits:
    """Run the tenant's rules over the batch's new spans and the budgets of its sources. Never commits."""
    from grc.models import ITAsset
    rules = batch.cfg["rules"]
    hits = Hits(db, batch.tid, max_hits)
    by_id = {s.id: s for s in batch.sources.values()}
    host_ids = {s.host_asset_id or s.suggested_host_id for s in by_id.values()} - {None}
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == batch.tid, ITAsset.id.in_(host_ids or [-1]))}
    allow = rules["model_allowlist"]
    tools = rules["risky_tools"]
    seen: Dict[int, Any] = {}
    for sp, turn, leak in batch.new_spans:
        src = by_id.get(turn.source_id)
        if src is None:
            continue
        if allow["enabled"] and allow["models"] and sp.kind == "chat" and sp.model \
                and not K.model_allowed(sp.model, allow["models"]):
            hits.add("model_allowlist", src, sp.model, f"Model {sp.model} is not on the allow-list.", turn, sp.span_id)
        if tools["enabled"] and sp.kind == "execute_tool" and risky(sp.tool_name, tools["tools"]):
            unconfirmed = src.host_asset_id is None
            judged = src.host_asset_id or src.suggested_host_id
            why = sensitive_host(hosts.get(judged))
            if why:
                hits.add("risky_tool", src, sp.tool_name, f"Tool {sp.tool_name} ran on a {', '.join(why)} host"
                         f"{UNCONFIRMED_NOTE if unconfirmed else ''} "
                         f"({'failed' if sp.status == 'error' else 'completed'}).", turn, sp.span_id, unconfirmed, judged)
        new = _new_leaks(db, turn, leak.get("found") or {}, seen) if rules["data_leak"]["enabled"] else {}
        if new:
            sec = Counter(k for c, k in new.values() if c == "secret")
            pii = Counter(k for c, k in new.values() if c == "pii")
            what = [f"{sum(sec.values())} secret(s){_names(sec)}" if sec else "",
                    f"{sum(pii.values())} personal-data item(s){_names(pii)}" if pii else ""]
            subject = "secret" if sec else "personal data"
            where = f"the {sp.name}" if sp.kind == "text" else f"the {sp.kind} step {sp.name}"
            hits.add("data_leak", src, subject, f"{' and '.join(w for w in what if w)} in {where} (masked; the text is not "
                     f"kept by this rule).", turn, sp.span_id)
    unscanned(db, batch, hits, by_id)
    return hits


def _names(kinds: Counter) -> str:
    """": CNIC x2, IBAN" from the kinds found (empty when none were named)."""
    return ": " + ", ".join(f"{k} x{n}" if n > 1 else k for k, n in sorted(kinds.items())) if kinds else ""


def _new_leaks(db: Session, turn: AiObsTurn, found: Dict[str, Tuple[str, str]], seen: Dict[int, Any]
               ) -> Dict[str, Tuple[str, str]]:
    """The leaks of found (leaks.py: {value digest: (class, kind)}) not seen before in the turn's session: the same
    secret pasted again in one chat counts once. The digests seen are kept on the session (activity.leaks_seen)."""
    if not found:
        return {}
    sid = turn.session_id
    s = db.get(AiObsSession, sid) if sid else None
    if sid not in seen:
        seen[sid] = (s, set(((s.activity or {}).get("leaks_seen") or []) if s is not None else []))
    s, known = seen[sid]
    new = {d: v for d, v in found.items() if d not in known}
    if new and s is not None:
        known.update(new)
        # shortcut: past LEAKS_KEPT distinct values in one chat an arbitrary few are forgotten (and could count again)
        s.activity = {**(s.activity or {}), "leaks_seen": sorted(known)[-LEAKS_KEPT:]}
    return new


def unscanned(db: Session, batch, hits: Hits, by_id: Dict[int, AiObsSource]) -> None:
    """Once per source per day: some of its texts were past the batch's scan budget (counted on the source too)."""
    since = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    for sid, n in batch.unscanned.items():
        src = by_id.get(sid)
        if src is None or (db.query(AiObsRuleHit.id).filter(AiObsRuleHit.tenant_id == batch.tid, AiObsRuleHit.source_id == sid,
                                                              AiObsRuleHit.rule == "unscanned",
                                                              AiObsRuleHit.created_at >= since).first()):
            continue
        hits.add("unscanned", src, "scan budget", f"{n} text(s) in one export batch were past its scan budget: not "
                 "checked for secrets or personal data and not kept.", unconfirmed=src.host_asset_id is None)


def budgets(db: Session, batch, hits: Hits) -> None:
    """Once per source per month, when its month-to-date spend (kept at ingest) reaches its budget."""
    rule = batch.cfg["rules"]["budget"]
    since = month_start()
    month = since.strftime("%Y-%m")
    for src in batch.sources.values():
        limit = src.budget_usd or (rule["usd_per_month"] if rule["enabled"] else None)
        usd = month_usd(src)
        if not limit or usd < limit:
            continue
        done = (db.query(AiObsRuleHit.id).filter(AiObsRuleHit.tenant_id == batch.tid, AiObsRuleHit.source_id == src.id,
                                                  AiObsRuleHit.rule == "budget", AiObsRuleHit.created_at >= since).first())
        if not done:
            hits.add("budget", src, month, f"Spent ${usd:,.2f} in {month} against a budget of ${limit:,.2f}.")


# ─── findings ────────────────────────────────────────────────────────────────

def _label(src: AiObsSource) -> str:
    return src.agent_name or src.service_name


def _subject(h: AiObsRuleHit) -> str:
    return MODEL_BUCKET if h.rule == "model_allowlist" else h.subject


def write_findings(db: Session, tenant_id: int, hits: Hits) -> int:
    """One finding per (rule, source, subject) on the AI item / host, via the pentest writer; unlisted models share
    one. Only hits whose source host is linked (not merely suggested). Commits."""
    from grc.models import ITAsset
    from grc.modules.ai_inventory.findings import _row
    from grc.modules.ai_inventory.service import tracked_children
    from grc.modules.pentest import service as _pt
    host_ids = {src.host_asset_id for h, src in hits.rows if src.host_asset_id and not h.host_unconfirmed}
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id.in_(host_ids or [-1]))}
    groups: Dict[Tuple[int, int, str, str], List[AiObsRuleHit]] = {}
    srcs: Dict[int, AiObsSource] = {}
    for h, src in hits.rows:
        if h.host_unconfirmed or src.host_asset_id not in hosts:
            continue
        srcs[src.id] = src
        groups.setdefault((src.host_asset_id, src.id, h.rule, _subject(h)), []).append(h)
    by_target: Dict[int, Dict[str, Dict[str, Any]]] = {}
    kids_cache: Dict[Tuple[int, str], int] = {}
    for (host_id, sid, rule, subject), group in groups.items():
        host, src = hosts[host_id], srcs[sid]
        sev, definition, title = RULES[rule]
        host_label = host.host_name or host.ip_address or host.name or f"asset-{host.id}"
        key = src.catalogue_key or f"otel-{src.id}"
        item = {"key": f"{key}|{subject}", "name": _label(src), "version": src.service_version}
        h = group[-1]
        detail = h.detail
        if rule == "model_allowlist":
            seen = (db.query(AiObsRuleHit.subject).filter(AiObsRuleHit.tenant_id == tenant_id, AiObsRuleHit.source_id == sid,
                                                           AiObsRuleHit.rule == rule).distinct().limit(50))
            names = sorted({g.subject for g in group} | {s for (s,) in seen})
            detail = f"Model(s) not on the allow-list: {', '.join(names[:20])}{' and more' if len(names) > 20 else ''}."
        evidence = (f"{_label(src)} on {host_label}: {detail} Seen by AI Observability (telemetry source {src.id}"
                    f"{f', session {h.session_id}, turn {h.turn_id}' if h.turn_id else ''}).")
        row = _row(host.id, host_label, item, "otel", definition, sev, f"{title}: {subject} ({_label(src)})"[:500],
                   evidence, _FIX[rule])
        target = host.id
        if src.catalogue_key:
            ck = (host.id, src.catalogue_key)
            if ck not in kids_cache:
                kids = tracked_children(db, host, {src.catalogue_key})
                kids_cache[ck] = kids[src.catalogue_key].id if src.catalogue_key in kids else host.id
            target = kids_cache[ck]
        by_target.setdefault(target, {})[row["vid"]] = row
        for g in group:
            g.vuln_id, g.host_asset_id = row["vid"], host.id
    db.commit()
    written = 0
    for target, rows in by_target.items():
        written += _pt._write_rows(db, tenant_id, target, _pt._dedup_findings(list(rows.values())))
    return written


def _writable(h: AiObsRuleHit, host) -> bool:
    """Whether the stored hit may raise its finding on the source's linked host."""
    if host is None:
        return False                                  # the host asset is gone
    if h.rule != "risky_tool":
        return True
    if h.judged_host_id is not None:
        return h.judged_host_id == host.id            # judged on another (suggested) host: never moved to this one
    return bool(sensitive_host(host))                 # stored before the judged host was kept: judge the linked one


def sweep(db: Session, tenant_id: int, source_id: Optional[int] = None) -> int:
    """Findings for hits stored without one whose source host is now linked (auto or confirmed: never a stale link
    without trust). Hits that can never be written are retired; a confirmation (source_id) retries that source's
    retired hits. Commits. Returns findings written."""
    from grc.models import ITAsset
    H, S = AiObsRuleHit, AiObsSource
    q = (db.query(H, S).join(S, S.id == H.source_id)
         .filter(H.tenant_id == tenant_id, H.vuln_id.is_(None), H.superseded.is_(False), S.host_asset_id.isnot(None),
                 S.host_link.isnot(None)))
    q = q.filter(S.id == source_id) if source_id is not None else q.filter(H.retired.is_(False))
    rows = q.order_by(H.id).limit(SWEEP_BATCH).all()
    if not rows:
        return 0
    hosts = {a.id: a for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                                        ITAsset.id.in_(list({s.host_asset_id for _, s in rows})))}
    hits = Hits(db, tenant_id)
    for h, src in rows:
        h.retired = not _writable(h, hosts.get(src.host_asset_id))
        if h.retired:
            continue
        if h.host_unconfirmed:
            h.detail = (h.detail or "").replace(UNCONFIRMED_NOTE, "")
        h.host_unconfirmed = False
        h.host_asset_id = src.host_asset_id
        hits.rows.append((h, src))
    return write_findings(db, tenant_id, hits)

def close_allowed_models(db: Session, tenant_id: int, rule: Dict[str, Any]) -> int:
    """Close the open 'unlisted model' findings whose models are all allowed now (or the rule is off). Commits."""
    from grc.modules.ai_inventory.findings import close_stale_ai_findings
    H = AiObsRuleHit
    by_vid: Dict[str, Tuple[int, set]] = {}
    for vid, host_id, model in (db.query(H.vuln_id, H.host_asset_id, H.subject)
                                .filter(H.tenant_id == tenant_id, H.rule == "model_allowlist", H.vuln_id.isnot(None))):
        by_vid.setdefault(vid, (host_id, set()))[1].add(model)
    off = not (rule["enabled"] and rule["models"])
    closed = 0
    for vid, (host_id, models) in by_vid.items():
        if host_id and (off or all(K.model_allowed(m, rule["models"]) for m in models)):
            closed += close_stale_ai_findings(db, tenant_id, host_id, set(), sources=("otel:ai",), only={vid},
                                              patterns=[vid])
    return closed
