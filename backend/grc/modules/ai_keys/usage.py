"""What the provider itself reports about a watched account's organisation: daily tokens, requests and cost, per API
key, project / workspace, model and user. Read with a separate usage (admin) key the bank enters; CAIVA only reads.

Endpoints (checked against the providers' reference, Dec 2026):
- OpenAI (Authorization: Bearer <Admin key>): GET /v1/organization/usage/completions (start_time unix s, bucket_width
  1d, limit <= 31, group_by api_key_id/project_id/model/user_id, page = next_page), GET /v1/organization/costs
  (amount.value in USD, group_by project_id/line_item/api_key_id), GET /v1/organization/projects and
  /v1/organization/projects/{id}/api_keys (redacted_value "sk-abc...def"; paged by after = last_id).
- Anthropic (x-api-key: <Admin API key>, anthropic-version): GET /v1/organizations/usage_report/messages
  (starting_at RFC 3339, group_by[] api_key_id/workspace_id/model), GET /v1/organizations/cost_report (amount is a
  decimal string in CENTS, group_by[] workspace_id/description), GET /v1/organizations/api_keys (partial_key_hint
  "sk-ant-api03-R2D...igAA"; paged by after_id = last_id).
- Azure OpenAI: usage lives in Azure Monitor, which is not connected yet.

A pull replaces the stored days it covers (DAYS back), so a re-run never double-counts. The usage key is never
logged, stored in plain text or answered."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from grc.modules.helpdesk_native.rca.ai import egress

from .models import AiKeyUsageDay

OPENAI = "https://api.openai.com/v1"
ANTHROPIC = "https://api.anthropic.com/v1"
ANTHROPIC_VERSION = "2023-06-01"
DAYS = 30
DAY_LIMIT = 31          # most 1d buckets per page both providers allow
TIMEOUT_S = 30.0
MAX_PAGES = 100
SUPPORTED = ("openai", "anthropic")
AZURE_NOTE = "Usage from Azure Monitor is not connected yet, so CAIVA cannot show what Azure reports for this key."


class UsagePullError(Exception):
    """The pull failed; the message is safe to show (never a key)."""


def _client(timeout: float) -> httpx.Client:
    """Tests swap this for an httpx.MockTransport client."""
    return egress.http_client(timeout, private_ok=False)


def _get(client: httpx.Client, url: str, headers: Dict[str, str], params: Any) -> Dict[str, Any]:
    try:
        r = client.get(url, headers=headers, params=params)
    except httpx.HTTPError as exc:
        raise UsagePullError(f"The provider could not be reached ({type(exc).__name__}).") from None
    if r.status_code in (401, 403):
        raise UsagePullError("The provider refused the usage key: it must be an organisation admin key that may read "
                             "usage (OpenAI \"Admin key\", Anthropic \"Admin API key\").")
    if r.status_code == 429:
        raise UsagePullError("The provider asked CAIVA to slow down; the next pull tries again.")
    if r.status_code >= 400:
        raise UsagePullError(f"The provider answered HTTP {r.status_code}.")
    try:
        body = r.json()
    except ValueError:
        raise UsagePullError("The provider's answer was not JSON.") from None
    if not isinstance(body, dict):
        raise UsagePullError("The provider's answer was not a JSON object.")
    return body


def _buckets(client, url, headers, params: List[Tuple[str, Any]]) -> Iterator[Dict[str, Any]]:
    """Every bucket of a report, following next_page."""
    page = None
    for _ in range(MAX_PAGES):
        body = _get(client, url, headers, params + ([("page", page)] if page else []))
        yield from (b for b in body.get("data") or [] if isinstance(b, dict))
        page = body.get("next_page")
        if not body.get("has_more") or not page:
            return


def _listed(client, url, headers, params: List[Tuple[str, Any]], cursor: str) -> Iterator[Dict[str, Any]]:
    """Every item of a list, following last_id as `cursor`."""
    after = None
    for _ in range(MAX_PAGES):
        body = _get(client, url, headers, params + ([(cursor, after)] if after else []))
        yield from (i for i in body.get("data") or [] if isinstance(i, dict))
        after = body.get("last_id")
        if not body.get("has_more") or not after:
            return


def _int(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _day_unix(ts: Any) -> Optional[date]:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date() if isinstance(ts, (int, float)) else None


def _day_iso(ts: Any) -> Optional[date]:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc).date()
    except ValueError:
        return None


def same_key(hint: Optional[str], shown: Optional[str]) -> bool:
    """Whether a provider's redacted key ("sk-abc...WXYZ") ends like the account key's last 4 characters.
    shortcut: compares only the 3-4 characters the provider shows; two keys ending alike both match (rare)."""
    if not hint or not isinstance(shown, str) or "..." not in shown:
        return False
    tail = shown.rsplit("...", 1)[-1]
    n = min(len(tail), len(hint), 4)
    return n >= 3 and hint[-n:] == tail[-n:]


def _s(v: Any, cap: int) -> Optional[str]:
    return str(v)[:cap] if v not in (None, "") else None


# ─── OpenAI ──────────────────────────────────────────────────────────────────

def _openai(client, key: str, since: datetime, hint: Optional[str]) -> List[Dict[str, Any]]:
    h = {"Authorization": f"Bearer {key}"}
    start = int(since.replace(tzinfo=timezone.utc).timestamp())
    labels: Dict[str, Tuple[str, bool]] = {}
    for p in _listed(client, f"{OPENAI}/organization/projects", h, [("limit", 100)], "after"):
        if not p.get("id"):
            continue
        for k in _listed(client, f"{OPENAI}/organization/projects/{p['id']}/api_keys", h, [("limit", 100)], "after"):
            if k.get("id"):
                shown = k.get("redacted_value")
                labels[k["id"]] = (f"{k.get('name') or 'key'} ({shown or 'hidden'}) in {p.get('name') or p['id']}",
                                   same_key(hint, shown))
    rows: List[Dict[str, Any]] = []
    params = [("start_time", start), ("bucket_width", "1d"), ("limit", DAY_LIMIT)]
    for b in _buckets(client, f"{OPENAI}/organization/usage/completions", h,
                      params + [("group_by", g) for g in ("api_key_id", "project_id", "model", "user_id")]):
        day = _day_unix(b.get("start_time"))
        for r in b.get("results") or []:
            kid = r.get("api_key_id")
            rows.append({"kind": "usage", "day": day, "api_key_id": _s(kid, 120),
                         "api_key_label": _s(labels.get(kid, (None,))[0], 200),
                         "is_account_key": int(labels.get(kid, (None, False))[1]), "project_id": _s(r.get("project_id"), 120),
                         "model": _s(r.get("model"), 160), "user_id": _s(r.get("user_id"), 160),
                         "requests": _int(r.get("num_model_requests")), "input_tokens": _int(r.get("input_tokens")),
                         "output_tokens": _int(r.get("output_tokens")), "cached_tokens": _int(r.get("input_cached_tokens"))})
    for b in _buckets(client, f"{OPENAI}/organization/costs", h,
                      params + [("group_by", g) for g in ("project_id", "line_item", "api_key_id")]):
        day = _day_unix(b.get("start_time"))
        for r in b.get("results") or []:
            amount = r.get("amount") if isinstance(r.get("amount"), dict) else {}
            kid = r.get("api_key_id")
            rows.append({"kind": "cost", "day": day, "api_key_id": _s(kid, 120),
                         "api_key_label": _s(labels.get(kid, (None,))[0], 200),
                         "is_account_key": int(labels.get(kid, (None, False))[1]), "project_id": _s(r.get("project_id"), 120),
                         "line_item": _s(r.get("line_item"), 200), "model": _s(r.get("model"), 160),
                         "cost_usd": float(amount.get("value") or 0)})
    return rows


# ─── Anthropic ───────────────────────────────────────────────────────────────

def _anthropic(client, key: str, since: datetime, hint: Optional[str]) -> List[Dict[str, Any]]:
    h = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    labels: Dict[str, Tuple[str, bool]] = {}
    for k in _listed(client, f"{ANTHROPIC}/organizations/api_keys", h, [("limit", 1000)], "after_id"):
        if k.get("id"):
            shown = k.get("partial_key_hint")
            labels[k["id"]] = (f"{k.get('name') or 'key'} ({shown or 'hidden'})", same_key(hint, shown))
    start = since.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = [("starting_at", start), ("bucket_width", "1d"), ("limit", DAY_LIMIT)]
    rows: List[Dict[str, Any]] = []
    for b in _buckets(client, f"{ANTHROPIC}/organizations/usage_report/messages", h,
                      params + [("group_by[]", g) for g in ("api_key_id", "workspace_id", "model")]):
        day = _day_iso(b.get("starting_at"))
        for r in b.get("results") or []:
            cache = r.get("cache_creation") if isinstance(r.get("cache_creation"), dict) else {}
            written = _int(cache.get("ephemeral_1h_input_tokens")) + _int(cache.get("ephemeral_5m_input_tokens"))
            read = _int(r.get("cache_read_input_tokens"))
            kid = r.get("api_key_id")
            rows.append({"kind": "usage", "day": day, "api_key_id": _s(kid, 120),
                         "api_key_label": _s(labels.get(kid, (None,))[0], 200) if kid else "Console / Workbench",
                         "is_account_key": int(labels.get(kid, (None, False))[1]),
                         "project_id": _s(r.get("workspace_id"), 120) or "default workspace", "model": _s(r.get("model"), 160),
                         "input_tokens": _int(r.get("uncached_input_tokens")) + written + read,
                         "output_tokens": _int(r.get("output_tokens")), "cached_tokens": read})
    for b in _buckets(client, f"{ANTHROPIC}/organizations/cost_report", h,
                      [("starting_at", start), ("bucket_width", "1d"), ("limit", DAY_LIMIT)]
                      + [("group_by[]", g) for g in ("workspace_id", "description")]):
        day = _day_iso(b.get("starting_at"))
        for r in b.get("results") or []:
            try:
                usd = float(r.get("amount") or 0) / 100          # the report gives cents as a decimal string
            except (TypeError, ValueError):
                usd = 0.0
            rows.append({"kind": "cost", "day": day, "project_id": _s(r.get("workspace_id"), 120) or "default workspace",
                         "line_item": _s(r.get("description"), 200), "model": _s(r.get("model"), 160), "cost_usd": usd})
    return rows


PULLERS = {"openai": _openai, "anthropic": _anthropic}


def pull(db: Session, c, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Read the provider's report for one watched account and store its days. Commits. Never raises for the
    provider's answer: the error is kept on the account (usage_error) and returned."""
    from grc.modules.ai_models.models import KeyUnreadable
    now = now or datetime.utcnow()
    since = datetime(now.year, now.month, now.day) - timedelta(days=DAYS - 1)
    if c.provider not in PULLERS:
        return {"ok": False, "message": AZURE_NOTE if c.provider == "azure_openai"
                else "CAIVA cannot read this provider's usage report."}
    try:
        key = c.usage_secret()
        if not key:
            raise UsagePullError("Enter the usage admin key to read what the provider reports.")
        with _client(TIMEOUT_S) as client:
            rows = PULLERS[c.provider](client, key, since, c.api_key_hint)
    except (UsagePullError, KeyUnreadable) as exc:
        c.usage_error = str(exc)[:300]
        db.commit()
        return {"ok": False, "message": c.usage_error}
    (db.query(AiKeyUsageDay).filter(AiKeyUsageDay.connection_id == c.id, AiKeyUsageDay.tenant_id == c.tenant_id,
                                    AiKeyUsageDay.day >= since.date()).delete(synchronize_session=False))
    db.add_all(AiKeyUsageDay(tenant_id=c.tenant_id, connection_id=c.id, **r) for r in rows if r.get("day"))
    c.usage_pulled_at, c.usage_error = now, None
    db.commit()
    return {"ok": True, "message": f"Read {len(rows)} rows from the provider.", "rows": len(rows)}


def pull_all(db: Session, tenant_id: int) -> Dict[str, Any]:
    """Every watched account of a tenant with a usage key (the hourly beat task)."""
    from grc.modules.ai_models.models import AiModelConnection as C
    out = {}
    for c in db.query(C).filter(C.tenant_id == tenant_id, C.watch_usage.is_(True), C.usage_key_enc.isnot(None),
                                C.provider.in_(SUPPORTED)):
        out[c.id] = pull(db, c)["ok"]
    return out
