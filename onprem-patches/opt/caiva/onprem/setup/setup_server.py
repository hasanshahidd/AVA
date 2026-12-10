#!/usr/bin/env python3
"""CAIVA first-run setup wizard (Docker edition) — stdlib only.

Started by the container entrypoint (`caiva init`) when no organization is configured yet:
    python setup_server.py --conf /etc/caiva --html wizard.html --port 8443 --token <t>
Serves wizard.html over HTTPS (temporary self-signed cert). On "Install" it writes the answers to
<conf>/setup.env (+ the chosen admin password / uploaded certificate) and touches setup/submitted;
the entrypoint then runs the real setup and reports progress through setup/install.log,
setup/error and setup/result.json, which this server reads back. Every API call needs the token.
"""
import argparse
import email.parser
import email.policy
import hmac
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

STEPS = [("database", "Database", "[init] database"), ("config", "Configuration", "[init] configuration"),
         ("tenant", "Organization & administrator", "[init] organization"), ("tls", "Certificate", "[init] certificate"),
         ("services", "Start services", "[init] starting services"),
         ("profile", "Organization profile, policy & departments", "[init] applying organization profile")]
INDUSTRIES = {"Banking", "Insurance", "Healthcare", "Technology", "Manufacturing", "Retail", "Government", "Other"}
SIZES = {"1-50", "51-200", "201-500", "501-1000", "1000+"}
POLICY_RANGES = {"min_length": (8, 128), "lockout_threshold": (3, 50), "lockout_minutes": (1, 1440),
                 "session_idle_timeout_minutes": (5, 1440), "password_history_count": (0, 24), "max_password_age_days": (0, 3650)}
POLICY_FLAGS = ("require_uppercase", "require_lowercase", "require_digit", "require_special")
PROFILE_ONLY = ("legal_entity", "website", "address", "admin_name", "contact_name", "contact_email")
SLUG_RE = re.compile(r"^[a-z][a-z0-9]{1,30}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}$")
PHONE_RE = re.compile(r"^[0-9+()\-. ]{0,32}$")
MAX_BODY = 2 * 1024 * 1024
TEXT_FIELDS = ("org", "slug", "host", "admin_email", "industry", "company_size", "geography", "regulatory_scope",
               "contact_phone", "openai_key", "exploit_scope", "smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from")
ENV_KEYS = {"org": "CAIVA_ORG", "slug": "CAIVA_SLUG", "host": "CAIVA_HOST", "admin_email": "CAIVA_ADMIN_EMAIL",
            "industry": "CAIVA_INDUSTRY", "company_size": "CAIVA_COMPANY_SIZE", "geography": "CAIVA_GEOGRAPHY",
            "regulatory_scope": "CAIVA_REGULATORY_SCOPE", "contact_phone": "CAIVA_CONTACT_PHONE",
            "openai_key": "CAIVA_OPENAI_KEY", "exploit_scope": "CAIVA_EXPLOIT_SCOPE", "smtp_host": "SMTP_HOST",
            "smtp_port": "SMTP_PORT", "smtp_user": "SMTP_USER", "smtp_password": "SMTP_PASSWORD", "smtp_from": "SMTP_FROM"}

A = None
last = None              # (fields, files) of the last accepted submission, for /api/retry
lock = threading.Lock()


def p(*parts) -> str:
    return os.path.join(A.conf, *parts)


def version() -> str:
    try:
        return open("/opt/caiva/VERSION", encoding="utf-8").read().strip()
    except OSError:
        return ""


def checks() -> dict:
    cpu = os.cpu_count() or 0
    ram = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3)
    disk = shutil.disk_usage("/").free // 1024 ** 3
    warn = []
    if cpu < 8: warn.append(f"{cpu} vCPU — 8 recommended for parallel scans")
    if ram < 15: warn.append(f"{ram} GB RAM — 16 GB recommended for AI pentest lanes")
    if disk < 100: warn.append(f"{disk} GB free disk — 100 GB recommended for scan history")
    ok = cpu >= 4 and ram >= 15 and disk >= 60
    if not ok: warn.insert(0, "Below minimum (4 vCPU, 16 GB RAM, 60 GB free disk) — installation is blocked")
    return {"os": "Docker · Linux " + os.uname().release, "cpu": cpu, "ram_gb": ram, "disk_free_gb": disk, "ok": ok, "warnings": warn}


def primary_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outbound interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def read(path: str) -> str:
    try:
        return open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def phase() -> str:
    if os.path.exists(p("setup", "result.json")): return "done"
    if os.path.exists(p("setup", "submitted")): return "installing"
    if os.path.exists(p("setup", "error")): return "failed"
    return "ready"


def steps_now(ph: str) -> list:
    log = read(p("setup", "install.log")) if ph != "ready" else ""
    seen = max([i for i, s in enumerate(STEPS) if s[2] in log], default=-1)
    rows = []
    for i, (k, label, _) in enumerate(STEPS):
        st = "pending"
        if ph == "done" or i < seen: st = "done"
        elif i == seen or (seen < 0 and i == 0 and ph != "ready"): st = "failed" if ph == "failed" else "running"
        rows.append({"key": k, "label": label, "status": st})
    return rows


def state() -> dict:
    ph = phase()
    result = None
    if ph == "done":
        try: result = json.loads(read(p("setup", "result.json")))
        except ValueError: result = {}
    return {"phase": ph, "version": version(), "checks": checks(), "suggested_host": primary_ip(),
            "lanes_included": None, "steps": steps_now(ph),
            "error": (read(p("setup", "error")).strip() or "Setup failed — see details") if ph == "failed" else None,
            "result": result}


def parse_multipart(handler) -> tuple:
    n = int(handler.headers.get("Content-Length") or 0)
    if n > MAX_BODY: raise ValueError("upload too large (max 2 MB)")
    body = handler.rfile.read(n)
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + handler.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + body)
    fields, files = {}, {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name: continue
        data = part.get_payload(decode=True) or b""
        if part.get_filename(): files[name] = data
        else: fields[name] = data.decode("utf-8", "replace").strip()
    return fields, files


def pubkey(args: list, data: bytes) -> bytes:
    r = subprocess.run(["openssl", *args], input=data, capture_output=True)
    if r.returncode != 0: raise ValueError("Certificate or key could not be read — upload PEM files (the key must not be encrypted)")
    return r.stdout


def json_field(raw: str, default):
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        raise ValueError("Malformed form data — reload the setup page")


def validate(f: dict, files: dict) -> dict:
    """Returns the cleaned fields; raises ValueError with a message the wizard maps to a field."""
    raw = f
    f = {k: f.get(k, "").strip() for k in TEXT_FIELDS + PROFILE_ONLY} | {"admin_password": f.get("admin_password", ""), "cert_mode": f.get("cert_mode", "self")}
    f["slug"], f["host"], f["admin_email"] = f["slug"].lower(), f["host"].lower(), f["admin_email"].lower()
    f["contact_email"] = f["contact_email"].lower()
    if not f["org"] or len(f["org"]) > 120: raise ValueError("Organization name is required")
    if not SLUG_RE.match(f["slug"]): raise ValueError("Tenant ID: 2–31 lowercase letters/digits, starting with a letter")
    if f["industry"] not in INDUSTRIES: raise ValueError("Select the industry")
    if f["company_size"] not in SIZES: raise ValueError("Select the company size")
    if not f["geography"] or len(f["geography"]) > 100: raise ValueError("Enter the geography")
    if f["website"] and (len(f["website"]) > 255 or not re.fullmatch(r"(https?://)?[^\s/]+\.[^\s]+", f["website"], re.I)):
        raise ValueError("Website is not a valid web address")
    scopes = [s.strip() for s in f["regulatory_scope"].split(",") if s.strip()]
    if not scopes or len(f["regulatory_scope"]) > 255: raise ValueError("Select at least one regulatory scope")
    if not f["admin_name"] or len(f["admin_name"]) > 120: raise ValueError("Enter the administrator's full name")
    if not EMAIL_RE.match(f["admin_email"]): raise ValueError("Administrator email is not valid")
    pw = f["admin_password"]
    if pw and (len(pw) < 12 or not re.search(r"[a-z]", pw) or not re.search(r"[A-Z]", pw) or not re.search(r"[0-9]", pw)
               or not re.search(r"[^A-Za-z0-9]", pw)):
        raise ValueError("Administrator password: at least 12 characters with upper-case, lower-case, a digit and a special character")
    if f["contact_email"] and not EMAIL_RE.match(f["contact_email"]): raise ValueError("Contact email is not valid")
    if not PHONE_RE.match(f["contact_phone"]): raise ValueError("Contact phone may only contain digits, spaces and + ( ) - .")
    pol = json_field(raw.get("password_policy", ""), {})
    if not isinstance(pol, dict): raise ValueError("Malformed password policy")
    for k, (lo, hi) in POLICY_RANGES.items():
        v = pol.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi: raise ValueError(f"Password policy: {k.replace('_', ' ')} must be {lo}–{hi}")
    for k in POLICY_FLAGS:
        if not isinstance(pol.get(k), bool): raise ValueError("Malformed password policy")
    f["password_policy"] = {k: pol[k] for k in (*POLICY_RANGES, *POLICY_FLAGS)}
    deps = json_field(raw.get("departments", ""), [])
    if not isinstance(deps, list) or len(deps) > 100 or any(not isinstance(d, str) or not d.strip() or len(d) > 100 for d in deps):
        raise ValueError("Departments: up to 100 names of at most 100 characters")
    f["departments"] = [d.strip() for d in deps]
    if not re.fullmatch(r"sk-[A-Za-z0-9_\-]{20,300}", f["openai_key"]):
        raise ValueError("OpenAI API key is required for the AI engine (it starts with sk-)")
    if not HOST_RE.match(f["host"]): raise ValueError("Host name / IP is not valid")
    labels = f["host"].split(".")
    if not re.fullmatch(r"[0-9.]+", f["host"]) and len(labels) >= 3 and labels[0] != f["slug"]:
        # the login page reads the tenant from the first label of a 3+-label host name
        raise ValueError(f"Tenant ID must be '{labels[0]}' for host {f['host']} (users sign in through its first part), or use a shorter host name")
    if f["smtp_port"] and not re.fullmatch(r"[0-9]{1,5}", f["smtp_port"]): raise ValueError("SMTP port must be a number")
    for k in TEXT_FIELDS:  # these land single-quoted in setup.env / backend.env
        v = f[k]
        if "'" in v or "\n" in v or "\r" in v: raise ValueError(f"'{k}' may not contain a single quote or line break")
    if f["cert_mode"] == "upload":
        cert, key = files.get("cert") or b"", files.get("key") or b""
        if not cert or not key: raise ValueError("Upload both the certificate and the private key")
        if b"BEGIN CERTIFICATE" not in cert or b"PRIVATE KEY" not in key: raise ValueError("Certificate and key must be PEM files")
        if pubkey(["x509", "-pubkey", "-noout"], cert) != pubkey(["pkey", "-pubout"], key):
            raise ValueError("The private key does not belong to the certificate")
    return f


def write600(path: str, data: bytes) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fh:
        fh.write(data)


def submit(f: dict, files: dict) -> None:
    """Hand the answers to the entrypoint, which is waiting for setup/submitted."""
    env = "".join(f"{ENV_KEYS[k]}='{f[k]}'\n" for k in TEXT_FIELDS if f[k] or k in ("org", "slug", "host", "admin_email"))
    write600(p("setup.env"), ("# written by the CAIVA setup wizard\n" + env).encode())
    profile = {"organization": {"name": f["org"], "legal_entity": f["legal_entity"], "industry": f["industry"],
                                "company_size": f["company_size"], "geography": f["geography"],
                                "regulatory_scope": f["regulatory_scope"], "website": f["website"], "address": f["address"],
                                "primary_contact_name": f["contact_name"] or f["admin_name"],
                                "primary_contact_email": f["contact_email"] or f["admin_email"],
                                "primary_contact_phone": f["contact_phone"]},
               "admin_name": f["admin_name"], "password_policy": f["password_policy"], "departments": f["departments"]}
    write600(p("setup", "profile.json"), json.dumps(profile).encode())
    pw_file = p("setup", "admin_pw")
    if f["admin_password"]: write600(pw_file, f["admin_password"].encode())
    elif os.path.exists(pw_file): os.remove(pw_file)
    tls = p("tls")
    shutil.rmtree(tls, ignore_errors=True)  # not initialized yet: nothing here worth keeping
    if f["cert_mode"] == "upload":
        os.makedirs(tls, mode=0o755, exist_ok=True)
        write600(os.path.join(tls, "fullchain.pem"), files["cert"])
        write600(os.path.join(tls, "privkey.pem"), files["key"])
        os.chmod(os.path.join(tls, "fullchain.pem"), 0o644)
    for name in ("error", "result.json", "install.log"):
        try: os.remove(p("setup", name))
        except FileNotFoundError: pass
    write600(p("setup", "submitted"), b"")


class H(BaseHTTPRequestHandler):
    server_version = "CAIVA-Setup"

    def log_message(self, fmt, *args):  # keep tokens out of the logs
        pass

    def _send(self, code: int, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline' data:; connect-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def _authed(self) -> bool:
        if hmac.compare_digest(self.headers.get("X-Setup-Token", "").encode(), A.token.encode()):
            return True
        self._send(401, {"error": "Setup link expired or invalid"})
        return False

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            # the page itself is public; it holds no data — every API call needs the token
            return self._send(200, open(A.html, "rb").read(), "text/html")
        if not self._authed(): return
        if u.path == "/api/state":
            with lock:
                return self._send(200, state())
        if u.path == "/api/log":
            n = min(int(parse_qs(u.query).get("lines", ["60"])[0] or 60), 400)
            return self._send(200, "".join(read(p("setup", "install.log")).splitlines(True)[-n:]), "text/plain")
        self._send(404, {"error": "not found"})

    def do_POST(self):
        global last
        u = urlparse(self.path)
        if not self._authed(): return
        with lock:
            if u.path == "/api/install":
                if phase() in ("installing", "done"):
                    return self._send(409, {"error": "Installation already " + phase()})
                if not checks()["ok"]:
                    return self._send(400, {"error": "This server is below the minimum requirements"})
                try:
                    fields, files = parse_multipart(self)
                    clean = validate(fields, files)
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                last = (clean, files)
                submit(clean, files)
                return self._send(202, {"ok": True})
            if u.path == "/api/retry":
                if phase() != "failed" or not last:
                    return self._send(409, {"error": "Nothing to retry"})
                submit(*last)
                return self._send(202, {"ok": True})
        self._send(404, {"error": "not found"})


def dept_code(name: str, used: set) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name)
    base = ("".join(w[0] for w in words) if len(words) > 1 else (words[0] if words else "DEPT"))[:8].upper() or "DEPT"
    code, n = base, 2
    while code in used:
        code, n = f"{base[:7]}{n}", n + 1
    used.add(code)
    return code


def apply_profile() -> None:
    """After the services are up: save the wizard's organization profile, administrator name, password
    policy and departments through CAIVA's own admin APIs (same validation as the Administration pages)."""
    import urllib.error
    import urllib.request
    prof = json.loads(read(p("setup", "profile.json")) or "{}")
    if not prof:
        print("[init] no organization profile to apply"); return
    env = dict(re.findall(r"^(\w+)='(.*)'$", read(p("setup.env")), re.M))
    host, email_ = env["CAIVA_HOST"].lower(), env["CAIVA_ADMIN_EMAIL"].lower()
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE  # local nginx
    tok = None

    def call(method: str, path: str, body=None):
        req = urllib.request.Request("https://127.0.0.1" + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Host": host, "Content-Type": "application/json",
                                              **({"Authorization": "Bearer " + tok} if tok else {})})
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=60) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise SystemExit(f"FAILED: {method} {path} returned HTTP {e.code}: {detail}")
        return json.loads(data) if data else {}

    login = call("POST", "/api/auth/login", {"username": email_, "password": os.environ.get("CAIVA_ADMIN_PW", "")})
    tok = login.get("access_token") or login.get("token")
    if not tok: raise SystemExit("FAILED: administrator sign-in did not return a token")
    call("PUT", "/api/admin/organization", prof["organization"])
    print("[init] organization profile saved")
    call("PUT", "/api/admin/password-policy", prof["password_policy"])
    print("[init] password policy saved")
    me = call("GET", "/api/auth/me")
    uid = (me.get("user") or {}).get("id") or me.get("id")
    if not uid:
        users = call("GET", "/api/admin/users")
        users = users.get("users", users.get("items", [])) if isinstance(users, dict) else users
        uid = next((u.get("id") for u in users if (u.get("email") or "").lower() == email_), None)
    if uid and prof.get("admin_name"):
        call("PUT", f"/api/admin/users/{uid}", {"display_name": prof["admin_name"]})
        print("[init] administrator name saved")
    existing = call("GET", "/api/vuln-management/departments") if prof.get("departments") else []
    existing = existing if isinstance(existing, list) else existing.get("items", [])
    names = {(d.get("name") or "").lower() for d in existing}
    used = {(d.get("code") or "").upper() for d in existing}
    for name in prof.get("departments", []):
        if name.lower() in names: continue  # retry-safe
        call("POST", "/api/vuln-management/departments", {"name": name, "code": dept_code(name, used)})
        names.add(name.lower())
    if prof.get("departments"): print(f"[init] {len(prof['departments'])} department(s) saved")
    got = call("GET", "/api/admin/organization")
    differs = [k for k, v in prof["organization"].items() if v and (got.get(k) or "") != v]
    if differs:
        raise SystemExit("FAILED: organization profile did not persist: " + ", ".join(differs))
    print("[init] organization profile verified")


class TLSThreadingServer(ThreadingHTTPServer):
    """TLS handshake runs in each connection's own thread, with a timeout.

    Wrapping the listening socket made the handshake run inside accept() on the main thread,
    so one browser that connected and stalled (e.g. an old setup tab) froze the wizard for everyone.
    """
    daemon_threads = True
    HANDSHAKE_TIMEOUT = 30  # seconds; also the idle limit for a kept-alive connection

    def __init__(self, addr, handler, ctx):
        super().__init__(addr, handler)
        self.ctx = ctx

    def finish_request(self, request, client_address):
        request.settimeout(self.HANDSHAKE_TIMEOUT)
        try:
            request = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            request.close()  # bad or stalled client: drop it, the wizard keeps serving others
            return
        super().finish_request(request, client_address)


def main() -> None:
    global A
    ap = argparse.ArgumentParser()
    ap.add_argument("--conf", default="/etc/caiva")
    ap.add_argument("--html")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--token")
    ap.add_argument("--apply", action="store_true", help="save the wizard's profile through the admin API, then exit")
    A = ap.parse_args()
    if A.apply:
        return apply_profile()
    if not A.html or not A.token: ap.error("--html and --token are required")
    os.makedirs(p("setup"), mode=0o700, exist_ok=True)
    cert, key = p("setup", "wizard-cert.pem"), p("setup", "wizard-key.pem")
    if not os.path.exists(cert):
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "7", "-subj", "/CN=CAIVA Setup",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        os.chmod(key, 0o600)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    server = TLSThreadingServer(("0.0.0.0", A.port), H, ctx)
    server.serve_forever()  # the entrypoint stops this process when setup is over


if __name__ == "__main__":
    main()
