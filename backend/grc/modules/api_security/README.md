# API Security (catalogue + API scan lane)

- One IT asset per API (`asset_type` / `platform_kind` "api"); its spec is in `grc_api_specs`.
  A spec upload and a gateway-read API with the same normalised base URL are one asset.
- Scans run ZAP, nuclei and Schemathesis in `ava-web-scan` (web sub-lane "api"), read-only
  (GET/HEAD/OPTIONS, allow-listed ZAP rules, named Schemathesis checks) unless the API is marked
  test environment. Marking it needs the pen-test scan permission or Administrator.
- **The calls-per-second limit is per API, not per host.** Two APIs on one host, scanned at the
  same time, each send up to their own limit.
- The base URL must resolve to an address the scanner may call (no loopback, link-local,
  multicast, cloud metadata or this server); it is checked when the API is added and again
  before each scan. That scan-start lookup is then pinned: every address must pass, the first one is
  used, each tool container gets `--add-host <host>:<ip>` and the backend's own login check and
  spec probe go to that address (real Host header + TLS SNI), so a later DNS answer cannot move the
  scan. A base URL that is a literal IP needs no pin.
- The API login is stored encrypted, reaches the scan container only as `$AVA_API_TOKEN`, and is
  removed from everything stored.

## Depth, queue, schedule

| Depth | Tools | Calls |
|---|---|---|
| basic | Spectral (spec only), ZAP, nuclei | GET/HEAD/OPTIONS |
| medium | + Schemathesis, CATS (GET/HEAD, method fuzzers skipped), ffuf, graphw00f, graphql-cop, JWT review + unsigned-JWT probe, old-version probe | GET/HEAD/OPTIONS |
| deep | + ID swap, admin paths for the lowest role, rate-limit burst (production API: only when its "Rate-limit check" setting is on, and never more than its calls/second + 2; test API: 5-50, default 20); needs two test users, else a note on the job | GET only |
| super | + write calls in every tool, CATS full, Hadrian, clairvoyance; refused unless the API is a test environment | all methods |

Read-only runs (every depth below super) also leave out any GET/HEAD/OPTIONS whose path contains a change
word (`spec_parser.CHANGE_WORDS`: create, delete, logout, transfer, pay, update, set, add, run, ... by
substring, any case) or that has an `action`/`op`/`cmd`/`command`/`method`/`do` parameter; the job note lists
them. ffuf reads the SecLists words through the same filter (`/tmp/words.txt`). Over-excluding is intended.

GraphQL on a production API: graphw00f and clairvoyance do not run (graphw00f's fingerprint sends a
`subscription {__typename}`; the job note says so); ZAP imports the read-only schema as GET queries with its fingerprinter and
method checks off (`maxMessages`). graphql-cop runs without its mutation and circular-introspection tests,
but these single requests of it are load tests and are still sent once each:
Alias Overloading (one query with 101 aliases), Array-based Query Batching (one request holding 10 queries),
Directive Overloading (one query with 10 directives), Field Duplication (one query with 500 `__typename`).

Image: lanes.yaml `web.subtypes.api.scan_image` (ava-web-scan, built from web-scan.Dockerfile with steps 7-8
and the api-node stage), no fallback to the old ava-web; `AVA_API_SCAN_IMAGE` overrides the tag for an install.
Each tool first checks it is in the image; a missing one is named on the job ("Tool not in the scan image"),
a tool that could not start too ("Tool did not run"), so an old image never silently runs fewer tools.

Rescan: every finding a scan writes or sees again gets `last_seen_scan_id = api-<job>:<depth>:<ro|rw>`. After
the scan, an open finding on the same API is closed like the web Rescan (auto_closed_fixed / SCAN_VERIFIED /
scan_rescan_not_detected; seen again = reopened) only when its tool ran cleanly this time (output, no error,
not stopped, in the image) and it was last seen at the same or a lower depth in the same mode. A tool that
printed nothing closes nothing (cannot tell "all fixed" from "did not work"); rows without the stamp stay.
A JWT finding closes only when the login its evidence names was reviewed as a JWT this time. Before the tools,
each saved login gets one GET, only from the read-only cut on every run, test environment too (never /logout,
/session/revoke, ?action=...: it would end the scan's own login), with no path or required parameter: a GET the
spec marks as secured (its own `security`, else the global one, not `security: []`) first, then one that reads
like a read (me, profile, accounts, list, status, health). None left = not proven (no "/" fallback). GraphQL: a
login-only query (me / viewer / currentUser / my... / profile, no required argument), else {__typename}, sent
as GET ?query=. A login needs a 2xx (on GraphQL with the field back); else the note says "Login check failed
(<login>: HTTP n / no answer / no data)" and nothing is closed. The same call is then sent once WITHOUT a login
(the spec is not trusted): unless that one is refused (401/403, or the field empty), the path is public and
the note says "Login could not be proven (no secured read-only path)". A GraphQL server that answers the GET
with 400/405 gives "Login could not be checked (GraphQL GET not allowed)"; on a test-environment API only it
is asked again as a POST of the same read query.
The check runs again after the tools; if a login stopped working the note says "Login stopped working during
the scan (...)" and nothing is closed. The own checks never call a logout / sign-out / revoke GET (path,
summary or operationId), not even on a test-environment super run; other write calls stay as designed.

RESTler is not in the lane (needs .NET; CATS full + Schemathesis cover the test-environment fuzzing).
Scheduled API scans run as Celery tasks on the `parsing` queue. To give them their own queue (a scan can
hold a worker slot for up to 40 min), set `AVA_API_SCAN_QUEUE=api_scans` on the backend and the worker AND
start a worker that consumes it, e.g. `celery -A grc.celery_app:celery_app worker -Q api_scans -c 2 -n
caiva-api-scans@%h`, or add it to the scheduler's list in run-scheduler.sh (`-Q parsing,celery,api_scans`). Without a worker on that queue, scheduled API scans wait forever;
unset = unchanged. Scans started from the page run in the backend, not Celery.
Every pen-test launcher (single scan, deep run, batch run, the Register's scan) hands an `api` asset to this
lane (pentest.service._api_lane_scan, called at the top of start_scan / start_deeprun): never the web scanner,
host sweep or autonomous agent. A base URL the lane refuses is a 400 from the endpoint and a failed row (with
the reason) in a batch run; an API queued behind the tenant's running API scans has no job yet (its note says so).
An "api" asset is made only here (spec upload / probe): asset create / edit / bulk edit refuse the type by hand.
When a scan ends (any way: an exception, a tool crash, a refused database write), scheduling.release in its
own session fails a job still queued/running and, for a failed scan, clears the API's queue mark, so the API
can be queued again at once. A failed scan stores no findings (one commit) and closes nothing. Every tool's
text loses NUL / C0 control characters before it is stored (runner.clean_text in scrub_rows).
Scan all / selected queues each API (a mark on the asset, not a job row, so the 45-min reaper and the restart
re-drive never touch a waiting scan); at most `max_parallel` (default 2, up to 5) run per tenant. Schedules:
per API or whole catalogue, `schedule_seconds` + `next_run_at` like discovery campaigns, Celery beat tick
`api-scan-scheduled-fan-out` every 5 min, one Celery task per scan on the parsing queue.
One API scan holds a parsing-queue worker slot for up to 40 min; keep max_parallel at 2 or less until
API scans get a dedicated queue (later). A job is claimed with an atomic queued->running UPDATE, so a job
the 45-min reaper already failed never runs; backend restarts leave API jobs to the worker.

## Known limits

- Real-tools lab run (2026-12-21, OWASP VAmPI on an internal docker network, ZAP 2.17.0, nuclei
  v3.11.1, Schemathesis 3.39.16): read-only mode sent 140 requests, all GET; test-environment mode
  sent GET + POST. The login token was in no tool output, work file or `ps -ef` sample. Only the
  OpenAPI path was run; the GraphQL path (ZAP only) has not been run for real.
