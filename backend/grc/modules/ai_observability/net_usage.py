"""AI network watch: which user and program on a PC talked to which AI service (ChatGPT, Claude, Copilot, Gemini, ...),
when and how often. The universal signal for AI apps that keep no history on the PC (web chats, desktop chat apps,
browsers). No content: only the service, the program, its user and minutes.

Collectors (agent >= 1.4.1 once a minute; the agentless scan once per scan) list the PC's open TCP connections with
their process and match each remote address to an AI service by its name: from the PC's DNS cache on Windows
("dns"), else by resolving the services' names ("ip": CDN addresses can be shared with other sites). AI_SERVICES
below is the only list; it is sent to the agent with the AI catalogue and used by the agentless scan.

Stored per host, UTC day, service, user and program (grc_ai_obs_net_usage): first / last seen, minutes seen and the
connections open at those minutes. Each minute counts once (a resent push changes nothing). The rule "AI service
not on the approved list" (rules.py, ai_service) raises at most one hit per host and service per day."""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import AiObsNetUsage, AiObsRuleHit, AiObsSource

logger = logging.getLogger(__name__)

# key -> name and domain suffixes (a name matches its suffix or any sub-domain of it); "resolve": extra host names
# resolved for "ip" matching where a suffix itself has no address. Public vendor domains (sign-in, app, API, files).
AI_SERVICES: Dict[str, Dict[str, Any]] = {
    "openai": {"name": "OpenAI (ChatGPT, API)", "domains": ["chatgpt.com", "openai.com", "oaiusercontent.com", "oaistatic.com"],
               "resolve": ["api.openai.com", "chat.openai.com", "ab.chatgpt.com"]},
    "anthropic": {"name": "Anthropic (Claude, API)", "domains": ["claude.ai", "claude.com", "anthropic.com", "claudeusercontent.com"],
                  "resolve": ["api.anthropic.com", "statsig.anthropic.com"]},
    "microsoft-copilot": {"name": "Microsoft Copilot", "domains": ["copilot.microsoft.com", "copilot.cloud.microsoft", "sydney.bing.com"]},
    "github-copilot": {"name": "GitHub Copilot", "domains": ["githubcopilot.com", "copilot-proxy.githubusercontent.com"],
                       "resolve": ["api.githubcopilot.com", "api.individual.githubcopilot.com", "api.business.githubcopilot.com"]},
    "google-gemini": {"name": "Google Gemini / AI Studio", "domains": ["gemini.google.com", "bard.google.com", "aistudio.google.com",
                                                                        "generativelanguage.googleapis.com", "notebooklm.google.com"]},
    "google-vertex": {"name": "Google Vertex AI", "domains": ["aiplatform.googleapis.com"]},
    "azure-openai": {"name": "Azure OpenAI / AI Foundry", "domains": ["openai.azure.com", "services.ai.azure.com"]},
    "amazon-q": {"name": "Amazon Q / CodeWhisperer", "domains": ["q.us-east-1.amazonaws.com", "codewhisperer.us-east-1.amazonaws.com"]},
    "perplexity": {"name": "Perplexity", "domains": ["perplexity.ai", "pplx.ai"], "resolve": ["www.perplexity.ai", "api.perplexity.ai"]},
    "mistral": {"name": "Mistral AI (Le Chat, API)", "domains": ["mistral.ai"], "resolve": ["chat.mistral.ai", "api.mistral.ai"]},
    "deepseek": {"name": "DeepSeek", "domains": ["deepseek.com"], "resolve": ["chat.deepseek.com", "api.deepseek.com"]},
    "xai": {"name": "xAI Grok", "domains": ["grok.com", "x.ai"], "resolve": ["api.x.ai"]},
    "meta-ai": {"name": "Meta AI", "domains": ["meta.ai"], "resolve": ["www.meta.ai"]},
    "huggingface": {"name": "Hugging Face", "domains": ["huggingface.co", "hf.co", "hf.space"]},
    "cursor": {"name": "Cursor", "domains": ["cursor.sh", "cursor.com"], "resolve": ["api2.cursor.sh", "api3.cursor.sh"]},
    "windsurf": {"name": "Windsurf / Codeium", "domains": ["codeium.com", "windsurf.com"], "resolve": ["server.codeium.com"]},
    "tabnine": {"name": "Tabnine", "domains": ["tabnine.com"]},
    "poe": {"name": "Poe", "domains": ["poe.com"]},
    "character-ai": {"name": "Character.AI", "domains": ["character.ai", "c.ai"], "resolve": ["neo.character.ai"]},
    "groq": {"name": "Groq", "domains": ["groq.com"], "resolve": ["api.groq.com", "console.groq.com"]},
    "together": {"name": "Together AI", "domains": ["together.ai", "together.xyz"], "resolve": ["api.together.xyz"]},
    "openrouter": {"name": "OpenRouter", "domains": ["openrouter.ai"]},
    "cohere": {"name": "Cohere", "domains": ["cohere.com", "cohere.ai"], "resolve": ["api.cohere.com"]},
    "you": {"name": "You.com", "domains": ["you.com"]},
    "pi": {"name": "Pi (Inflection)", "domains": ["pi.ai"]},
    "phind": {"name": "Phind", "domains": ["phind.com"]},
    "qwen": {"name": "Qwen (Alibaba)", "domains": ["qwen.ai", "tongyi.aliyun.com", "dashscope.aliyuncs.com"],
             "resolve": ["chat.qwen.ai"]},
    "kimi": {"name": "Kimi (Moonshot AI)", "domains": ["kimi.com", "kimi.moonshot.cn", "moonshot.ai", "moonshot.cn"]},
    "zhipu": {"name": "Zhipu GLM / Z.ai", "domains": ["z.ai", "chatglm.cn", "bigmodel.cn"], "resolve": ["chat.z.ai"]},
    "manus": {"name": "Manus", "domains": ["manus.im"]},
    "replicate": {"name": "Replicate", "domains": ["replicate.com"], "resolve": ["api.replicate.com"]},
    "fireworks": {"name": "Fireworks AI", "domains": ["fireworks.ai"], "resolve": ["api.fireworks.ai"]},
    "v0": {"name": "Vercel v0", "domains": ["v0.dev", "v0.app"]},
    "lovable": {"name": "Lovable", "domains": ["lovable.dev", "lovable.app"]},
    "bolt": {"name": "Bolt.new", "domains": ["bolt.new"]},
    "midjourney": {"name": "Midjourney", "domains": ["midjourney.com"]},
    "elevenlabs": {"name": "ElevenLabs", "domains": ["elevenlabs.io"], "resolve": ["api.elevenlabs.io"]},
}
ORIGINS = ("agent", "agentless")
MATCHES = ("dns", "ip")
MAX_ROWS = 2000                 # rows per push
MAX_SAMPLES = 1440              # minutes per row per push (a day while the server could not take them)
MAX_SKEW = timedelta(days=2)    # a minute this far in the past or the future is ignored (a wrong PC clock)
SOURCE_NAME = "AI network watch"
PAGE = 500


def service_of(name: str) -> Optional[str]:
    """The AI service whose domain is the name or a parent of it (the longest suffix wins)."""
    n = (name or "").strip().lower().rstrip(".")
    best, best_len = None, 0
    for key, s in AI_SERVICES.items():
        for d in s["domains"]:
            if (n == d or n.endswith("." + d)) and len(d) > best_len:
                best, best_len = key, len(d)
    return best


def resolve_names() -> List[str]:
    """Every name a collector resolves to learn the services' addresses (each domain and the extra hosts)."""
    out: List[str] = []
    for s in AI_SERVICES.values():
        for n in s["domains"] + s.get("resolve", []):
            if n not in out:
                out.append(n)
    return out


def agent_spec() -> Dict[str, Any]:
    """The "net" block of the agent's AI catalogue."""
    return {"services": {k: list(s["domains"]) for k, s in AI_SERVICES.items()}, "resolve": resolve_names()}


def services_view() -> List[Dict[str, str]]:
    return [{"key": k, "name": s["name"]} for k, s in AI_SERVICES.items()]


# ─── storing ─────────────────────────────────────────────────────────────────

def _str(v: Any, n: int) -> str:
    return v.strip()[:n] if isinstance(v, str) else ""


def clean_rows(payload: Any, now: datetime) -> List[Dict[str, Any]]:
    """The push's valid rows: a known service and [minute, connections] samples near now, oldest first."""
    rows = payload.get("rows") if isinstance(payload, dict) else None
    lo, hi = int((now - MAX_SKEW).timestamp() // 60), int((now + MAX_SKEW).timestamp() // 60)
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or r.get("service") not in AI_SERVICES or not isinstance(r.get("samples"), list):
            continue
        samples = {}
        for s in r["samples"][-MAX_SAMPLES:]:
            if (isinstance(s, list) and len(s) == 2 and all(isinstance(x, int) and not isinstance(x, bool) for x in s)
                    and lo <= s[0] <= hi and s[1] >= 0):
                samples[s[0]] = min(s[1], 10_000)
        if not samples:
            continue
        out.append({"service": r["service"], "user": _str(r.get("user"), 128), "process": _str(r.get("process"), 200),
                    "path": _str(r.get("path"), 500) or None, "match": r.get("match") if r.get("match") in MATCHES else "ip",
                    "samples": sorted(samples.items())})
        if len(out) >= MAX_ROWS:
            break
    return out


def _minute_dt(m: int) -> datetime:
    return datetime.fromtimestamp(m * 60, tz=timezone.utc).replace(tzinfo=None)


def store_push(db: Session, tenant_id: int, host, payload: Any, origin: str = "agent") -> Dict[str, Any]:
    """Store one push for `host`, check the approved-services rule, commit; then write findings for new hits."""
    if origin not in ORIGINS:
        raise ValueError("origin")
    now = datetime.utcnow()
    rows = clean_rows(payload, now)
    N = AiObsNetUsage
    cache: Dict[Tuple, AiObsNetUsage] = {}
    minutes = 0
    for r in rows:
        for m, conns in r["samples"]:
            at = _minute_dt(m)
            key = (at.date(), r["service"], r["user"], r["process"])
            row = cache.get(key)
            if row is None:
                row = (db.query(N).filter(N.tenant_id == tenant_id, N.host_asset_id == host.id, N.day == key[0],
                                          N.service == key[1], N.user_name == key[2], N.process == key[3]).first())
                if row is None:
                    row = N(tenant_id=tenant_id, host_asset_id=host.id, day=key[0], service=key[1], user_name=key[2],
                            process=key[3], match="ip", origin=origin, first_seen=at, last_seen=at, minutes=0,
                            connections=0, last_minute=0)
                    db.add(row)
                cache[key] = row
            if m <= (row.last_minute or 0):
                continue                         # already counted (a resent push)
            row.minutes, row.connections, row.last_minute = row.minutes + 1, row.connections + conns, m
            row.first_seen, row.last_seen = min(row.first_seen, at), max(row.last_seen, at)
            row.origin, row.process_path = origin, r["path"] or row.process_path
            if r["match"] == "dns":
                row.match = "dns"
            minutes += 1
    db.flush()
    hits = unapproved(db, tenant_id, host, {r["service"] for r in rows}, rows, origin, now)
    db.commit()
    if hits is not None and hits.rows:
        from . import rules
        try:
            rules.write_findings(db, tenant_id, hits)
        except Exception:  # noqa: BLE001 - the usage is stored; a finding write failure must not lose it
            db.rollback()
            logger.warning("AI network watch: findings not written", exc_info=True)
    return {"rows": len(rows), "minutes": minutes, "rule_hits": len(hits.rows) if hits is not None else 0}


def _source(db: Session, tenant_id: int, host, origin: str, now: datetime) -> AiObsSource:
    """The host's network-watch source: rule hits need one. Made on the first hit; linked to the host at once (the
    agent or the scan's own login is on it)."""
    fp = hashlib.sha256(f"net|{host.id}".encode()).hexdigest()
    src = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint == fp).first()
    if src is None:
        src = AiObsSource(tenant_id=tenant_id, fingerprint=fp, service_name=SOURCE_NAME, host_name=(host.host_name or host.name or None),
                          host_ip=host.ip_address, first_seen=now, last_seen=now, models_seen=[], approval="unreviewed",
                          has_traces=False, host_asset_id=host.id, host_link="confirmed",
                          host_link_by="CAIVA agent (on the host)" if origin == "agent" else "CAIVA agentless scan",
                          host_link_at=now, linked_at=now)
        db.add(src)
        db.flush()
    src.last_seen = now
    return src


def unapproved(db: Session, tenant_id: int, host, services: set, rows: List[Dict[str, Any]], origin: str, now: datetime):
    """Rule ai_service: a service not on the tenant's approved list (an empty list means the rule is off). One hit
    per host and service per day. Never commits."""
    from . import keys as K, rules
    rule = K.settings_of(K.tenant_row(db))["rules"]["ai_service"]
    if not (rule["enabled"] and rule["approved"] and services):
        return None
    bad = sorted(s for s in services if s not in rule["approved"])
    if not bad:
        return None
    src = _source(db, tenant_id, host, origin, now)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hits = rules.Hits(db, tenant_id, None)
    for s in bad:
        name = AI_SERVICES[s]["name"]
        if db.query(AiObsRuleHit.id).filter(AiObsRuleHit.tenant_id == tenant_id, AiObsRuleHit.source_id == src.id,
                                            AiObsRuleHit.rule == "ai_service", AiObsRuleHit.subject == name,
                                            AiObsRuleHit.created_at >= day).first():
            continue
        who = sorted({f"{r['process'] or 'unknown program'}{' (' + r['user'] + ')' if r['user'] else ''}" for r in rows if r["service"] == s})
        hits.add("ai_service", src, name, f"{name} was used from {', '.join(who[:5])}{' and more' if len(who) > 5 else ''}: "
                 f"not on the approved AI services list (seen on the network by the "
                 f"{'agent' if origin == 'agent' else 'agentless scan'}; no content is read).")
    return hits


# ─── read side ───────────────────────────────────────────────────────────────

def usage(db: Session, tenant_id: int, host_id: Optional[int], since: Optional[datetime], until: Optional[datetime]) -> Dict[str, Any]:
    """AI services used over a time range: per service totals and per (host, service, user, program) rows, newest
    first. `has_data`: the host (or tenant) has any network-watch rows at all (else the screen hides the section).
    `watching_since`: the earliest minute kept for the host (or any host), and per host in `watch`: the watch starts
    when the agent is installed and cannot look back, so a range starting earlier holds nothing before it."""
    from grc.models import ITAsset
    from .stats import iso
    now = datetime.utcnow()
    until = min(until or now, now + timedelta(minutes=1))
    since = since or until - timedelta(days=7)
    N = AiObsNetUsage
    base = db.query(N.id).filter(N.tenant_id == tenant_id)
    if host_id is not None:
        base = base.filter(N.host_asset_id == host_id)
    out: Dict[str, Any] = {"range": {"since": iso(since), "until": iso(until)}, "services": [], "rows": [],
                           "total_rows": 0, "has_data": base.first() is not None, "sample_seconds": 60,
                           "watching_since": None, "watch": []}
    if not out["has_data"]:
        return out
    wq = db.query(N.host_asset_id, func.min(N.first_seen)).filter(N.tenant_id == tenant_id)
    if host_id is not None:
        wq = wq.filter(N.host_asset_id == host_id)
    watch = wq.group_by(N.host_asset_id).all()
    cols = (N.host_asset_id, N.service, N.user_name, N.process)
    q = (db.query(*cols, func.min(N.first_seen), func.max(N.last_seen), func.sum(N.minutes), func.sum(N.connections),
                  func.min(N.match), func.min(N.origin), func.max(N.process_path))
         .filter(N.tenant_id == tenant_id, N.last_seen >= since, N.first_seen <= until,
                 N.day >= since.date(), N.day <= until.date()))
    if host_id is not None:
        q = q.filter(N.host_asset_id == host_id)
    rows = q.group_by(*cols).all()
    hosts = {a.id: a for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                                        ITAsset.id.in_(list({r[0] for r in rows} | {w[0] for w in watch}) or [-1]))}

    def name(h):
        a = hosts.get(h)
        return (a.host_name or a.name or a.ip_address) if a is not None else None
    out["watching_since"] = iso(min(w[1] for w in watch))
    out["watch"] = sorted(({"host_id": h, "host_name": name(h), "since": iso(f)} for h, f in watch), key=lambda w: w["since"] or "")
    views = []
    for h, s, u, p, first, last, mins, conns, match, origin, path in rows:
        views.append({"host_id": h, "host_name": name(h),
                      "service": s, "service_name": AI_SERVICES.get(s, {}).get("name", s), "user": u or None,
                      "process": p or None, "process_path": path, "first_seen": iso(first), "last_seen": iso(last),
                      "minutes": int(mins or 0), "connections": int(conns or 0), "match": match, "origin": origin})
    views.sort(key=lambda v: v["last_seen"] or "", reverse=True)
    per: Dict[str, Dict[str, Any]] = {}
    for v in views:
        t = per.setdefault(v["service"], {"key": v["service"], "name": v["service_name"], "minutes": 0, "connections": 0,
                                          "users": set(), "hosts": set(), "programs": set(), "last_seen": v["last_seen"]})
        t["minutes"] += v["minutes"]
        t["connections"] += v["connections"]
        t["users"].add((v["host_id"], v["user"]))
        t["hosts"].add(v["host_id"])
        t["programs"].add(v["process"])
    out["services"] = sorted(({**t, "users": len(t["users"]), "hosts": len(t["hosts"]), "programs": len(t["programs"])}
                              for t in per.values()), key=lambda t: -t["minutes"])
    out["total_rows"] = len(views)
    out["rows"] = views[:PAGE]
    return out


def direct_use(db: Session, tenant_id: int, services: List[str], since: datetime, until: datetime,
               limit: int = PAGE, host_ids: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    """Read only (the AI gateway's "going around the gateway" view, Keys on PCs): one row per (host, service, user,
    program) that reached one of these services in the range, newest first, with the host's name and address.
    host_ids: only these hosts."""
    from grc.models import ITAsset
    N = AiObsNetUsage
    if not services or host_ids == []:
        return []
    cols = (N.host_asset_id, N.service, N.user_name, N.process)
    q = (db.query(*cols, func.min(N.first_seen), func.max(N.last_seen), func.sum(N.minutes), func.sum(N.connections),
                  func.max(N.process_path), func.min(N.origin))
         .filter(N.tenant_id == tenant_id, N.service.in_(services), N.last_seen >= since, N.first_seen <= until,
                 N.day >= since.date(), N.day <= until.date()))
    if host_ids is not None:
        q = q.filter(N.host_asset_id.in_(host_ids))
    rows = q.group_by(*cols).order_by(func.max(N.last_seen).desc()).limit(limit).all()
    hosts = {a.id: a for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                                        ITAsset.id.in_(list({r[0] for r in rows}) or [-1]))}
    out = []
    for h, s, u, p, first, last, mins, conns, path, origin in rows:
        a = hosts.get(h)
        out.append({"host_id": h, "host_name": (a.host_name or a.name or a.ip_address) if a is not None else None,
                    "host_ip": a.ip_address if a is not None else None, "service": s,
                    "service_name": AI_SERVICES.get(s, {}).get("name", s), "user": u or None, "process": p or None,
                    "process_path": path, "first_seen": first, "last_seen": last, "minutes": int(mins or 0),
                    "connections": int(conns or 0), "origin": origin})
    return out


def purge(db: Session, tenant_id: int, cut: datetime) -> int:
    """Rows older than the telemetry retention (retention.purge). Never commits."""
    return db.query(AiObsNetUsage).filter(AiObsNetUsage.tenant_id == tenant_id, AiObsNetUsage.last_seen < cut).delete(
        synchronize_session=False)


def minute_of(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp() // 60)

