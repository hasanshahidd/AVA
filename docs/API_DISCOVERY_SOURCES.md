# API discovery sources

Every way CAIVA can learn about a bank's APIs, what the bank hands over, what CAIVA reads from it, and
where it is built. Everything a source finds lands through one catalogue upsert: the same normalised
base URL is one API asset, operations are merged, and each source is kept in the asset's source list
(`platform_properties.sources`, shown as "found by"). **Nothing a source finds is scanned automatically**:
it is listed, and a person starts the scan.

| Source | What the bank gives | What CAIVA reads | Read-only? | Where / why |
|---|---|---|---|---|
| Spec upload | OpenAPI / Swagger / Postman / GraphQL file | title, version, servers, operations, auth schemes | yes (file only) | p1 branch `feat/api-security-p1-2026-12-21` |
| Spec probe on web assets | nothing (web assets already in inventory) | `/openapi.json`, `/swagger.json`, `/v3/api-docs`, ... with GET | yes, GET only | p1 branch |
| API gateways (Kong, Azure APIM, AWS API Gateway, Apigee) | read-only gateway credentials | API list, routes, versions, auth plugins, 24 h traffic | yes | sibling `feat/api-from-connectors-2026-12-21` |
| WAF / CDN, cloud, Kubernetes, CMDB connectors ("API discovery" toggle) | existing connector credentials | API hosts / ingress routes / CMDB API records | yes | sibling `feat/api-from-connectors-2026-12-21` |
| Source code repositories | repo access already used by repo scan | routes declared in code (FastAPI, Flask, Django, Spring, ASP.NET, Express, Go, Laravel), specs in the repo | yes | sibling `feat/api-from-code-2026-12-21` |
| **Mobile app file (APK, IPA)** | the app package the bank publishes | API base URLs, hosts and paths in dex / resources / assets / config / binary strings; hard-coded secrets as "kind + file" only, never the value | yes: static, no execution, no emulator | **built here** (`sources/mobile_app.py`), channel = mobile |
| **Web banking front-end** | a URL of the bank's own web banking | the page and its same-origin JS bundles (GET only, capped pages/bytes/time): fetch / axios / XHR URLs, GraphQL endpoints | yes, GET only, same host, base-URL guard + host must already be in the inventory | **built here** (`sources/web_frontend.py`), channel = web |
| **Traffic files: HAR** | a HAR exported from a browser | method, URL path, status, time per request; query values, cookies, headers and bodies are dropped before storing | yes (file only) | **built here** (`sources/traffic.py`), channel = web |
| **Traffic files: access logs** | nginx/Apache combined or common, IIS W3C, HAProxy HTTP log, F5 request log in Apache style, or CSV (method, path, host) | endpoints with call counts, methods, status codes, first/last seen; paths templated (`/accounts/123` -> `/accounts/{id}`) | yes (file only) | **built here** (`sources/traffic.py`) |
| **Existing CAIVA data** | nothing new | inventory / EASM hosts whose name looks like an API (`api.`, `gateway.`, `openapi`, `graphql`, `/v1`) plus web assets, as "API candidates"; one-click probe reuses the p1 probe | yes, no new scanning | **built here** (`sources/candidates.py`) |
| **Developer portal / partner documentation URL** | a spec URL or a portal page URL | the spec, or OpenAPI / Swagger / Postman links on the page (same host only), each fetched with GET and added like an upload | yes, GET only, same guard | **built here** (`sources/portal.py`); a link to another host (e.g. a public Postman workspace) is listed, not fetched |
| **Manual entry + CSV** | name, base URL, domain, channel, owner, exposure, auth type, notes | the same fields; domain / channel / exposure become the person's classification | n/a | **built here** (`sources/manual.py`) |
| Host agent reading web-server configs (nginx/Apache/IIS vhosts) | nothing (agent already installed) | vhosts, locations, upstreams | yes | **deferred**: needs an agent release, and the owner rule "agent = agentless result" means the agentless side (SSH/WinRM read of the same files) must ship with it |
| Passive network traffic capture (SPAN/TAP) | a mirror port | live HTTP requests | yes | **deferred**: no inline or sniffing component is allowed in the bank; HAR / log upload covers the same ground offline |
| Dynamic mobile app analysis (emulator, instrumentation, proxy) | the app | calls the app really makes at runtime | runs the app | **deferred**: needs an emulator and executes the bank's app; static analysis (above) is the safe part |

## Limits of the built sources

- APK / IPA: 200 MB per file, 20 000 entries, 50 MB per entry read, 400 MB read in total, compression
  ratio above 200:1 refused (zip bomb), a name with `..` or an absolute path refused (zip slip). Nothing
  is written to disk. Obfuscated or encrypted strings (DexGuard, string encryption) are not seen.
- Web front-end: 1 page + up to 30 same-origin scripts, 15 MB in total, 45 s; redirects are not
  followed (a redirect could lead to another host). Script-built URLs (`base + path` at runtime) are
  found only when the pieces are literal strings.
- Traffic: 100 MB per file, 2 million lines; the same file uploaded twice does not double the counts.
- Every base URL goes through the p1 base-URL guard (no loopback, link-local, metadata, this server)
  when it is added; a host that does not resolve from CAIVA is reported as skipped.

## Categories (built here: `classify.py`, lists in `api_categories.yaml`)

- **Business domain**: accounts, payments/transfers, cards, loans/financing, customer/KYC, authentication/identity,
  notifications, reports/statements, treasury/FX, trade finance, internal/HR/back-office, partner/open banking, other.
- **Consumer channel** (an API can have several): mobile app, web/internet banking, partner/third party,
  branch/teller, ATM/POS/card switch, internal system-to-system, outbound (the bank calls others).
- **Exposure**: internet, partner only, internal, not known.
- **Data sensitivity**: PII, financial, credentials/OTP, none.

How: rules over whole words of the API name, spec title, host, base path, and each operation's path, tags,
operationId, summary, parameter and request/response field names (local `$ref`s resolved). The domain is the
best-scoring one (API-level names count 3 each, the share of operations per domain up to 6), with a confidence
(0-1) and the list of rules that matched ("why"). Channel comes first from the source (mobile app file = mobile,
web front-end / HAR = web), then from host/path/name words; a host in `outbound_hosts` is outbound; a private
address or internal name is internal. A bank adds its own domains/words with `API_CATEGORIES_EXTRA=<yaml>`.

A person can set any field per API (audited); later syncs recompute the automatic part and never change the
person's choice; "back to automatic" clears it. Risk: the domain goes to the asset's `business_function`,
sensitivity to `data_classification` / `regulated_data_type`, internet exposure to `internet_facing`, only where
nobody set them; the existing criticality score is recomputed and the API's open findings get their composite
priority recomputed by the register's own function. The Report Builder ("APIs" category) groups by domain through
`business_function`.
