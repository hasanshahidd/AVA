"""The APIs a repository CALLS (outbound HTTP), and OWASP API10 (unsafe consumption) signs at the call site:
plain http, TLS verification switched off, no timeout, a response fed straight into eval / deserialisation.

Never keeps a secret: URLs lose their user:password part and query string; a hard-coded key next to a call is
recorded as "secret present" + its line only (the repo scanner's secret finding already reports the key)."""
from __future__ import annotations

import ipaddress
import re
from typing import Dict, List, Optional, Tuple

from .extract import line_of, statement

# (file extensions, call pattern ending at "(", client name, timeout rule)
#   timeout rule: None = not checked; "kw" = the call must pass a timeout; "always" = this API never has one;
#   a compiled regex = the file must set a timeout somewhere (else each call is flagged);
#   ("kw", regex) = the call passes a timeout, or the file sets a default one
_AXIOS_TIMEOUT = ("kw", re.compile(r"axios\.defaults\.timeout|axios\.create\(\s*\{[^}]*timeout", re.S))
_URLCONN_TIMEOUT = re.compile(r"setConnectTimeout|setReadTimeout")
CLIENTS = [
    ((".py",), re.compile(r"\brequests\.(?:get|post|put|patch|delete|head|options|request)\s*\("), "requests", "kw"),
    ((".py",), re.compile(r"\bhttpx\.(?:get|post|put|patch|delete|head|options|request|stream|Client|AsyncClient)\s*\("), "httpx", None),
    ((".py",), re.compile(r"\b(?:urllib\.request\.)?urlopen\s*\("), "urllib", "kw"),
    ((".py",), re.compile(r"\baiohttp\.ClientSession\s*\("), "aiohttp", None),
    ((".js", ".ts", ".mjs", ".cjs"), re.compile(r"\baxios(?:\.(?:get|post|put|patch|delete|head|request|create))?\s*\("), "axios", _AXIOS_TIMEOUT),
    ((".js", ".ts", ".mjs", ".cjs"), re.compile(r"(?<![\w.])fetch\s*\("), "fetch", None),
    ((".js", ".ts", ".mjs", ".cjs"), re.compile(r"\bgot(?:\.(?:get|post|put|patch|delete))?\s*\("), "got", None),
    ((".js", ".ts", ".mjs", ".cjs"), re.compile(r"\bhttps?\.(?:request|get)\s*\("), "node-http", None),
    ((".java", ".kt"), re.compile(r"\.(?:getForObject|getForEntity|postForObject|postForEntity|exchange|patchForObject)\s*\("), "RestTemplate", None),
    ((".java", ".kt"), re.compile(r"\bWebClient\.create\s*\(|\.baseUrl\s*\("), "WebClient", None),
    ((".java", ".kt"), re.compile(r"\bnew\s+URL\s*\("), "HttpURLConnection", _URLCONN_TIMEOUT),
    ((".java", ".kt"), re.compile(r"\bURI\.create\s*\("), "java.net.http", None),
    ((".java", ".kt"), re.compile(r"\.url\s*\((?=\s*\")"), "OkHttp", None),
    ((".java", ".kt"), re.compile(r"@FeignClient\s*\("), "Feign", None),
    ((".cs",), re.compile(r"\.(?:GetAsync|PostAsync|PutAsync|DeleteAsync|PatchAsync|SendAsync|GetStringAsync|"
                          r"GetFromJsonAsync|PostAsJsonAsync|PutAsJsonAsync)\s*\("), "HttpClient", None),
    ((".cs",), re.compile(r"\bnew\s+Uri\s*\("), "HttpClient", None),
    ((".cs",), re.compile(r"\bnew\s+RestClient\s*\("), "RestSharp", None),
    ((".go",), re.compile(r"\bhttp\.(?:Get|Post|Head|PostForm)\s*\("), "net/http", "always"),
    ((".go",), re.compile(r"\bhttp\.NewRequest(?:WithContext)?\s*\("), "net/http", None),
    ((".go",), re.compile(r"\.SetBaseURL\s*\(|\.R\(\)\.(?:Get|Post|Put|Delete|Patch)\s*\("), "resty", None),
    ((".php",), re.compile(r"\bHttp::(?:get|post|put|patch|delete|baseUrl|withToken|withHeaders|acceptJson|withoutVerifying|"
                           r"timeout|retry|withBasicAuth)\s*\("), "laravel-http", None),
    ((".php",), re.compile(r"\bcurl_init\s*\("), "curl", None),
    ((".php",), re.compile(r"\bnew\s+(?:\\?GuzzleHttp\\)?Client\s*\("), "guzzle", None),
    ((".php",), re.compile(r"\bfile_get_contents\s*\((?=\s*['\"]https?://)"), "file_get_contents", None),
    # any receiver with a literal URL: client.get("https://...") in any language
    (None, re.compile(r"(?:\b\w+\.|->)(?:get|post|put|patch|delete|Get|Post|Put|Delete)\s*\((?=\s*f?[\"'`]https?://)"), "http client", None),
]
_GO_CLIENT = re.compile(r"&?http\.Client\s*\{")
_URL = re.compile(r"""(?:f|@|\$)?(["'`])(https?://[^"'`\s]+)\1""")
_CONFIG_URL = re.compile(r"""^\s*["']?([\w.\-\[\]]{0,80}?(?:url|uri|endpoint|base|host|address)[\w.\-\[\]]{0,80})["']?\s*[:=]\s*["']?(https?://[^\s"'#,]+)""", re.I)
_COMMENT = re.compile(r"^\s*(#|//|\*|/\*|<!--|--\s)")
_SKIP_HOSTS = re.compile(r"(^|\.)(w3\.org|xmlsoap\.org|json-schema\.org|schemas\.microsoft\.com|schemas\.android\.com|"
                         r"xmlns\.com|purl\.org|example\.(com|org|net)|apache\.org|springframework\.org|mozilla\.org|"
                         r"opensource\.org|creativecommons\.org)$", re.I)
_INTERNAL_SUFFIX = (".local", ".internal", ".corp", ".lan", ".intra", ".intranet", ".svc", ".cluster.local", ".localdomain")
_SECRET_QUERY = re.compile(r"(?i)(^|&)(api[_-]?key|apikey|key|token|access[_-]?token|secret|password|passwd|sig|signature|"
                           r"client[_-]?secret|auth)=(?![$%{<])[^&#]")    # a literal value, not ${ENV} / {{var}}
SECRET_NEAR = re.compile(
    r"""(?i)(api[_-]?key|apikey|secret|token|password|passwd|authorization|x-api-key)["']?\s*[:=,]\s*["'][^"'\s$%{]{8,}["']|"""
    r"""bearer\s+[A-Za-z0-9._\-]{16,}|\b(sk|pk|rk)_(live|test)_[A-Za-z0-9]{8,}|\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{20,}|"""
    r"""\bxox[abp]-[A-Za-z0-9-]{10,}|\bsk-[A-Za-z0-9_-]{20,}""")
TLS_OFF = [
    (re.compile(r"^(?!.*(jwt|decode|signature)).*\bverify\s*=\s*False\b", re.I), "verify=False"),
    (re.compile(r"ssl\._create_unverified_context|\bCERT_NONE\b|check_hostname\s*=\s*False"), "certificate check off (Python ssl)"),
    (re.compile(r"rejectUnauthorized\s*:\s*false"), "rejectUnauthorized: false"),
    (re.compile(r"NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0"), "NODE_TLS_REJECT_UNAUTHORIZED=0"),
    (re.compile(r"InsecureSkipVerify\s*:\s*true"), "InsecureSkipVerify: true"),
    (re.compile(r"NoopHostnameVerifier|ALLOW_ALL_HOSTNAME_VERIFIER|InsecureTrustManagerFactory|TrustAllStrategy|"
                r"TrustSelfSignedStrategy|setHostnameVerifier\s*\(\s*\(?\s*\w+\s*,\s*\w+\s*\)?\s*->\s*true"), "trust-all (Java)"),
    (re.compile(r"ServerCertificateCustomValidationCallback\s*=.*=>\s*true|DangerousAcceptAnyServerCertificateValidator|"
                r"ServerCertificateValidationCallback\s*\+?=.*=>\s*true"), "certificate callback returns true (.NET)"),
    (re.compile(r"CURLOPT_SSL_VERIFY(PEER|HOST)\s*,\s*(false|0)\b|['\"]verify['\"]\s*=>\s*false|withoutVerifying\s*\("), "TLS verify off (PHP)"),
]
_SINK = re.compile(r"\b(eval|exec|pickle\.loads|marshal\.loads|yaml\.unsafe_load|unserialize|readObject|"
                   r"BinaryFormatter|Function)\s*\(|\byaml\.load\s*\((?![^)]*SafeLoader)|\.innerHTML\s*=|"
                   r"dangerouslySetInnerHTML|TypeNameHandling\.(All|Auto|Objects)|\bos\.system\s*\(|child_process")
_ASSIGN = re.compile(r"(?:\b(?:const|let|var|val)\s+)?([A-Za-z_]\w*)\s*(?::=|=)\s*(?:await\s+)?[\w.]*$")


def clean_url(raw: str) -> Tuple[Optional[str], Optional[str], bool]:
    """(url without credentials/query/templated tail, host, credentials were in it)."""
    m = re.match(r"(https?)://([^/\s?#]*)(.*)", raw or "")
    if not m:
        return None, None, False
    scheme, netloc, rest = m.group(1).lower(), m.group(2), m.group(3)
    secret = False
    if "@" in netloc:
        userinfo, netloc = netloc.rsplit("@", 1)
        secret = ":" in userinfo
    if "?" in rest and _SECRET_QUERY.search(rest.split("?", 1)[1].split("#")[0]):
        secret = True
    if not netloc or re.search(r"[{}$%<>\\]", netloc):
        return None, None, secret          # host comes from a variable
    path = re.split(r"[?#{$%<]", rest)[0].rstrip("/")
    return f"{scheme}://{netloc.lower()}{path}", netloc.lower(), secret


def host_kind(host: str) -> str:
    h = host.rsplit(":", 1)[0].strip("[]") if host.count(":") <= 1 or host.startswith("[") else host
    try:
        ip = ipaddress.ip_address(h)
        return "internal" if ip.is_private or ip.is_loopback or ip.is_link_local else "third-party"
    except ValueError:
        pass
    return "internal" if "." not in h or h == "localhost" or h.endswith(_INTERNAL_SUFFIX) else "third-party"


def _loopback(host: str) -> bool:
    h = host.rsplit(":", 1)[0].strip("[]")
    return h in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or h.endswith(".localhost")


def _secret_line(lines: List[str], first: int, last: int) -> Optional[int]:
    for no in range(max(1, first - 3), min(len(lines), last + 3) + 1):
        if SECRET_NEAR.search(lines[no - 1]):
            return no
    return None


def _entry(url_raw, client, rel, line, *, issues=(), secret_line=None, extra_secret=False) -> Optional[dict]:
    url, host, cred = clean_url(url_raw) if url_raw else (None, None, False)
    if host and _SKIP_HOSTS.search(host.rsplit(":", 1)[0]):
        return None
    iss = list(issues)
    if url and url.startswith("http://") and not _loopback(host):
        iss.insert(0, "plain-http")
    secret = bool(secret_line) or cred or extra_secret
    return {"url": url, "host": host, "client": client, "kind": host_kind(host) if host else None, "file": rel,
            "line": line, "issues": iss, "secret_present": secret, "secret_line": secret_line or (line if secret else None)}


def _calls(rel: str, t: str, ext: str) -> List[dict]:
    lines = t.splitlines()
    out, seen = [], set()
    consts = _secret_consts(lines)
    for exts, rx, client, rule in CLIENTS:
        if exts is not None and ext not in exts:
            continue
        for m in rx.finditer(t):
            line = line_of(t, m.start())
            if line in seen or _COMMENT.match(lines[line - 1] if line <= len(lines) else ""):
                continue
            seen.add(line)
            stmt = _chained(t, m.end() - 1) if t[m.end() - 1:m.end()] == "(" else t[m.start():m.start() + 400]
            last = line + stmt.count("\n")
            u = _URL.search(stmt)
            issues = []
            if _no_timeout(rule, stmt, t):
                issues.append("no-timeout")
            if any(p.search(stmt) for p, _ in TLS_OFF):
                issues.append("tls-verify-off")
            var = _ASSIGN.search(lines[line - 1][:max(0, m.start() - (t.rfind("\n", 0, m.start()) + 1))][-200:])
            if var and _sink_after(lines, last, var.group(1)):
                issues.append("unsafe-sink")
            used = [consts[w] for w in re.findall(r"[A-Za-z_]\w*", stmt) if w in consts]
            e = _entry(u.group(2) if u else None, client, rel, line, issues=issues,
                       secret_line=_secret_line(lines, line, last) or (used[0] if used else None))
            if e and (e["url"] or e["issues"] or e["secret_present"]):   # a bare call with nothing to say: left out
                out.append(e)
    if ext == ".go":        # &http.Client{...} without a Timeout field
        for m in _GO_CLIENT.finditer(t):
            body = statement(t, m.end() - 1)
            if "Timeout" not in body and line_of(t, m.start()) not in seen:
                out.append(_entry(None, "net/http", rel, line_of(t, m.start()), issues=["no-timeout"]))
    return out


_CHAIN = re.compile(r"\s*(?:->|\.)\s*\w+\s*\(")


def _chained(t: str, start: int) -> str:
    """The call at `start` plus the fluent calls chained after it: Http::withoutVerifying()->get('https://...')."""
    out, pos = "", start
    for _ in range(8):
        part = statement(t, pos)
        out += part
        m = _CHAIN.match(t, pos + len(part))
        if not m:
            return out
        out += t[pos + len(part):m.end() - 1]
        pos = m.end() - 1
    return out


def _no_timeout(rule, stmt: str, t: str) -> bool:
    if rule is None or rule == "always":
        return rule == "always"
    kw, file_rx = rule if isinstance(rule, tuple) else ((rule, None) if rule == "kw" else (None, rule))
    if kw == "kw" and re.search(r"\btimeout\b", stmt, re.I):
        return False
    return not (file_rx and file_rx.search(t))


def _secret_consts(lines: List[str]) -> Dict[str, int]:
    """NAME -> line of `NAME = "<hard-coded secret>"` in this file, so a call that sends NAME counts as secret present."""
    out = {}
    for no, line in enumerate(lines, 1):
        m = re.match(r"\s*(?:(?:private|public|static|final|const|let|var|readonly|string|String)\s+)*([A-Za-z_]\w*)\s*[:=]\s*[\"'][^\"']{8,}[\"']", line)
        if m and SECRET_NEAR.search(line):
            out[m.group(1)] = no
    return out


def _sink_after(lines: List[str], last: int, var: str) -> bool:
    w = re.compile(rf"\b{re.escape(var)}\b")
    return any(_SINK.search(x) and w.search(x) for x in lines[last - 1:last + 15])


def extract(files: Dict[str, str], configs: Dict[str, str]) -> Tuple[List[dict], List[dict]]:
    out, unsafe = [], []
    for rel, t in files.items():
        ext = "." + rel.rsplit(".", 1)[-1].lower()
        out += _calls(rel, t, ext)[:200]
    for rel, t in configs.items():
        lines = t.splitlines()
        for no, line in enumerate(lines, 1):
            m = _CONFIG_URL.match(line)
            if m and not _COMMENT.match(line):
                e = _entry(m.group(2), f"config ({m.group(1)[:60]})", rel, no, secret_line=_secret_line(lines, no, no))
                if e:
                    out.append(e)
    for rel, t in list(files.items()) + list(configs.items()):
        for no, line in enumerate(t.splitlines(), 1):
            if _COMMENT.match(line):
                continue
            for p, detail in TLS_OFF:
                if p.search(line):
                    unsafe.append({"issue": "tls-verify-off", "file": rel, "line": no, "detail": detail})
                    break
    return out, unsafe
