"""Run the API lane for one catalogued API: spec review, own checks, ZAP, nuclei, Schemathesis, CATS, ffuf,
the GraphQL tools and (test environment only) Hadrian, in the web scan image (sub-lane "api"), findings into the Vulnerability Register. Uses the pen-test engine's container runner and ingest
(_lane_container_run / _dedup_findings / _write_rows) and its scan-job table, but NOT _run_scan_job: that
path also runs the web lane's primary scanner and nmap/nuclei host sweep, which are neither read-only nor
rate-limited. The spec and ZAP plan go to a host folder mounted at /work (no size limit, never argv)."""
from __future__ import annotations

import json
import logging
import os
import re
from urllib.parse import quote
import shutil
import tempfile
import time
from datetime import datetime

import yaml
from sqlalchemy.orm import Session, sessionmaker

from grc.crypto import decrypt_secret
from grc.models import ITAsset, PentestScanJob, Vulnerability
from grc.modules.pentest import api_scan_tools as tools
from grc.modules.pentest import api_scan_tools_extra as extra

from .service import BURST_DEFAULT, CatalogueError, add_host_arg, get_api, pin_base_url, pinned
from .spec_parser import graphql_read_only_cut, params_of, read_only_cut
from .test_users import scan_users

logger = logging.getLogger(__name__)
LANE, SUBTYPE = "web", "api"
# the engine's reaper fails a job still running after SCAN_WALLCLOCK_CEILING_MIN (45): stay under it
SCAN_BUDGET_S = 40 * 60
MIN_TOOL_S = 60
BURST_MARGIN = 2    # production API, rate-limit check on: the burst stays within the API's calls/second + this
# depth: which tools run and which own checks (container/ava_api_checks.py). Write calls only at "super",
# which needs a test-environment API (scheduling.depth_refusal); every other depth is read-only everywhere.
_BASIC = ("spectral", "zap", "nuclei")
_MEDIUM = _BASIC + ("schemathesis", "cats", "ffuf", "graphw00f", "graphql-cop", "checks")
DEPTH_TOOLS = {"basic": _BASIC, "medium": _MEDIUM, "deep": _MEDIUM, "super": _MEDIUM + ("hadrian", "clairvoyance")}
DEPTH_CHECKS = {"basic": [], "medium": ["jwt", "old_version"],
                "deep": ["jwt", "old_version", "id_swap", "function_level", "rate_limit"]}
DEPTH_CHECKS["super"] = DEPTH_CHECKS["deep"]
_CONTAINER_DIR = os.path.join(os.path.dirname(__file__), "container")
_CONTAINER_SCRIPTS = ("ava_api_checks.py", "ava_secret_files.py", "ava_cats_summary.py")
_TEXT_FIELDS = ("title", "evidence", "description", "affected_url", "recommendation", "affected_component")


def _script(name: str) -> str:
    with open(os.path.join(_CONTAINER_DIR, name), encoding="utf-8") as fh:
        return fh.read()


# Ends a login (the scan's own token too): never called by the own checks, even on a test-environment super run.
_ENDS_LOGIN = re.compile(r"(?i)log[-_ ]?out|sign[-_ ]?out|revoke")


def _get_ops(doc: dict) -> list:
    """[{path, params}] of the GET operations the own checks may call (no logout / sign-out / revoke)."""
    ops = []
    for p, item in (doc.get("paths") or {}).items():
        op = item.get("get") if isinstance(item, dict) else None
        if op is None or _ENDS_LOGIN.search(p) or (isinstance(op, dict) and _ENDS_LOGIN.search(
                f"{op.get('summary') or ''} {op.get('operationId') or ''}")):
            continue
        ops.append({"path": p, "params": re.findall(r"\{([^}/]+)\}", p)})
    return ops[:300]


def depth_of(job) -> str:
    """The depth a job was queued at (find_tool "api-lane:<depth>"); medium for older jobs."""
    d = (job.find_tool or "").partition(":")[2]
    return d if d in DEPTH_TOOLS else "medium"


def build_scan_inputs(asset, spec, users=(), depth: str = "medium") -> tuple[dict, dict, dict | None]:
    """(context for api_scan_tools.bind, {filename: content} for /work, cred for _cred_env or None).
    users: [(public test-user dict, token)] from test_users.scan_users; each token becomes AVA_API_TOKEN_U<n>."""
    p = asset.platform_properties or {}
    base = p["base_url"]
    test_env = bool(p.get("test_environment")) and depth == "super"     # write calls allowed in this run
    token = decrypt_secret(spec.auth_secret_encrypted) if spec.auth_secret_encrypted else None
    kind = "graphql" if spec.spec_format == "graphql" else "openapi"
    tu = [{"role": u["role"], "level": u["role_level"], "label": u.get("label"), "env": f"AVA_API_TOKEN_U{i}"}
          for i, (u, _) in enumerate(users, 1)]
    user_tokens = [t for _, t in users]
    ctx = {"base_url": base, "kind": kind, "test_environment": test_env, "rps": p.get("rate_limit_rps"),
           "has_token": bool(token), "auth_header": spec.auth_header or "Authorization",
           "auth_scheme": spec.auth_scheme or "bearer", "secrets": ([token] if token else []) + user_tokens,
           "users": tu, "depth": depth, "notes": [], "test_api": bool(p.get("test_environment"))}
    if depth in ("deep", "super") and len(tu) < 2:
        ctx["notes"].append("ID swap and role checks skipped: add at least two test users to this API.")
    if depth == "super" and len({u["role"] for u in tu}) < 2:
        ctx["notes"].append("Hadrian skipped: it needs test users in at least two roles.")
    checks = list(DEPTH_CHECKS[depth])
    if "rate_limit" in checks and not test_env and not p.get("rate_limit_check"):
        checks.remove("rate_limit")
        ctx["notes"].append("Rate-limit check not run: it is off for this API (turn it on in the API settings).")
    if kind == "graphql" and "graphw00f" in DEPTH_TOOLS[depth] and not p.get("test_environment"):
        ctx["notes"].append("Not run on a read-only API: graphw00f (its engine fingerprint sends a "
                            "subscription request).")
    if kind == "graphql":
        sdl, left_out = (spec.document, []) if test_env else graphql_read_only_cut(spec.document)
        files = {"schema.graphql": sdl}
        if left_out:
            ctx["notes"].append("Not called on this read-only run (its name or an action argument says it may "
                                "change data): " + ", ".join(left_out[:10]) + ("" if len(left_out) <= 10 else
                                                                               f" and {len(left_out) - 10} more"))
    else:
        original = json.loads(spec.document)
        doc = tools.scan_document(original, base, test_environment=test_env)
        ctx["known_paths"] = list(original.get("paths") or {})      # ffuf: what the spec documents
        left_out = [] if test_env else read_only_cut(original)[1]
        if left_out:
            ctx["notes"].append("Not called on this read-only run (its name or an action parameter says it may "
                                "change data): " + ", ".join(left_out[:10]) + ("" if len(left_out) <= 10 else
                                                                               f" and {len(left_out) - 10} more"))
        name, prefix = tools._auth_parts(ctx)
        files = {"spec.json": json.dumps(doc), tools.ST_HOOKS_MODULE + ".py": tools.SCHEMATHESIS_HOOKS,
                 os.path.basename(extra.ORIG_SPEC_FILE): spec.document,     # static review only, never sent
                 "checks.json": json.dumps({
                     "base_url": base, "rps": tools.clamp_rps(p.get("rate_limit_rps")), "auth_header": name,
                     "auth_prefix": prefix, "main_env": tools.TOKEN_ENV if token else None, "users": tu,
                     "get_ops": _get_ops(doc), "burst": p.get("rate_burst") or BURST_DEFAULT,
                     "burst_cap": None if test_env else tools.clamp_rps(p.get("rate_limit_rps")) + BURST_MARGIN,
                     "checks": checks})}
        files.update({n: _script(n) for n in _CONTAINER_SCRIPTS})
        if test_env and len({u["role"] for u in tu}) >= 2:
            files.update(extra.hadrian_files(doc, tu, spec.auth_header or "Authorization",
                                             spec.auth_scheme or "bearer"))
    files["zap-plan.yaml"] = yaml.safe_dump(tools.zap_plan(ctx), sort_keys=False)
    cred = {"type": "api-token", "token": token, "user_tokens": user_tokens} if (token or user_tokens) else None
    return ctx, files, cred


def _logins(token, users):
    """(label, value) of each saved login a scan uses; the label is what JWT evidence and the job note show."""
    if token:
        yield "the API login", token
    for u, t in users:
        yield f"test user '{u.get('label') or u['role']}'", t


def _login_get(url: str, headers: dict, query: str | None = None, pin=None) -> tuple:
    """One GET (or, given a GraphQL read query, one POST of it), no redirects, 6 s, to the scan's pinned
    address: (HTTP status, body text), or (None, "") when the API did not answer."""
    import httpx
    url, extra, ext = pinned(url, pin)
    headers = {**headers, **extra}
    try:
        with httpx.Client(timeout=6.0, follow_redirects=False, verify=False) as c:  # noqa: S501 — internal CAs
            r = (c.post(url, headers=headers, json={"query": query}, extensions=ext) if query
                 else c.get(url, headers=headers, extensions=ext))
            return r.status_code, r.text[:20000]
    except Exception:  # noqa: BLE001 — unreachable / TLS / timeout: the login is not proven
        return None, ""


def _secured(req) -> bool:
    """An OpenAPI security requirement list that demands a credential ([] and [{}] do not)."""
    return isinstance(req, list) and any(isinstance(r, dict) and r for r in req)


_READ_HINT = re.compile(r"(?i)\b(me|profile|accounts?|list|status|health)\b")


def _login_path(doc: dict) -> str | None:
    """The GET the login check calls: only from the read-only cut (never /logout, /session/revoke, ?action=...,
    which would end the scan's own login), no path or required parameter; a GET the spec marks as secured
    first, then one that reads like a read (me, profile, accounts, list, status, health). None if none is left."""
    picks = []
    for i, (path, item) in enumerate(read_only_cut(doc)[0].items()):
        op = item.get("get")
        if not isinstance(op, dict) or "{" in path:
            continue
        if any(p.get("required") for p in params_of(doc, item, op)):
            continue
        secured = _secured(op["security"] if "security" in op else doc.get("security"))
        readish = _READ_HINT.search(f"{path} {op.get('summary') or ''} {op.get('operationId') or ''}")
        picks.append((not secured, not readish, i, path))
    return min(picks)[3] if picks else None


_GQL_ME = re.compile(r"^\s*(me|viewer|whoami|current_?user|my[A-Z_]\w*|profile)\s*(\(([^)]*)\))?\s*:\s*([\w\[\]!]+)",
                     re.I | re.M)
_GQL_SCALARS = {"String", "Int", "Float", "Boolean", "ID"}


def _graphql_login_query(sdl: str) -> tuple:
    """(query, field) for a query that only makes sense with a login (me / viewer / currentUser / my...) and
    needs no argument, else ("{__typename}", None)."""
    body = re.search(r"\btype\s+Query\b[^{]*\{([^}]*)\}", sdl or "", re.S)
    for m in _GQL_ME.finditer(body.group(1) if body else ""):
        if "!" in (m.group(3) or ""):
            continue
        name, typ = m.group(1), m.group(4).strip("[]!")
        return ("{%s}" % name if typ in _GQL_SCALARS else "{%s{__typename}}" % name), name
    return "{__typename}", None


def _field_empty(body: str, field) -> bool:
    try:
        return (json.loads(body).get("data") or {}).get(field) is None
    except (ValueError, AttributeError):
        return True


def _why_not(status, body: str, field) -> str | None:
    """None when the call got through (2xx and, on GraphQL, the queried field came back), else why not."""
    if status is None:
        return "no answer"
    if not 200 <= status < 300:
        return f"HTTP {status}"
    return "no data" if field and _field_empty(body, field) else None


LOGIN_UNPROVEN = "Login could not be proven (no secured read-only path): nothing was closed as fixed."
LOGIN_GQL_GET = "Login could not be checked (GraphQL GET not allowed): nothing was closed as fixed."


def login_check(ctx: dict, files: dict, token, users) -> str | None:
    """Before a scan may close findings as fixed: None when every saved login is proven, else the job note
    (nothing is closed). Each login must get a 2xx from a read-only GET (_login_path) or, on GraphQL, a
    login-only query (me / viewer / ...; else {__typename}) whose field comes back. Then the same call once
    WITHOUT a login must be refused (401/403, or the field empty), else the path is public and proves nothing -
    the spec's word alone is not trusted. GraphQL is sent as GET ?query=; a server that refuses GET (400/405)
    is re-asked as a POST of the same read query on a test-environment API only."""
    logins = list(_logins(token, users))
    if not logins:
        return None
    base, query = ctx["base_url"].rstrip("/"), None
    if ctx.get("kind") == "graphql":
        query, field = _graphql_login_query(files.get("schema.graphql") or "")
        url = base + "?query=" + quote(query)
    else:
        field, path = None, _login_path(json.loads(files.get("spec.json") or "{}"))
        if path is None:
            return LOGIN_UNPROVEN
        url = base + path
    name, prefix = tools._auth_parts(ctx)
    post = None

    def send(t):
        return _login_get(url, {name: prefix + t} if t else {}, post, ctx.get("pin"))

    first = send(logins[0][1])
    if query and first[0] in (400, 405):
        if not ctx.get("test_api"):
            return LOGIN_GQL_GET
        url, post = base, query
        first = send(logins[0][1])
    answers = [(logins[0][0], first)] + [(label, send(t)) for label, t in logins[1:]]
    failed = [f"{label}: {why}" for label, (st, body) in answers if (why := _why_not(st, body, field))]
    if failed:
        return f"Login check failed ({', '.join(failed)}): nothing was closed as fixed."
    status, body = send(None)
    refused = status in (401, 403) or (field and _why_not(status, body, field) == "no data")
    return None if refused else LOGIN_UNPROVEN


def jwt_rows(ctx: dict, token: str | None, users, asset_id) -> list:
    """Offline review of every saved login that is a JWT (no traffic). Medium depth and up."""
    if ctx.get("depth", "medium") == "basic":
        return []
    base = ctx["base_url"]
    pairs = list(_logins(token, users))
    ctx["jwt_reviewed"] = [label for label, t in pairs if extra.jwt_parts(t)]   # JWT findings may close per label
    return [r for label, t in pairs for r in extra.jwt_offline_rows(t, label, asset_id, tools.host_of(base), base)]


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")     # C0 controls except \t \n \r


def clean_text(value):
    """A tool's text as the database takes it: no NUL / C0 control characters (PostgreSQL refuses NUL in a
    string; CATS echoes fuzzed paths like /users/v1/name1\\u0000). Non-strings pass through."""
    return _CONTROL.sub("", value) if isinstance(value, str) else value


def clean_deep(value):
    """clean_text through dicts, lists and tuples: an outside source's whole payload (spec, code read, traffic,
    connector record) before any of it is stored."""
    if isinstance(value, dict):
        return {clean_text(k): clean_deep(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(clean_deep(v) for v in value)
    return clean_text(value)


def scrub_rows(rows: list, secrets: list) -> list:
    """Last pass before storing, for every tool's rows: no login value or auth header in any stored text, and
    no NUL / control character in any text field."""
    for r in rows:
        f = r.get("fields") or {}
        for k in _TEXT_FIELDS:
            if f.get(k):
                f[k] = tools.redact(f[k], secrets)
        for k in ("title", "affected_url", "affected_component"):
            if r.get(k):
                r[k] = tools.redact(r[k], secrets)
        for d in (f, r):
            for k, v in d.items():
                if isinstance(v, str):
                    d[k] = clean_text(v)
        if isinstance(r.get("vid"), str):
            r["vid"] = clean_text(r["vid"])
    return rows


def start_api_scan(db: Session, tid: int, asset_id: int, depth: str = "medium") -> dict:
    """Queue one API and start it now if a slot is free (scheduling.dispatch)."""
    from . import scheduling
    asset, spec = get_api(db, tid, asset_id)
    if asset is None or spec is None:
        raise CatalogueError("This asset is not an API in the catalogue (upload its spec first).")
    r = scheduling.enqueue(db, tid, [asset.id], depth)
    if r["refused"]:
        reason = r["refused"][0]["reason"]
        if reason != "already queued or running":
            raise CatalogueError(reason)
        busy = db.query(PentestScanJob.id).filter(PentestScanJob.asset_id == asset.id,
                                                  PentestScanJob.status.in_(("queued", "running"))).first()
        return {"job_id": busy[0] if busy else None, "status": "running" if busy else "queued",
                "already_running": True}
    engine = db.get_bind()
    started = scheduling.dispatch(engine, tid, scheduling.thread_start(engine))
    db.expire_all()
    job_id = (db.get(ITAsset, asset.id).platform_properties or {}).get("last_scan_job_id")
    return {"job_id": job_id if job_id in started else None, "status": "running" if job_id in started else "queued"}


# how a tool's presence in the scan image is checked (default: its name on PATH)
TOOL_PROBE = {"zap": "command -v zaproxy", "checks": "command -v python3",
              "nuclei": f"command -v nuclei && [ -d {tools._NUCLEI_DAST} ]",
              "graphql-cop": "[ -f /opt/graphql-cop/graphql-cop.py ]"}
TOOL_MISSING = "AVA-TOOL-NOT-IN-IMAGE"
STOPPED_RC = (124, 137)     # stopped by its time limit / the memory cap: not a full run
DEPTH_ORDER = ("basic", "medium", "deep", "super")


def scan_stamp(job_id: int, depth: str, write_mode: bool) -> str:
    """Stored in last_seen_scan_id on every finding this scan writes or re-sees: which scan, depth and mode."""
    return f"api-{job_id}:{depth}:{'rw' if write_mode else 'ro'}"


def close_unseen(db, job, ctx: dict, depth: str, since) -> int:
    """Rescan reconcile for one API: close (as the web Rescan does, same status/audit fields) the open
    findings on THIS API that a tool which ran cleanly this time did not see again, when they were last seen
    at the same or a lower depth in the same read-only/write mode. Findings with no API scan stamp (older
    rows), from other tools, other lanes or entered by hand are never touched."""
    from sqlalchemy import and_, or_
    from grc.modules.pentest import service as svc
    mode = "rw" if ctx.get("test_environment") else "ro"
    stamps = or_(*[Vulnerability.last_seen_scan_id.like(f"api-%:{d}:{mode}")
                   for d in DEPTH_ORDER[:DEPTH_ORDER.index(depth) + 1]])

    def close(sources, only):
        return svc._close_fixed_agent_findings(db, job.tenant_id, job.asset_id, since,
                                               _src_filter=and_(Vulnerability.source.in_(sources), stamps, only),
                                               _closed_by="SCAN_VERIFIED", _basis="scan_rescan_not_detected",
                                               _ran=sources)
    n = 0
    sources = [f"ai-pentest:api-{t}" for t in ctx.get("clean") or []]
    if sources:
        n += close(sources, True)
    reviewed = ctx.get("jwt_reviewed") or []    # a JWT finding closes only when its own login was reviewed
    if reviewed:
        n += close(["ai-pentest:api-jwt"], or_(*[Vulnerability.evidence.startswith(f"{label}: ", autoescape=True)
                                                 for label in reviewed]))
    return n


def _probed(name: str, argv: list) -> list:
    """The tool's sh -c script, first saying TOOL_MISSING (and nothing else) when the tool is not in the image."""
    probe = TOOL_PROBE.get(name, f"command -v {name}")
    return argv[:-1] + [f"if ! {{ {probe}; }} >/dev/null 2>&1; then echo {TOOL_MISSING}; exit 0; fi; {argv[-1]}"]


def _run_tools(db, job, ctx: dict, cred, run, workdir: str, asset_id) -> list:
    """Each tool in its own container. Tools with nothing to do here (wrong API kind, test environment only)
    are not started; once the time budget is spent the rest are listed in ctx["not_run"]."""
    base, rows, ctx["not_run"], ctx["missing"], ctx["failed"] = ctx["base_url"], [], [], [], []
    ctx["clean"] = []           # tools that ran to the end this time
    deadline = time.monotonic() + SCAN_BUDGET_S
    with tools.bind(ctx):
        allowed = DEPTH_TOOLS[ctx.get("depth", "medium")]
        todo = [(t, t["argv"](base, base)) for t in tools.API_SCAN_TOOLS if t["name"] in allowed]
        todo = [(t, argv) for t, argv in todo if argv != extra.NOOP]
        for i, (spec_tool, argv) in enumerate(todo):
            left = int(deadline - time.monotonic())
            if left < MIN_TOOL_S:
                ctx["not_run"] = [t["name"] for t, _ in todo[i:]]
                break
            job.stage = f"api-{spec_tool['name']}"
            db.commit()     # no connection held while the tool runs
            kw = {"cred": cred} if cred else {}
            if ctx.get("pin"):          # the address checked at scan start: a later DNS answer cannot move the tool
                kw["add_hosts"] = (add_host_arg(ctx["pin"]),)
            res = run(LANE, _probed(spec_tool["name"], argv), timeout=min(int(spec_tool["timeout"]), left),
                      phase="scan", subtype=SUBTYPE, workdir=workdir, **kw)
            out = (res.get("stdout") or "").strip()
            if out == TOOL_MISSING:
                ctx["missing"].append(spec_tool["name"])
            elif out:
                if not res.get("error") and res.get("rc") not in STOPPED_RC:
                    ctx["clean"].append(spec_tool["name"])
                rows += tools.parse_tool(spec_tool["name"], out, base, asset_id, base)
            elif res.get("error"):
                err = tools.redact(res["error"], ctx["secrets"])[:160]
                logger.warning("api-scan job %s: %s gave no output (%s)", job.id, spec_tool["name"], err)
                ctx["failed"].append(f"{spec_tool['name']} ({err[:80]})")
            job.progress = 10 + int(80 * (i + 1) / len(todo))
            db.commit()
    return rows


def run_api_scan(engine, job_id: int, *, container_run=None, start_next=None) -> None:
    """Background worker (own session). container_run is injectable for tests; start_next(job_id), when
    given, starts the next queued API scan of this tenant once this one ends (scheduling.dispatch)."""
    from grc.modules.pentest import service as svc
    run = container_run or svc._lane_container_run
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    workdir, tid, claimed = None, None, 0
    svc._scan_watch_start()
    try:
        job = db.get(PentestScanJob, job_id)
        if job is None:
            return
        tid = job.tenant_id
        # claim atomically: a job the reaper already failed (or another worker took) never comes back to life
        claimed = db.query(PentestScanJob).filter(PentestScanJob.id == job_id, PentestScanJob.status == "queued") \
            .update({"status": "running", "started_at": datetime.utcnow(), "stage": "api-scan", "progress": 5},
                    synchronize_session=False)
        db.commit()
        if not claimed:
            logger.info("api-scan job %s: no longer queued, not run", job_id)
            return      # the finally block still starts the next queued scan
        db.refresh(job)
        asset, spec = get_api(db, job.tenant_id, job.asset_id)
        if asset is None or spec is None:
            raise CatalogueError("the API or its spec was removed")
        _, pin = pin_base_url((asset.platform_properties or {}).get("base_url") or "")   # again now, then pinned
        users = scan_users(db, asset.id)
        ctx, files, cred = build_scan_inputs(asset, spec, users, depth_of(job))
        ctx["pin"] = pin
        token = cred and cred.get("token")
        login_note = login_check(ctx, files, token, users)    # before the tools run
        workdir = tempfile.mkdtemp(prefix="ava-api-")
        for name, content in files.items():
            with open(os.path.join(workdir, name), "w", encoding="utf-8") as fh:
                fh.write(content)
        rows = jwt_rows(ctx, cred and cred.get("token"), users, asset.id)
        rows += _run_tools(db, job, ctx, cred, run, workdir, asset.id)
        rows = scrub_rows(rows, ctx["secrets"])
        stamp = scan_stamp(job.id, depth_of(job), ctx["test_environment"])
        for r in rows:
            r["fields"]["last_seen_scan_id"] = stamp
        count = svc._write_rows(db, job.tenant_id, asset.id, svc._dedup_findings(rows)) if rows else 0
        status, note = svc._scan_gap_verdict(count)
        if status != "failed" and not login_note:      # again after the tools: a login can end mid-scan
            after = login_check(ctx, files, token, users)
            if after:
                why = re.search(r"\((.*)\): nothing", after)
                login_note = (f"Login stopped working during the scan ({why.group(1) if why else after}): "
                              "nothing was closed as fixed.")
        if status != "failed" and login_note:
            ctx["notes"].append(login_note)
        elif status != "failed":    # nothing ran: "not seen again" proves nothing
            closed = close_unseen(db, job, ctx, depth_of(job), job.started_at)
            if closed:
                logger.info("api-scan job %s: closed %d finding(s) not seen again", job.id, closed)
        cut = ctx.get("not_run") or []
        notes = [note] if note else []
        notes += ctx["notes"] + ([f"Not run (scan time limit): {', '.join(cut)}."] if cut else [])
        if ctx.get("missing"):      # an old scan image: say so instead of silently running fewer tools
            notes.append(f"Tool not in the scan image (rebuild it with the API tools): {', '.join(ctx['missing'])}.")
        if ctx.get("failed"):
            notes.append(f"Tool did not run: {'; '.join(ctx['failed'])}.")
        note = clean_text(" ".join(notes)) or None
        job.status, job.findings_count, job.error = status or "done", count, note
        job.stage, job.progress, job.finished_at = "done", 100, datetime.utcnow()
        db.commit()
    except Exception as e:  # noqa: BLE001 — a failed scan is recorded on the job, never raised out of the thread
        db.rollback()
        logger.warning("api-scan job %s failed: %s", job_id, str(e)[:200])
        job = db.get(PentestScanJob, job_id)
        if job is not None:
            job.status, job.finished_at = "failed", datetime.utcnow()
            job.error = clean_text(f"API scan failed: {str(e)[:300]}")
            db.commit()
    finally:
        svc._scan_watch_stop()
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        db.close()
        if claimed:     # only a job this run took: one the reaper / another worker owns is left alone
            from .scheduling import release
            try:        # whatever went wrong above: never a job left running or a stale queue mark
                release(engine, job_id)
            except Exception as e:  # noqa: BLE001
                logger.warning("api-scan job %s: releasing its queue mark failed: %s", job_id, str(e)[:200])
        if start_next and tid is not None:
            from .scheduling import dispatch
            try:
                dispatch(engine, tid, start_next)
            except Exception as e:  # noqa: BLE001 — the queue is retried on the next scan / schedule tick
                logger.warning("api-scan job %s: starting the next queued scan failed: %s", job_id, str(e)[:200])
