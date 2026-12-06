"""Health alerts (PerformanceMonitor / Cicada style): one message when a login gets worse and one when it
recovers, on every channel configured in provider_config["db_health"]["notify"]:
  {"emails": ["dba@corp"],                       workspace SMTP (Help Desk > Settings > Email)
   "slack": "https://hooks.slack.com/...",        Slack incoming webhook
   "teams": "https://<org>.webhook.office.com/..", Microsoft Teams incoming webhook / workflow URL
   "webhook": "https://hooks.example/...",        generic JSON POST
   "in_app_user_ids": [12, 15],                   CAIVA bell notifications
   "on": "crit" | "warn"}
Outbound URLs must be public https (netguard), are re-checked at send time and never follow redirects.
"""
from __future__ import annotations

import http.client
import json
import logging
import re
import ssl
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)
_RANK = {"ok": 0, "n_a": 0, "error": 1, "warn": 2, "crit": 3}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):   # a redirect could point at http:// or an internal address
        return None


_NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def transition(prev_status: Optional[str], status: str, on: str = "crit") -> Optional[str]:
    """'alert' when the login crosses into the alert level or gets worse inside it, 'recovered' when
    it drops back below the alert level, else None (no repeat alerts while nothing changes)."""
    if status == "error" or prev_status == "error":
        return None                       # could not evaluate: neither "worse" nor "recovered"
    floor = _RANK.get(on, 3)
    before, now = _RANK.get(prev_status or "ok", 0), _RANK.get(status, 0)
    if now >= floor and now > before:
        return "alert"
    if before >= floor > now:
        return "recovered"
    return None


_CONNECT = "_connect"          # pseudo check: the run could not connect at all
_STATUS = "_status"            # pseudo check: a run without per-check results


def _bad(run, floor: int) -> Dict[str, Any]:
    """{check key: row} of every check at or above the alert level (a failed connect counts as one)."""
    if run is None:
        return {}
    if getattr(run, "error", None) and not getattr(run, "results", None):
        return {_CONNECT: {"key": _CONNECT, "label": "Connection", "status": "crit"}} if floor <= _RANK["crit"] else {}
    rows = getattr(run, "results", None) or []
    if not rows:     # no per-check detail (e.g. a mounted standby): the login's own status stands in
        st = getattr(run, "status", None) or "ok"
        return {_STATUS: {"key": _STATUS, "label": "Status", "status": st}} if _RANK.get(st, 0) >= floor else {}
    return {r["key"]: r for r in rows if _RANK.get(r.get("status"), 0) >= floor}


def check_transition(prev, run, on: str = "crit") -> Tuple[Optional[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Per check, not per login (PerformanceMonitor style): 'alert' when any check newly reaches the alert
    level or gets worse inside it, even if the login was already critical because of another check;
    'recovered' when an alerting check is evaluated again below the level. A check that could not be
    evaluated this time (error / lost grant / missing) is neither new nor recovered.
    Returns (kind, newly bad rows, recovered rows)."""
    floor = _RANK.get(on, 3)
    before, now = _bad(prev, floor), _bad(run, floor)
    new = [r for k, r in now.items() if k not in before or _RANK[r["status"]] > _RANK.get(before[k].get("status"), 0)]
    rows = {r["key"]: r for r in (getattr(run, "results", None) or [])}
    connected = not (getattr(run, "error", None) and not getattr(run, "results", None))
    cleared = []
    for k, r in before.items():
        if k in now:
            continue
        cur = rows.get(k)
        if k in (_CONNECT, _STATUS) and connected and run is not None                 and _RANK.get(getattr(run, "status", "ok"), 0) < floor and getattr(run, "status", "") != "error":
            cleared.append(r)
        elif cur is not None and cur.get("status") in ("ok", "warn", "crit") and not (cur.get("detail") or {}).get("denied"):
            cleared.append(cur)                     # evaluated and below the alert level
    if new:
        return "alert", new, cleared
    return ("recovered" if cleared else None), new, cleared


def _labels(rows: List[Dict[str, Any]]) -> str:
    names = [r.get("label") or r.get("key") for r in rows]
    return ", ".join(names[:3]) + (f" +{len(names) - 3} more" if len(names) > 3 else "")


def message(conn, run, kind: str, new: Optional[List[Dict[str, Any]]] = None,
            cleared: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    bad = [r for r in run.results or [] if r.get("status") in ("crit", "warn")]
    lines = [f"- {r['label']}: {r['status'].upper()} ({r.get('value')} {r.get('unit', '')})" for r in bad]
    if run.error:
        lines.insert(0, f"- {run.error}")
    if kind == "alert" and new:
        head = f"{_labels(new)} became {max((r['status'] for r in new), key=lambda s: _RANK.get(s, 0)).upper()}"
    elif kind == "recovered" and cleared and bad:
        head = f"{_labels(cleared)} back to normal (still {run.status.upper()})"
    else:
        head = "recovered" if kind == "recovered" else f"is {run.status.upper()}"
    subject = f"[CAIVA] {conn.connection_name}: {head}"
    body = f"{conn.connection_name} ({conn.integration_type}, {conn.console_url}) {head}.\n\n" + (
        "\n".join(lines) if lines else "All checks are healthy.") + "\n\nOpen CAIVA > IT Asset > DB & Device Health for details."
    return {"subject": subject, "body": body, "event": kind, "connection_id": conn.id, "connection": conn.connection_name,
            "status": run.status, "run_id": run.id, "checks": [{"key": r["key"], "status": r["status"], "value": r.get("value")} for r in bad]}


class _Pinned(http.client.HTTPSConnection):
    """HTTPS to an already-checked IP, with the original host name for SNI, certificate check and Host."""

    def __init__(self, host: str, ips, port: int):
        super().__init__(host, port, timeout=5, context=ssl.create_default_context())
        self._ips = ips

    def connect(self):
        from .netguard import connect_any
        sock = connect_any(self._ips, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _post(url: str, payload: Dict[str, Any]) -> None:
    from urllib.parse import urlparse
    from .netguard import check_host
    u = urlparse(url)
    ips = check_host(u.hostname or "", allow_private=False)       # re-checked at send time, then pinned (DNS rebinding)
    conn = _Pinned(u.hostname, ips, u.port or 443)
    try:   # http.client never follows redirects
        conn.request("POST", (u.path or "/") + (f"?{u.query}" if u.query else ""), body=json.dumps(payload).encode(),
                     headers={"Content-Type": "application/json", "User-Agent": "CAIVA-db-health"})
        status = conn.getresponse().status
    finally:
        conn.close()
    if status >= 300:
        raise RuntimeError(f"webhook answered HTTP {status}")


def mask_url(url: Optional[str]) -> Optional[str]:
    """Incoming-webhook URLs are bearer secrets: only the host is ever shown back."""
    from urllib.parse import urlparse
    return f"https://{urlparse(url).hostname}/…" if url else url


def public(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Settings as served to any viewer: webhook URLs masked, action log left out."""
    out = {k: v for k, v in settings.items() if k != "action_log"}
    if isinstance(out.get("notify"), dict):
        out["notify"] = {k: (mask_url(v) if k in _URL_KEYS else v) for k, v in out["notify"].items()}
    return out


def unmask(new: Any, old: Optional[Dict[str, Any]]) -> Any:
    """A masked URL sent back unchanged from the form means "keep the stored one"."""
    if not isinstance(new, dict):
        return new
    old = old or {}
    return {k: (old.get(k) if k in _URL_KEYS and v and v == mask_url(old.get(k)) else v) for k, v in new.items()}


_URL_KEYS = ("slack", "teams", "webhook")


_ICON = {"alert": ":red_circle:", "recovered": ":large_green_circle:"}


def _slack(msg: Dict[str, Any]) -> Dict[str, Any]:
    return {"text": f"{_ICON.get(msg['event'], '')} *{msg['subject']}*", "blocks": [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{_ICON.get(msg['event'], '')} *{msg['subject']}*"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": msg["body"][:2900]}}]}


def _teams(msg: Dict[str, Any]) -> Dict[str, Any]:
    # Adaptive Card: accepted by Teams incoming webhooks and by Power Automate "post to channel" workflows.
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
        "body": [{"type": "TextBlock", "weight": "Bolder", "size": "Medium", "wrap": True, "text": msg["subject"],
                  "color": "Attention" if msg["event"] == "alert" else "Good"},
                 {"type": "TextBlock", "wrap": True, "text": msg["body"][:4000]}]}}]}


def notify_if_worse(db, conn, run, prev, cfg: Optional[Dict[str, Any]]) -> Optional[str]:
    """Send on every configured channel; returns 'alert' / 'recovered' / None. Never raises."""
    if not cfg or not any(cfg.get(k) for k in ("emails", "webhook", "slack", "teams", "in_app_user_ids")):
        return None
    kind, new, cleared = check_transition(prev, run, cfg.get("on") or "crit")
    if not kind:
        return None
    return deliver(db, conn, run, kind, message(conn, run, kind, new, cleared), cfg)


def deliver(db, conn, run, kind: str, msg: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    """Send `msg` on every configured channel and record it in the alert history. Never raises."""
    sent = []                                     # history: channel, ok, count, scrubbed error only
    if cfg.get("emails"):
        ok, err = False, None
        try:
            import html
            from grc.modules.report_scheduler import mailer
            smtp = mailer.resolve_smtp(db, conn.tenant_id)
            if smtp is None:
                err = "SMTP not configured"
                logger.warning("db health alert for connection %s skipped: SMTP not configured", conn.id)
            else:
                res = mailer.send_with_attachment(smtp, list(cfg["emails"]), msg["subject"], msg["body"],
                                                  "<p>" + html.escape(msg["body"]).replace("\n", "<br>") + "</p>")
                ok = bool((res or {}).get("success"))
                if not ok:
                    err = scrub((res or {}).get("message") or "not sent")
                    logger.warning("db health alert email for connection %s not sent: %s", conn.id, (res or {}).get("message"))
        except Exception as exc:  # noqa: BLE001
            err = scrub(exc)
            logger.exception("db health alert email failed for connection %s", conn.id)
        sent.append({"channel": "email", "ok": ok, "count": len(cfg["emails"]), "error": err})
    for key, payload in (("webhook", msg), ("slack", _slack(msg)), ("teams", _teams(msg))):
        if cfg.get(key):
            ok, err = True, None
            try:
                _post(cfg[key], payload)
            except Exception as exc:  # noqa: BLE001
                ok, err = False, scrub(exc)
                logger.exception("db health alert %s failed for connection %s", key, conn.id)
            sent.append({"channel": key, "ok": ok, "count": 1, "error": err})
    if cfg.get("in_app_user_ids"):
        ok, err, n = True, None, 0
        try:
            from grc.models import GRCUser
            from grc.modules.workflows.actions import bell   # the shared header bell (grc_workflow_notifications)
            from grc.routers.auth_router import get_user_tenants
            for u in db.query(GRCUser).filter(GRCUser.id.in_(list(cfg["in_app_user_ids"]))).all():
                if conn.tenant_id not in get_user_tenants(u, db):      # only people of this workspace
                    continue
                bell(db, conn.tenant_id, u.id, msg["subject"][:300], msg["body"][:2000],
                     "error" if kind == "alert" else "success", f"/db-health?conn={conn.id}")
                n += 1
            db.commit()
        except Exception as exc:  # noqa: BLE001
            ok, err, n = False, scrub(exc), 0
            db.rollback()
            logger.exception("db health in-app alert failed for connection %s", conn.id)
        sent.append({"channel": "in_app", "ok": ok, "count": n, "error": err})
    _history(db, conn, run, kind, msg, sent)
    return kind


_URL_RE = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.I)
_EMAIL_RE = re.compile(r"[^\s<>()\[\]\"',;:]+@[^\s<>()\[\]\"',;:]+")


def scrub(err: Any) -> str:
    """Short error text for the alert history: no URL (webhook secrets) and no email address."""
    s = _EMAIL_RE.sub("<email>", _URL_RE.sub("<url>", str(err or "").strip()))
    return s[:200] or "failed"


def _history(db, conn, run, kind: str, msg: Dict[str, Any], channels) -> None:
    """One DbHealthAlert row per alert / recovery. Never raises (alerting already happened)."""
    if db is None:
        return
    try:
        from grc.models import DbHealthAlert
        labels = {r.get("key"): r.get("label") for r in run.results or []}
        db.add(DbHealthAlert(tenant_id=conn.tenant_id, connection_id=conn.id, connection_name=conn.connection_name,
                             engine=conn.integration_type, event=kind, status=run.status, subject=msg["subject"][:300],
                             checks=[{"key": c["key"], "label": labels.get(c["key"]), "status": c["status"],
                                      "value": c.get("value")} for c in msg["checks"]][:50],
                             channels=channels))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("db health alert history failed for connection %s", conn.id)


def _https(name: str, url: str, hosts: Optional[tuple] = None) -> str:
    from urllib.parse import urlparse
    from .netguard import BlockedAddress, check_host
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise ValueError(f"notify.{name} must be an https:// URL without embedded credentials")
    if hosts and not any(u.hostname == h or u.hostname.endswith("." + h) for h in hosts):
        raise ValueError(f"notify.{name} must be a URL on {', '.join(hosts)}")
    try:
        check_host(u.hostname, allow_private=False)
    except BlockedAddress as exc:
        raise ValueError(f"notify.{name}: {exc}")
    return url


_TEAMS_HOSTS = ("webhook.office.com", "logic.azure.com", "powerplatform.com", "powerautomate.com")


def validate(cfg: Any) -> Dict[str, Any]:
    if not isinstance(cfg, dict):
        raise ValueError("notify must be an object")
    out: Dict[str, Any] = {}
    emails = [str(e).strip() for e in (cfg.get("emails") or []) if str(e).strip()]
    if any("@" not in e or " " in e for e in emails):
        raise ValueError("notify.emails must be email addresses")
    out["emails"] = emails[:20]
    for name, hosts in (("webhook", None), ("slack", ("hooks.slack.com",)), ("teams", _TEAMS_HOSTS)):
        url = str(cfg.get(name) or "").strip()
        out[name] = _https(name, url, hosts) if url else None
    try:
        out["in_app_user_ids"] = sorted({int(x) for x in (cfg.get("in_app_user_ids") or [])})[:50]
    except (TypeError, ValueError):
        raise ValueError("notify.in_app_user_ids must be user ids")
    on = cfg.get("on") or "crit"
    if on not in ("crit", "warn"):
        raise ValueError("notify.on must be 'crit' or 'warn'")
    out["on"] = on
    return out
