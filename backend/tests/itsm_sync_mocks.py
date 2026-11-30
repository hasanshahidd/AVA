"""Strict, stateful, offline mocks of eight ticketing tools for the two-way sync tests
(Broadcom / CA SDM uses the real-HTTP tests/ca_sdm_mock.py).

Same idea as ca_sdm_mock: each mock keeps records the way the tool does, speaks the
documented request/response shapes, and is strict where the real API is: wrong or missing
auth -> 401, unknown fields -> 400, references (users, groups) must exist, updates only
through the documented verb. `install(monkeypatch)` swaps requests.request/get/post for the
mock (no network). Test helpers:
  view(rid)               {status, priority, assignee, group, resolution, comments:[(text, public)]}
  ext_set(rid, f, value)  someone changed field f inside the tool (raw tool value)
  ext_comment(rid, text, public)
  writes                  count of write calls, to prove nothing is echoed back
"""
from __future__ import annotations

import base64
import html
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import requests

AGENT, GROUP, SECRET = "agent@acme.io", "Network", "S3CRET-do-not-leak"


class Resp:
    def __init__(self, status: int = 200, body: Any = None, text: Optional[str] = None, headers=None):
        self.status_code, self._body = status, body
        self.text = text if text is not None else (json.dumps(body) if body is not None else "")
        self.headers, self.links, self.ok = headers or {}, {}, status < 400

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Mock:
    base = "https://acme.example.com"
    provider = ""
    credentials: Dict[str, str] = {}
    config: Dict[str, str] = {}
    group_value = GROUP          # how the tool names the Network group in the group map

    def __init__(self):
        self.recs: Dict[str, Dict[str, Any]] = {}
        self.calls: List[Tuple[str, str]] = []
        self.writes = 0
        self.seq = 100

    def install(self, monkeypatch) -> "Mock":
        from grc.modules.connectors import url_guard
        monkeypatch.setattr(url_guard, "_resolve", lambda host, port: ["93.184.216.34"])
        monkeypatch.setattr(requests, "request", lambda m, url, **kw: self._handle(m.upper(), url, kw))
        monkeypatch.setattr(requests, "get", lambda url, **kw: self._handle("GET", url, kw))
        monkeypatch.setattr(requests, "post", lambda url, **kw: self._handle("POST", url, kw))
        from grc.modules.connectors import guarded_http  # adapters send through its pinned session
        monkeypatch.setattr(guarded_http, "_dispatch", lambda _s, m, url, *a, **kw: self._handle(m.upper(), url, kw))
        return self

    def _handle(self, method: str, url: str, kw: dict) -> Resp:
        u = urlparse(url)
        assert f"{u.scheme}://{u.netloc}" == self.base, f"unexpected host {url}"
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        q.update({k: str(v) for k, v in (kw.get("params") or {}).items()})
        self.calls.append((method, unquote(u.path)))
        if method != "GET" and unquote(u.path) not in ("/api/jwt/login", "/auth/token"):  # sign-ins are not writes
            self.writes += 1
        if not self.authed(method, unquote(u.path), kw):
            return Resp(401, {"error": "unauthorised"})
        return self.route(method, unquote(u.path), q, kw)

    def new_id(self) -> str:
        self.seq += 1
        return str(self.seq)

    # subclasses: authed(), route(), view(), ext_set(), ext_comment()


# ── ServiceNow (Table API) ──────────────────────────────────────────────────

class ServiceNow(Mock):
    provider = "servicenow"
    credentials = {"username": "svc", "password": SECRET}
    users = {AGENT: "u-agent"}
    groups = {GROUP: "g-net"}
    FIELDS = {"short_description", "description", "priority", "u_grc_external_id", "u_grc_record_kind",
              "assignment_group", "state", "assigned_to", "close_code", "close_notes", "comments", "work_notes"}

    def authed(self, m, p, kw):
        return kw.get("auth") == ("svc", SECRET)

    def route(self, m, p, q, kw):
        body = kw.get("json") or {}
        if p == "/api/now/table/incident" and m == "POST":
            if set(body) - self.FIELDS:
                return Resp(400, {"error": "unknown field"})
            n = self.new_id()
            self.recs[f"INC{n}"] = {"sys_id": f"sys{n}", "number": f"INC{n}", "state": "1", "priority": body.get("priority"),
                                    "assigned_to": None, "assignment_group": None, "close_notes": None, "journal": [], "files": []}
            return Resp(201, {"result": {"number": f"INC{n}", "sys_id": f"sys{n}"}})
        if p == "/api/now/table/incident" and m == "GET":
            num = q["sysparm_query"].split("=", 1)[1]
            r = self.recs.get(num)
            rows = [] if not r else [{"sys_id": r["sys_id"], "number": r["number"], "state": r["state"], "priority": r["priority"],
                                      "assigned_to.email": next((e for e, i in self.users.items() if i == r["assigned_to"]), ""),
                                      "assignment_group.name": next((g for g, i in self.groups.items() if i == r["assignment_group"]), ""),
                                      "close_notes": r["close_notes"] or "", "sys_updated_on": "2026-11-28 10:00:00"}]
            return Resp(200, {"result": rows})
        if p.startswith("/api/now/table/incident/") and m == "PATCH":
            r = next((x for x in self.recs.values() if x["sys_id"] == p.rsplit("/", 1)[1]), None)
            if not r:
                return Resp(404, {"error": "no record"})
            if set(body) - self.FIELDS:
                return Resp(400, {"error": "unknown field"})
            if body.get("state") in ("6", "7") and not (body.get("close_code") and body.get("close_notes")):
                return Resp(403, {"error": "Data policy: close code and notes are mandatory"})
            if "assigned_to" in body and body["assigned_to"] not in self.users.values():
                return Resp(400, {"error": "bad reference"})
            if "assignment_group" in body and body["assignment_group"] not in self.groups.values():
                return Resp(400, {"error": "bad reference"})
            for k in ("state", "priority", "assigned_to", "assignment_group", "close_notes"):
                if k in body:
                    r[k] = body[k]
            for k in ("comments", "work_notes"):
                if k in body:
                    r["journal"].append({"sys_id": f"j{self.new_id()}", "element": k, "value": body[k], "sys_created_by": "svc"})
            return Resp(200, {"result": {"sys_id": r["sys_id"]}})
        if p == "/api/now/table/sys_user":
            e = q["sysparm_query"].split("=", 1)[1]
            return Resp(200, {"result": [{"sys_id": self.users[e]}] if e in self.users else []})
        if p == "/api/now/table/sys_user_group":
            g = q["sysparm_query"].split("=", 1)[1]
            return Resp(200, {"result": [{"sys_id": self.groups[g]}] if g in self.groups else []})
        if p == "/api/now/table/sys_journal_field":
            sid = q["sysparm_query"].split("^")[0].split("=", 1)[1]
            r = next(x for x in self.recs.values() if x["sys_id"] == sid)
            return Resp(200, {"result": r["journal"]})
        if p == "/api/now/attachment/file" and m == "POST":
            r = next(x for x in self.recs.values() if x["sys_id"] == q["table_sys_id"])
            r["files"].append(q["file_name"])
            return Resp(201, {"result": {}})
        return Resp(404, {"error": f"no route {m} {p}"})

    def view(self, rid):
        r = self.recs[rid]
        return {"status": r["state"], "priority": r["priority"], "resolution": r["close_notes"],
                "assignee": next((e for e, i in self.users.items() if i == r["assigned_to"]), None),
                "group": next((g for g, i in self.groups.items() if i == r["assignment_group"]), None),
                "comments": [(j["value"], j["element"] == "comments") for j in r["journal"]], "files": r["files"]}

    def ext_set(self, rid, f, v):
        r = self.recs[rid]
        key = {"status": "state", "priority": "priority", "resolution": "close_notes"}.get(f)
        if f == "assignee":
            r["assigned_to"] = self.users[v]
        elif f == "group":
            r["assignment_group"] = self.groups[v]
        else:
            r[key] = v

    def ext_comment(self, rid, text, public):
        self.recs[rid]["journal"].append({"sys_id": f"j{self.new_id()}", "element": "comments" if public else "work_notes",
                                          "value": text, "sys_created_by": "jane.servicenow"})


# ── Jira Service Management (REST v3) ───────────────────────────────────────

def _adf_text(doc) -> str:
    return "\n".join("".join(t.get("text", "") for t in p.get("content") or []) for p in (doc or {}).get("content") or [])


def _adf(text: str) -> dict:
    return {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": line}]}
                                                    for line in text.splitlines() if line.strip()]}


class Jira(Mock):
    provider = "jira_service_management"
    base = "https://acme.atlassian.net"
    credentials = {"email": "sec@acme.io", "api_token": SECRET}
    config = {"project_key": "SEC", "set_priority": "true"}
    STATUSES = {"To Do": "new", "In Progress": "indeterminate", "Pending": "indeterminate", "Done": "done"}
    group_value = None  # Jira has no assignment group

    def authed(self, m, p, kw):
        return kw.get("auth") == ("sec@acme.io", SECRET)

    def route(self, m, p, q, kw):
        body = kw.get("json") or {}
        parts = p.split("/")
        if p == "/rest/api/3/issue" and m == "POST":
            f = body.get("fields") or {}
            if not (f.get("project") and f.get("issuetype") and f.get("summary") and f.get("description", {}).get("type") == "doc"):
                return Resp(400, {"errors": {"fields": "required"}})
            key = f"SEC-{self.new_id()}"
            self.recs[key] = {"status": "To Do", "priority": (f.get("priority") or {}).get("name", "Medium"),
                              "assignee": None, "comments": [], "files": []}
            return Resp(201, {"key": key})
        if len(parts) >= 6 and parts[4] == "issue":
            key = parts[5]
            r = self.recs.get(key)
            if r is None:
                return Resp(404, {"errorMessages": ["Issue does not exist"]})
            tail = "/".join(parts[6:])
            if tail == "" and m == "GET":
                return Resp(200, {"key": key, "fields": {
                    "status": {"name": r["status"], "statusCategory": {"key": self.STATUSES[r["status"]]}},
                    "priority": {"name": r["priority"]}, "updated": "2026-11-28T10:00:00.000+0000",
                    "assignee": {"emailAddress": r["assignee"]} if r["assignee"] else None,
                    "comment": {"comments": [{"id": c["id"], "body": _adf(c["text"]), "jsdPublic": c["public"],
                                              "author": {"displayName": c["by"]}} for c in r["comments"]]}}})
            if tail == "" and m == "PUT":
                f = body.get("fields") or {}
                if set(f) - {"priority"}:
                    return Resp(400, {"errors": {"fields": "not on screen"}})
                r["priority"] = f["priority"]["name"]
                return Resp(204)
            if tail == "assignee" and m == "PUT":
                if body.get("accountId") != "acc-agent":
                    return Resp(400, {"errors": {"accountId": "unknown"}})
                r["assignee"] = AGENT
                return Resp(204)
            if tail == "transitions" and m == "GET":
                return Resp(200, {"transitions": [{"id": f"t{i}", "name": f"Move to {s}", "to": {"name": s, "statusCategory": {"key": c}}}
                                                  for i, (s, c) in enumerate(self.STATUSES.items()) if s != r["status"]]})
            if tail == "transitions" and m == "POST":
                tid = body["transition"]["id"]
                s = list(self.STATUSES)[int(tid[1:])]
                if s == r["status"]:
                    return Resp(400, {"errorMessages": ["transition not valid"]})
                r["status"] = s
                return Resp(204)
            if tail == "comment" and m == "POST":
                internal = any(pr.get("key") == "sd.public.comment" and pr["value"].get("internal") for pr in body.get("properties") or [])
                r["comments"].append({"id": self.new_id(), "text": _adf_text(body["body"]), "public": not internal, "by": "CAIVA"})
                return Resp(201, {"id": "x"})
            if tail == "attachments" and m == "POST":
                if (kw.get("headers") or {}).get("X-Atlassian-Token") != "no-check" or "file" not in (kw.get("files") or {}):
                    return Resp(403, {"error": "XSRF check failed"})
                r["files"].append(kw["files"]["file"][0])
                return Resp(200, [{}])
        if p == "/rest/api/3/user/search":
            return Resp(200, [{"accountId": "acc-agent", "emailAddress": AGENT}] if q.get("query") == AGENT else [])
        return Resp(404, {"error": f"no route {m} {p}"})

    def view(self, rid):
        r = self.recs[rid]
        return {"status": r["status"], "priority": r["priority"], "assignee": r["assignee"], "group": None,
                "resolution": None, "comments": [(c["text"], c["public"]) for c in r["comments"]], "files": r["files"]}

    def ext_set(self, rid, f, v):
        self.recs[rid][f] = v

    def ext_comment(self, rid, text, public):
        self.recs[rid]["comments"].append({"id": self.new_id(), "text": text, "public": public, "by": "Jane (Jira)"})


# ── Freshservice (API v2) ───────────────────────────────────────────────────

class Freshservice(Mock):
    provider = "freshservice"
    base = "https://acme.freshservice.com"
    credentials = {"api_key": SECRET}
    config = {"requester_email": "sec@acme.io"}
    group_value = "17"
    agents = {AGENT: 9001}

    def authed(self, m, p, kw):
        return kw.get("auth") == (SECRET, "X")

    def route(self, m, p, q, kw):
        body = kw.get("json") or {}
        parts = p.split("/")
        if p == "/api/v2/tickets" and m == "POST":
            if not all(k in body for k in ("subject", "description", "email", "priority", "status")):
                return Resp(400, {"description": "Validation failed"})
            tid = self.new_id()
            self.recs[tid] = {"status": body["status"], "priority": body["priority"], "responder_id": None,
                              "group_id": None, "convs": [], "files": []}
            return Resp(201, {"ticket": {"id": int(tid)}})
        if p.startswith("/api/v2/tickets/"):
            r = self.recs.get(parts[4])
            if r is None:
                return Resp(404, {"code": "access_denied"})
            tail = "/".join(parts[5:])
            if tail == "" and m == "GET":
                return Resp(200, {"ticket": {"id": int(parts[4]), "status": r["status"], "priority": r["priority"],
                                             "responder_id": r["responder_id"], "group_id": r["group_id"], "updated_at": _now()}})
            if tail == "" and m == "PUT":
                if set(body) - {"status", "priority", "responder_id", "group_id"} or \
                        any(not isinstance(v, int) for v in body.values()):
                    return Resp(400, {"description": "Validation failed: invalid_value"})
                if "responder_id" in body and body["responder_id"] not in self.agents.values():
                    return Resp(400, {"description": "Validation failed: responder"})
                r.update(body)
                return Resp(200, {"ticket": {}})
            if tail == "conversations":
                return Resp(200, {"conversations": r["convs"]})
            if tail == "notes" and m == "POST":
                if kw.get("files"):
                    r["files"].append(kw["files"]["attachments[]"][0])
                    return Resp(201, {"conversation": {}})
                r["convs"].append({"id": int(self.new_id()), "body_text": html.unescape(body["body"].replace("<br>", "\n")),
                                   "private": body["private"], "user_id": 1, "created_at": _now()})
                return Resp(201, {"conversation": {}})
        if p.startswith("/api/v2/agents/"):
            e = next((e for e, i in self.agents.items() if str(i) == parts[4]), None)
            return Resp(200, {"agent": {"email": e}}) if e else Resp(404, {})
        if p == "/api/v2/agents":
            i = self.agents.get(q.get("email", ""))
            return Resp(200, {"agents": [{"id": i, "email": q["email"]}] if i else []})
        return Resp(404, {"error": f"no route {m} {p}"})

    def view(self, rid):
        r = self.recs[rid]
        return {"status": str(r["status"]), "priority": str(r["priority"]), "resolution": None,
                "assignee": next((e for e, i in self.agents.items() if i == r["responder_id"]), None),
                "group": str(r["group_id"]) if r["group_id"] else None,
                "comments": [(c["body_text"], not c["private"]) for c in r["convs"]], "files": r["files"]}

    def ext_set(self, rid, f, v):
        r = self.recs[rid]
        if f == "assignee":
            r["responder_id"] = self.agents[v]
        elif f == "group":
            r["group_id"] = int(v)
        else:
            r[f] = int(v)

    def ext_comment(self, rid, text, public):
        self.recs[rid]["convs"].append({"id": int(self.new_id()), "body_text": text, "private": not public,
                                        "user_id": 2, "created_at": _now()})


# ── Zendesk Support ─────────────────────────────────────────────────────────

class Zendesk(Mock):
    provider = "zendesk"
    base = "https://acme.zendesk.com"
    credentials = {"email": "sec@acme.io", "api_token": SECRET}
    group_value = "9"
    users = {AGENT: 501}

    def authed(self, m, p, kw):
        return kw.get("auth") == ("sec@acme.io/token", SECRET)

    def route(self, m, p, q, kw):
        body = kw.get("json") or {}
        parts = p.split("/")
        if p == "/api/v2/tickets.json" and m == "POST":
            t = body.get("ticket") or {}
            tid = self.new_id()
            # Zendesk stores the creating comment as the first comment
            self.recs[tid] = {"status": "new", "priority": t.get("priority"), "assignee_id": None, "group_id": None,
                              "comments": [{"id": int(self.new_id()), "plain_body": t["comment"]["body"], "public": True, "author_id": 1}],
                              "files": []}
            return Resp(201, {"ticket": {"id": int(tid)}})
        if p == "/api/v2/uploads.json" and m == "POST":
            return Resp(201, {"upload": {"token": f"tok-{q['filename']}"}})
        if p.startswith("/api/v2/tickets/"):
            tid = parts[4].replace(".json", "")
            r = self.recs.get(tid)
            if r is None:
                return Resp(404, {"error": "RecordNotFound"})
            if p.endswith("/comments.json"):
                return Resp(200, {"comments": r["comments"]})
            if m == "GET":
                return Resp(200, {"ticket": {"id": int(tid), "status": r["status"], "priority": r["priority"],
                                             "assignee_id": r["assignee_id"], "group_id": r["group_id"], "updated_at": _now()},
                                  "users": [{"id": i, "email": e} for e, i in self.users.items()]})
            if m == "PUT":
                t = body.get("ticket") or {}
                if set(t) - {"status", "priority", "assignee_email", "group_id", "comment"}:
                    return Resp(422, {"error": "RecordInvalid"})
                if "assignee_email" in t:
                    if t["assignee_email"] not in self.users:
                        return Resp(422, {"error": "RecordInvalid", "description": "Assignee is invalid"})
                    r["assignee_id"] = self.users[t["assignee_email"]]
                for k in ("status", "priority", "group_id"):
                    if k in t:
                        r[k] = t[k]
                if "comment" in t:
                    c = t["comment"]
                    r["files"] += [u.replace("tok-", "") for u in c.get("uploads") or []]
                    r["comments"].append({"id": int(self.new_id()), "plain_body": c["body"], "public": c.get("public", True), "author_id": 2})
                return Resp(200, {"ticket": {}})
        return Resp(404, {"error": f"no route {m} {p}"})

    def view(self, rid):
        r = self.recs[rid]
        return {"status": r["status"], "priority": r["priority"], "resolution": None,
                "assignee": next((e for e, i in self.users.items() if i == r["assignee_id"]), None),
                "group": str(r["group_id"]) if r["group_id"] else None,
                "comments": [(c["plain_body"], c["public"]) for c in r["comments"][1:]], "files": r["files"]}

    def ext_set(self, rid, f, v):
        r = self.recs[rid]
        if f == "assignee":
            r["assignee_id"] = self.users[v]
        elif f == "group":
            r["group_id"] = int(v)
        else:
            r[f] = v

    def ext_comment(self, rid, text, public):
        self.recs[rid]["comments"].append({"id": int(self.new_id()), "plain_body": text, "public": public, "author_id": 7})


# ── ManageEngine ServiceDesk Plus (v3) ──────────────────────────────────────

class Sdp(Mock):
    provider = "manageengine_sdp"
    base = "https://sdp.acme.example.com"
    credentials = {"api_key": SECRET}
    technicians = {AGENT}
    sdp_groups = {GROUP}

    def authed(self, m, p, kw):
        return (kw.get("headers") or {}).get("authtoken") == SECRET

    def _input(self, kw) -> dict:
        raw = (kw.get("data") or {}).get("input_data") or (kw.get("params") or {}).get("input_data")
        return json.loads(raw) if raw else {}

    def route(self, m, p, q, kw):
        body = self._input(kw)
        parts = p.split("/")
        ok = {"response_status": {"status": "success"}}
        if p == "/api/v3/requests" and m == "POST":
            rq = body["request"]
            rid = self.new_id()
            self.recs[rid] = {"status": rq["status"]["name"], "priority": rq["priority"]["name"], "technician": None,
                              "group": None, "resolution": None, "notes": []}
            return Resp(201, {**ok, "request": {"id": rid}})
        if p.startswith("/api/v3/requests/"):
            r = self.recs.get(parts[4])
            if r is None:
                return Resp(404, {"response_status": {"status": "failed"}})
            tail = "/".join(parts[5:])
            if tail == "" and m == "GET":
                return Resp(200, {**ok, "request": {"id": parts[4], "status": {"name": r["status"]}, "priority": {"name": r["priority"]},
                                                    "technician": {"email_id": r["technician"]} if r["technician"] else None,
                                                    "group": {"name": r["group"]} if r["group"] else None,
                                                    "resolution": {"content": r["resolution"]} if r["resolution"] else None,
                                                    "last_updated_time": {"value": "1764324000000"}}})
            if tail == "" and m == "PUT":
                rq = body.get("request") or {}
                if set(rq) - {"status", "priority", "technician", "group", "resolution"}:
                    return Resp(400, {"response_status": {"status": "failed", "messages": ["unknown field"]}})
                if "technician" in rq and rq["technician"]["email_id"] not in self.technicians:
                    return Resp(400, {"response_status": {"status": "failed", "messages": ["invalid technician"]}})
                if "group" in rq and rq["group"]["name"] not in self.sdp_groups:
                    return Resp(400, {"response_status": {"status": "failed", "messages": ["invalid group"]}})
                for k, v in rq.items():
                    r[k] = v.get("email_id") or v.get("name") or v.get("content")
                return Resp(200, {**ok, "request": {}})
            if tail == "notes" and m == "GET":
                return Resp(200, {**ok, "notes": r["notes"]})
            if tail == "notes" and m == "POST":
                n = body["note"]
                r["notes"].append({"id": self.new_id(), "description": n["description"],
                                   "show_to_requester": n["show_to_requester"], "created_by": {"email_id": "svc"}})
                return Resp(201, {**ok, "note": {}})
        return Resp(404, {"error": f"no route {m} {p}"})

    def view(self, rid):
        r = self.recs[rid]
        return {"status": r["status"], "priority": r["priority"], "assignee": r["technician"], "group": r["group"],
                "resolution": r["resolution"], "comments": [(n["description"], n["show_to_requester"]) for n in r["notes"]]}

    def ext_set(self, rid, f, v):
        self.recs[rid]["technician" if f == "assignee" else f] = v

    def ext_comment(self, rid, text, public):
        self.recs[rid]["notes"].append({"id": self.new_id(), "description": text, "show_to_requester": public,
                                        "created_by": {"email_id": "jane@acme.io"}})


# ── Halo ITSM ───────────────────────────────────────────────────────────────

class Halo(Mock):
    provider = "halo_itsm"
    base = "https://acme.haloitsm.com"
    credentials = {"client_id": "cid", "client_secret": SECRET}
    config = {"resource_url": "https://acme.haloitsm.com"}
    agents = {AGENT: 42}

    def authed(self, m, p, kw):
        if p == "/auth/token":
            d = kw.get("data") or {}
            return d.get("client_id") == "cid" and d.get("client_secret") == SECRET
        return (kw.get("headers") or {}).get("Authorization") == "Bearer halo-token"

    def route(self, m, p, q, kw):
        body = kw.get("json")
        parts = p.split("/")
        if p == "/auth/token":
            return Resp(200, {"access_token": "halo-token", "expires_in": 3600})
        if p == "/api/Tickets" and m == "POST":
            t = body[0]
            if "id" not in t:
                tid = self.new_id()
                self.recs[tid] = {"status_id": 1, "priority_id": t.get("priority_id"), "agent_id": None, "team": None,
                                  "actions": [], "files": []}
                return Resp(201, [{"id": int(tid)}])
            r = self.recs.get(str(t["id"]))
            if r is None:
                return Resp(404, {})
            if set(t) - {"id", "status_id", "priority_id", "agent_id", "team"}:
                return Resp(400, {"error": "unknown field"})
            if "agent_id" in t and t["agent_id"] not in self.agents.values():
                return Resp(400, {"error": "unknown agent"})
            r.update({k: v for k, v in t.items() if k != "id"})
            return Resp(201, [{"id": t["id"]}])
        if p.startswith("/api/Tickets/") and m == "GET":
            r = self.recs.get(parts[3])
            return Resp(200, {"id": int(parts[3]), **{k: r[k] for k in ("status_id", "priority_id", "agent_id", "team")},
                              "lastactiondate": "2026-11-28T10:00:00"}) if r else Resp(404, {})
        if p == "/api/Actions" and m == "GET":
            return Resp(200, {"record_count": 0, "actions": self.recs[q["ticket_id"]]["actions"]})
        if p == "/api/Actions" and m == "POST":
            a = body[0]
            self.recs[str(a["ticket_id"])]["actions"].append({"id": int(self.new_id()), "note": f"<p>{a['note']}</p>",
                                                              "hiddenfromuser": a["hiddenfromuser"], "who": "CAIVA"})
            return Resp(201, [{}])
        if p == "/api/Attachment" and m == "POST":
            a = body[0]
            base64.b64decode(a["data_base64"])
            self.recs[str(a["ticket_id"])]["files"].append(a["filename"])
            return Resp(201, [{}])
        if p.startswith("/api/Agent/"):
            e = next((e for e, i in self.agents.items() if str(i) == parts[3]), None)
            return Resp(200, {"id": int(parts[3]), "email": e}) if e else Resp(404, {})
        if p == "/api/Agent":
            return Resp(200, [{"id": i, "email": e} for e, i in self.agents.items() if q.get("search") == e])
        return Resp(404, {"error": f"no route {m} {p}"})

    def view(self, rid):
        r = self.recs[rid]
        return {"status": str(r["status_id"]), "priority": str(r["priority_id"]), "resolution": None,
                "assignee": next((e for e, i in self.agents.items() if i == r["agent_id"]), None), "group": r["team"],
                "comments": [(re.sub(r"<[^>]+>", "", a["note"]), not a["hiddenfromuser"]) for a in r["actions"]], "files": r["files"]}

    def ext_set(self, rid, f, v):
        r = self.recs[rid]
        if f == "assignee":
            r["agent_id"] = self.agents[v]
        elif f == "group":
            r["team"] = v
        else:
            r[f"{f}_id"] = int(v)

    def ext_comment(self, rid, text, public):
        self.recs[rid]["actions"].append({"id": int(self.new_id()), "note": f"<p>{text}</p>", "hiddenfromuser": not public, "who": "Jane"})


# ── BMC Helix ITSM (AR REST) ────────────────────────────────────────────────

class Bmc(Mock):
    provider = "bmc_remedy"
    base = "https://helix.acme.example.com"
    credentials = {"username": "svc", "password": SECRET}
    config = {"customer_first_name": "Sec", "customer_last_name": "Ops"}
    _Q = re.compile(r"^'(.+?)' = \"(.+)\"$")
    # HPD:IncidentInterface_Create (BMC docs, "Example of using the platform REST API to create an incident"):
    # the summary is "Description" (100 chars), the notes "Detailed_Decription" (sic); there is no "Summary" field.
    CREATE_FIELDS = {"z1D_Action", "Description", "Detailed_Decription", "Impact", "Urgency", "Status",
                     "Reported Source", "Service_Type", "First_Name", "Last_Name", "Company", "Assigned Group"}
    REQUIRED = {"First_Name", "Last_Name", "Description", "Impact", "Urgency", "Status", "Reported Source", "Service_Type"}

    def authed(self, m, p, kw):
        if p == "/api/jwt/login":
            return (kw.get("data") or {}) == {"username": "svc", "password": SECRET}
        return (kw.get("headers") or {}).get("Authorization") == "AR-JWT jwt-token"

    def route(self, m, p, q, kw):
        body = kw.get("json") or {}
        if p == "/api/jwt/login":
            return Resp(200, None, text="jwt-token")
        if p == "/api/arsys/v1/entry/HPD:IncidentInterface_Create" and m == "POST":
            v = body["values"]
            if set(v) - self.CREATE_FIELDS:
                return Resp(400, [{"messageText": "Field not on form"}])
            if any(not v.get(f) for f in self.REQUIRED) or len(v["Description"]) > 100 or                     q.get("fields") != "values(Incident Number)":
                return Resp(400, [{"messageText": "Required field missing"}])
            n = self.new_id()
            self.recs[f"INC{n}"] = {"entry": f"E{n}", "Status": "New", "Urgency": v["Urgency"], "Assigned Group": None,
                                    "Resolution": None, "logs": []}
            return Resp(201, {"values": {"Incident Number": f"INC{n}"}})
        if p in ("/api/arsys/v1/entry/HPD:IncidentInterface", "/api/arsys/v1/entry/HPD:WorkLog") and m == "GET":
            fld, val = self._Q.match(q["q"]).groups()
            r = self.recs.get(val)
            if fld != "Incident Number" or r is None:
                return Resp(200, {"entries": []})
            if p.endswith("WorkLog"):
                return Resp(200, {"entries": [{"values": w} for w in r["logs"]]})
            return Resp(200, {"entries": [{"values": {"Incident Number": val, **{k: r[k] for k in ("Status", "Urgency", "Assigned Group", "Resolution")},
                                                      "Last Modified Date": "2026-11-28T10:00:00.000+0000"},
                                           "_links": {"self": [{"href": f"{self.base}/api/arsys/v1/entry/HPD:IncidentInterface/{r['entry']}"}]}}]})
        if p.startswith("/api/arsys/v1/entry/HPD:IncidentInterface/") and m == "PUT":
            r = next((x for x in self.recs.values() if x["entry"] == p.rsplit("/", 1)[1]), None)
            if r is None:
                return Resp(404, [{"messageText": "Entry does not exist"}])
            v = body["values"]
            if set(v) - {"Status", "Urgency", "Assigned Group", "Resolution"}:
                return Resp(400, [{"messageText": "Field not on form"}])
            r.update(v)
            return Resp(204)
        if p == "/api/arsys/v1/entry/HPD:WorkLog" and m == "POST":
            v = body["values"]
            r = self.recs[v["Incident Number"]]
            r["logs"].append({"Work Log ID": f"WLG{self.new_id()}", "Detailed Description": v["Detailed Description"],
                              "View Access": v["View Access"], "Submitter": "svc"})
            return Resp(201)
        return Resp(404, [{"messageText": f"no route {m} {p}"}])

    def view(self, rid):
        r = self.recs[rid]
        return {"status": r["Status"], "priority": r["Urgency"], "assignee": None, "group": r["Assigned Group"],
                "resolution": r["Resolution"], "comments": [(w["Detailed Description"], w["View Access"] == "Public") for w in r["logs"]]}

    def ext_set(self, rid, f, v):
        self.recs[rid][{"status": "Status", "priority": "Urgency", "group": "Assigned Group", "resolution": "Resolution"}[f]] = v

    def ext_comment(self, rid, text, public):
        self.recs[rid]["logs"].append({"Work Log ID": f"WLG{self.new_id()}", "Detailed Description": text,
                                       "View Access": "Public" if public else "Internal", "Submitter": "jane"})


# ── TOPdesk (/tas/api incident API) ─────────────────────────────────────────

class Topdesk(Mock):
    provider = "topdesk"
    base = "https://acme.topdesk.net"
    credentials = {"username": "caiva.operator", "app_password": SECRET}
    config = {"caller_name": "CAIVA"}
    # processing statuses: name -> (id, processingState) as GET /incidents/statuses lists them
    statuses = {"Logged": ("st-1", "logged"), "In progress": ("st-2", "in_progress"),
                "Waiting for user": ("st-3", "on_hold"), "Completed": ("st-4", "completed")}
    priorities = {f"P{i}": f"pr-{i}" for i in range(1, 5)}
    operators = {AGENT: "op-7"}
    op_groups = {GROUP: "og-3"}
    PUT_FIELDS = {"processingStatus", "priority", "operator", "operatorGroup", "action", "actionInvisibleForCaller",
                  "completed", "closed"}

    def authed(self, m, p, kw):
        return kw.get("auth") == ("caiva.operator", SECRET)

    def _set_status(self, r, name):
        state = self.statuses[name][1]
        r.update(status=name, onHold=state == "on_hold", completed=state == "completed")

    def route(self, m, p, q, kw):
        body = kw.get("json") or {}
        parts = p.split("/")
        if p == "/tas/api/incidents" and m == "POST":
            if not body.get("briefDescription") or len(body["briefDescription"]) > 80 or \
                    not (body.get("caller") or {}).get("dynamicName"):
                return Resp(400, [{"message": "briefDescription and a caller are mandatory"}])
            iid = f"{self.new_id():0>8}-0000-4000-8000-000000000000"
            self.recs[iid] = {"number": f"I 2611 {self.seq}", "priority": None, "operator": None, "group": None,
                              "actions": [], "files": [], "closed": False}
            self._set_status(self.recs[iid], "Logged")
            return Resp(201, {"id": iid, "number": self.recs[iid]["number"]})
        if p == "/tas/api/incidents/statuses":
            return Resp(200, [{"id": i, "name": n, "processingState": st} for n, (i, st) in self.statuses.items()])
        if p == "/tas/api/incidents/priorities":
            return Resp(200, [{"id": i, "name": n} for n, i in self.priorities.items()])
        if p == "/tas/api/operators" and m == "GET":
            want = re.fullmatch(r'email=="(.+)"', q.get("query", ""))
            if not want:
                return Resp(400, [{"message": "Invalid FIQL query"}])
            hits = [{"id": i, "email": e} for e, i in self.operators.items() if e == want.group(1)]
            return Resp(200, hits) if hits else Resp(204)
        if p.startswith("/tas/api/operators/id/"):
            e = next((e for e, i in self.operators.items() if i == parts[5]), None)
            return Resp(200, {"id": parts[5], "email": e}) if e else Resp(404, [{"message": "not found"}])
        if p == "/tas/api/operatorgroups" and m == "GET":
            want = re.fullmatch(r'groupName=="(.+)"', q.get("query", ""))
            if not want:
                return Resp(400, [{"message": "Invalid FIQL query"}])
            hits = [{"id": i, "groupName": n} for n, i in self.op_groups.items() if n == want.group(1)]
            return Resp(200, hits) if hits else Resp(204)
        if p.startswith("/tas/api/incidents/id/"):
            r = self.recs.get(parts[5])
            if r is None:
                return Resp(404, [{"message": "Incident not found"}])
            tail = "/".join(parts[6:])
            if tail == "" and m == "GET":
                op_id = self.operators.get(r["operator"]) if r["operator"] else None
                grp = {"id": self.op_groups[r["group"]], "name": r["group"]} if r["group"] else None
                return Resp(200, {"id": parts[5], "number": r["number"],
                                  "processingStatus": {"id": self.statuses[r["status"]][0], "name": r["status"]},
                                  "priority": {"id": self.priorities[r["priority"]], "name": r["priority"]} if r["priority"] else None,
                                  "operator": {"id": op_id, "name": "Agent"} if op_id else grp, "operatorGroup": grp,
                                  "onHold": r["onHold"], "completed": r["completed"], "closed": r["closed"],
                                  "modificationDate": "2026-11-28T10:00:00.000+0000"})
            if tail == "" and m == "PUT":
                if set(body) - self.PUT_FIELDS:
                    return Resp(400, [{"message": "Unknown field"}])
                refs = (("processingStatus", {i: n for n, (i, _) in self.statuses.items()}),
                        ("priority", {i: n for n, i in self.priorities.items()}),
                        ("operator", {i: e for e, i in self.operators.items()}),
                        ("operatorGroup", {i: n for n, i in self.op_groups.items()}))
                for f, known in refs:  # documented: linked records are set by id
                    if f in body and (set(body[f]) != {"id"} or body[f]["id"] not in known):
                        return Resp(400, [{"message": f"Invalid {f}"}])
                for f, known in refs:
                    if f in body:
                        name = known[body[f]["id"]]
                        if f == "processingStatus":
                            self._set_status(r, name)
                        else:
                            r[{"operatorGroup": "group"}.get(f, f)] = name
                if body.get("action"):
                    r["actions"].append({"id": f"ac-{self.new_id()}", "memoText": html.escape(body["action"]).replace("\n", "<br>"),
                                         "plainText": body["action"], "invisibleForCaller": bool(body.get("actionInvisibleForCaller")),
                                         "operator": {"id": "op-svc", "name": "CAIVA"}, "entryDate": _now()})
                return Resp(200, {"id": parts[5]})
            if tail == "actions" and m == "GET":
                start, size = int(q.get("start", 0)), int(q.get("page_size", 10))
                page = r["actions"][start:start + size]
                return Resp(206 if start + size < len(r["actions"]) else 200, page) if page else Resp(204)
            if tail == "attachments" and m == "POST":
                f = (kw.get("files") or {}).get("file")
                if not f or "Content-Type" in (kw.get("headers") or {}):  # multipart: requests sets the boundary
                    return Resp(400, [{"message": "file is mandatory"}])
                r["files"].append(f[0])
                return Resp(200, {"id": f"at-{self.new_id()}", "fileName": f[0]})
        return Resp(404, [{"message": f"no route {m} {p}"}])

    def view(self, rid):
        r = self.recs[rid]
        return {"status": r["status"], "priority": r["priority"], "assignee": r["operator"], "group": r["group"],
                "resolution": None, "comments": [(a["plainText"], not a["invisibleForCaller"]) for a in r["actions"]],
                "files": r["files"]}

    def ext_set(self, rid, f, v):
        r = self.recs[rid]
        if f == "status":
            self._set_status(r, v)
        else:
            r[{"assignee": "operator"}.get(f, f)] = v

    def ext_comment(self, rid, text, public):
        self.recs[rid]["actions"].append({"id": f"ac-{self.new_id()}", "memoText": html.escape(text), "plainText": text,
                                          "invisibleForCaller": not public, "person": {"name": "Jane"}, "entryDate": _now()})


MOCKS = {m.provider: m for m in (ServiceNow, Jira, Freshservice, Zendesk, Sdp, Halo, Bmc, Topdesk)}
