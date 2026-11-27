# Ported from Avacom (avacom/rca/evidence_links.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Links from an evidence item to the tool it came from, and the query to run there again.

Every evidence source notes the queries it was sent (``EvidenceProviderMixin.add_evidence_query``); the
bundle holds them with each source's window, and each pattern, series and record names the providers it came
from (``provider_ids`` or ``provider_id``), with the query part of its records' reference (a series' own
PromQL, for example). What the drill-down fetched names its call (D..), which holds its own sources.

A link is built when the evidence is read, from two things only: the provider's configured address, which
must be https without credentials, and the stored query. Nothing in a log line or an alert ends up in a link's
address. Every part is encoded. A provider without an address AVACOM can link to (Elastic, which has no Kibana
address configured; Splunk without its Splunk Web address) still offers its query to copy. Evidence collected
before queries were kept has no links.

Links and queries name internal hosts, indexes and datasources: the API adds them only for readers who may
query the sources themselves (``write:providers``), and takes the queries out for everyone else.
"""

import datetime
import json
import logging
import re
from typing import Callable
from urllib.parse import quote, urlencode, urlsplit

from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

logger = logging.getLogger(__name__)

PAD = datetime.timedelta(minutes=5)       # around an item's own time, so its first and last lines show
MAX_LINKS = 3                             # per item
MAX_URL_CHARS = 6000                      # longer addresses are refused by proxies: the query is offered to copy
UTC = datetime.timezone.utc
METRIC_LANGUAGES = {"promql", "dynatrace-metrics", "msn"}
LOG_LANGUAGES = {"logql", "spl", "elasticsearch", "dynatrace-logs", "dynatrace-events", "sql", "msn"}
TOOL_NAMES = {"prometheus": "Prometheus", "grafana": "Grafana", "dynatrace": "Dynatrace", "splunk": "Splunk",
              "elastic": "Elastic", "snowflake": "Snowflake", "msn": "AVACOM"}
# the configuration field that holds the address people open, per provider type
BASE_FIELDS = {"prometheus": "url", "grafana": "host", "dynatrace": "environment_id", "splunk": "web_url"}
_SNOWSIGHT_PART = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_HOSTNAME = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*")
# a metric key at the start of a selector: builtin:host.disk.usedPct, or a custom key; its transformations follow
_DYNATRACE_KEY = re.compile(r"(?:(?:builtin|ext|calc|func|dsfm|legacy):)?[A-Za-z][\w.-]{0,250}")


# --- addresses ---------------------------------------------------------------------------------------------
def safe_base(url) -> str | None:
    """The address as a link base: https, a host name or address, no credentials, query or fragment; None
    otherwise. A backslash or an escape is refused: a browser and Python would not read the same host."""
    if not isinstance(url, str) or not url.strip() or any(c.isspace() or ord(c) < 32 or c in "\\%" for c in url.strip()):
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port  # raises for a port that is not a number
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment or "@" in parts.netloc:
        return None
    hostname = parts.hostname
    if ":" in hostname:  # IPv6, written in brackets in an address
        hostname = f"[{hostname}]"
    elif not _HOSTNAME.fullmatch(hostname):
        return None
    return f"https://{hostname}{f':{port}' if port else ''}{parts.path.rstrip('/')}"


def _dynatrace_base(environment) -> str | None:
    try:
        from grc.modules.helpdesk_native.rca.compat.providers import environment_api_url

        return safe_base(environment_api_url(str(environment)))
    except Exception:  # not an environment it can name
        return None


def snowsight_base(account, host=None) -> str | None:
    """Snowsight for an account: orgname-accountname, or a locator with its region; None for PrivateLink."""
    if host or not isinstance(account, str):
        return None
    account = re.sub(r"\.snowflakecomputing\.com$", "", account.strip().lower())
    if "." in account:  # locator.region[.cloud]
        locator, region = account.split(".", 1)
        org, name = region, locator
    elif "-" in account:
        org, name = account.split("-", 1)
    else:
        return None
    if not all(_SNOWSIGHT_PART.fullmatch(part.replace(".", "-")) for part in (org, name)):
        return None
    return f"https://app.snowflake.com/{quote(org, safe='.-')}/{quote(name, safe='_-')}"


def provider_bases(providers) -> dict[str, dict]:
    """provider id -> its type, name and link base, from installed providers (``details`` holds the
    configuration). Only the field people open is read; nothing else leaves this function."""
    bases = {}
    for provider in providers:
        details = getattr(provider, "details", None) or {}
        config = details.get("authentication") if isinstance(details.get("authentication"), dict) else details
        kind = getattr(provider, "type", "")
        if kind == "dynatrace":
            base = _dynatrace_base(config.get("environment_id"))
        elif kind == "snowflake":
            base = snowsight_base(config.get("account"), config.get("host"))
        else:
            base = safe_base(config.get(BASE_FIELDS.get(kind, ""))) if kind in BASE_FIELDS else None
            if kind == "prometheus" and base and "/api/" in f"{urlsplit(base).path}/":
                base = None  # an API prefix (Grafana Cloud's .../api/prom): no graph page behind it
        bases[str(provider.id)] = {"type": kind, "name": details.get("name"), "base": base}
    return bases


# --- one link per tool ---------------------------------------------------------------------------------------
def _ms(moment: datetime.datetime) -> int:
    return int(moment.timestamp() * 1000)


def _prometheus(base: str, query: dict, start, end) -> str:
    seconds = max(60, int((end - start).total_seconds()))
    moment = end.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    return f"{base}/graph?" + urlencode({"g0.expr": query["text"], "g0.tab": "0", "g0.range_input": f"{seconds}s",
                                          "g0.end_input": moment, "g0.moment_input": moment})


def _grafana(base: str, query: dict, start, end) -> str | None:
    uid = query.get("datasource")
    if not uid:
        return None
    pane = {"datasource": uid, "queries": [{"refId": "A", "expr": query["text"], "datasource": {"uid": uid}}],
            "range": {"from": str(_ms(start)), "to": str(_ms(end))}}
    return f"{base}/explore?" + urlencode({"schemaVersion": "1", "orgId": "1",
                                            "panes": json.dumps({"evidence": pane}, separators=(",", ":"))})


def _dynatrace(base: str, query: dict, start, end) -> str | None:
    timeframe = f"c_{_ms(start)}_{_ms(end)}"
    if query["language"] == "dynatrace-logs":
        return f"{base}/ui/log-monitoring?" + urlencode({"gtf": timeframe, "query": query["text"]})
    if query["language"] == "dynatrace-metrics":
        key = _DYNATRACE_KEY.match(query["text"].strip())
        return f"{base}/ui/metrics/{quote(key.group(0), safe='')}?" + urlencode({"gtf": timeframe}) if key else None
    return None


def _splunk(base: str, query: dict, start, end) -> str:
    text = query["text"].strip()
    search = text if text.startswith(("search ", "|")) else f"search {text}"
    return f"{base}/en-US/app/search/search?" + urlencode(
        {"q": search, "earliest": str(int(start.timestamp())), "latest": str(int(end.timestamp()))})


def _snowflake(base: str, query: dict, start, end, item: dict | None = None) -> str:
    query_id = ((item or {}).get("reference") or {}).get("query_id")
    if isinstance(query_id, str) and re.fullmatch(r"[0-9a-fA-F-]{8,64}", query_id):
        return f"{base}/#/compute/history/queries/{quote(query_id, safe='-')}/detail"
    return f"{base}/#/compute/history/queries"


def _avacom(provider_id: str, query: dict, start, end) -> str | None:
    """MSN has no search page of its own: AVACOM's evidence viewer asks it the same question."""
    try:
        asked = json.loads(query["text"])
    except (ValueError, TypeError):
        return None
    if not isinstance(asked, dict):
        return None

    def names(key: str) -> list[str]:
        values = asked.get(key)
        return [str(v) for v in values] if isinstance(values, list) else []

    if not (names("host") or names("service") or names("user")):  # a search by text alone: the viewer asks by names
        return None
    # each name its own parameter: a name may hold a comma
    fields = {"provider": provider_id, "start": start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
              "end": end.astimezone(UTC).isoformat().replace("+00:00", "Z"), "host": names("host"),
              "service": names("service"), "user": names("user"), "text": asked.get("text") or ""}
    return "/evidence?" + urlencode({key: value for key, value in fields.items() if value}, doseq=True)


BUILDERS: dict[str, Callable] = {"prometheus": _prometheus, "grafana": _grafana, "dynatrace": _dynatrace,
                                 "splunk": _splunk, "snowflake": _snowflake}


# --- links for each item -----------------------------------------------------------------------------------
def _moment(value) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def _span(item: dict, kind: str) -> tuple:
    """The item's own time, padded."""
    if kind == "metrics":
        first, last = (item.get("first") or {}).get("at"), (item.get("last") or {}).get("at")
    elif kind == "patterns":
        first, last = item.get("first_seen"), item.get("last_seen")
    else:
        first = last = item.get("timestamp")
    start, end = _moment(first), _moment(last)
    return (start - PAD, end + PAD) if start and end else (None, None)


def _queries(source: dict, item: dict, kind: str) -> list[dict]:
    """The source's queries that can show this item: its own (a series' PromQL) first, else those of its kind."""
    wanted = METRIC_LANGUAGES if kind == "metrics" else LOG_LANGUAGES
    queries = [q for q in source.get("queries") or [] if isinstance(q, dict) and isinstance(q.get("text"), str)
               and q.get("language") in wanted and not q.get("truncated")
               and (q["language"] != "msn" or _msn_measures(q) == (kind == "metrics"))]
    reference = item.get("reference") or {}
    if kind != "metrics" and source.get("provider_type") == "dynatrace":  # an event, or a log line
        language = "dynatrace-events" if reference.get("eventId") else "dynatrace-logs"
        queries = [q for q in queries if q["language"] == language]
    own = reference.get("expr") or reference.get("metricSelector")
    if own:
        exact = [q for q in queries if q["text"] == own]
        if exact:
            return exact
        language = "dynatrace-metrics" if reference.get("metricSelector") else (
            "logql" if kind != "metrics" and source.get("provider_type") == "grafana" else "promql")
        return [{"language": language, "text": own, "datasource": reference.get("datasource")}]
    if reference.get("view"):
        same = [q for q in queries if q.get("view") == reference["view"]]
        return same or queries
    return _naming(queries, item)


def _naming(queries: list[dict], item: dict) -> list[dict]:
    """Of MSN's questions (the incident's own, the services it depends on), those that name the item's host or
    service: another one cannot show it. All of them when none does."""
    names = {str(name).lower() for name in [item.get("host"), item.get("service"), *(item.get("hosts") or []),
                                            *(item.get("services") or [])] if name}

    def names_it(query: dict) -> bool:
        try:
            asked = json.loads(query["text"])
        except (ValueError, TypeError):
            return False
        return isinstance(asked, dict) and bool(names & {str(name).lower() for field in ("host", "service")
                                                         for name in asked.get(field) or []})

    named = [query for query in queries if query.get("language") == "msn" and names_it(query)]
    return named or queries


def _msn_measures(query: dict) -> bool:
    """MSN is asked twice: for measurements (category performance) and for everything else."""
    try:
        asked = json.loads(query["text"])
    except (ValueError, TypeError):
        return False
    return isinstance(asked, dict) and "performance" in (asked.get("category") or [])


def _sources(evidence: dict) -> tuple[dict, dict]:
    """provider id -> its source, for the first collection and for each drill-down call."""
    first = {s.get("provider_id"): s for s in evidence.get("sources") or [] if isinstance(s, dict)}
    drilldown = evidence.get("drilldown") if isinstance(evidence.get("drilldown"), dict) else {}
    calls = {call.get("id"): {s.get("provider_id"): s for s in call.get("sources") or [] if isinstance(s, dict)}
             for call in drilldown.get("calls") or [] if isinstance(call, dict)}
    return first, calls


def _copy_text(query: dict) -> str:
    """The query as a reader runs it: with the index it searched, the values bound to it, the entities it
    was asked for."""
    text, language = query["text"], query.get("language")
    if language == "elasticsearch" and query.get("index"):
        return f"GET {query['index']}/_search\n{text}"  # as Kibana Dev Tools takes it
    if language == "sql" and query.get("values"):
        values = ", ".join("'" + str(value).replace("'", "''") + "'" for value in query["values"])
        return f"{text}\n-- bound to the ? placeholders, in order: {values}"
    if language == "dynatrace-metrics" and query.get("entitySelector"):
        return f"metricSelector={text}\nentitySelector={query['entitySelector']}"
    return text


def _link(provider_id: str, source: dict, query: dict, bases: dict, start, end, item: dict) -> dict:
    found = bases.get(provider_id) or {}
    kind = source.get("provider_type") or found.get("type") or ""
    url = None
    try:
        if kind == "msn":
            url = _avacom(provider_id, query, start, end)
        elif found.get("base") and kind in BUILDERS:
            build = BUILDERS[kind]
            url = build(found["base"], query, start, end, item) if kind == "snowflake" else \
                build(found["base"], query, start, end)
    except Exception:  # a query it cannot turn into a link is still offered to copy
        logger.warning("could not build an evidence link", extra={"provider_type": kind})
    # MSN opens AVACOM's own viewer, whatever the provider is called
    tool = TOOL_NAMES["msn"] if kind == "msn" else found.get("name") or TOOL_NAMES.get(kind, kind or "the source")
    return {"provider_id": provider_id, "provider_type": kind, "tool": tool,
            "url": url if url and len(url) <= MAX_URL_CHARS else None, "language": query.get("language"),
            "query": _copy_text(query)}


def storable(queries, masks: tuple[str, ...] = ()) -> list[dict]:
    """The queries a stored bundle may hold: one that masking would change (a secret, a card number or an IBAN in
    the text searched for) is left out. Email addresses stay: user names are held unmasked everywhere in the
    bundle (its entities, each record's user), and a bank's users are often named by theirs."""
    redact = Redactor(skip=("email",), extra=masks)
    kept = []
    for query in queries or []:
        whole = json.dumps(query, sort_keys=True, default=str)
        if redact.text(whole) == whole:
            kept.append(query)
    return kept


def linked_providers(evidence) -> set[str]:
    """The providers whose queries the bundle holds: only their configuration is read for links, and none
    for evidence collected before queries were kept."""
    if not isinstance(evidence, dict):
        return set()
    first, calls = _sources(evidence)
    return {str(provider_id) for sources in (first, *calls.values()) for provider_id, source in sources.items()
            if provider_id and isinstance(source, dict) and source.get("queries")}


def item_links(evidence: dict, bases: dict) -> dict[str, list[dict]]:
    """item id -> how to open it in its tool, and its query to copy. Items without stored queries get none."""
    if not isinstance(evidence, dict):
        return {}
    first, calls = _sources(evidence)
    links: dict[str, list[dict]] = {}
    for kind in ("patterns", "metrics", "records"):
        for item in evidence.get(kind) or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            sources = calls.get(item.get("drilldown"), {}) if item.get("drilldown") else first
            providers = item.get("provider_ids") or ([item["provider_id"]] if item.get("provider_id") else [])
            start, end = _span(item, kind)
            found = []
            for provider_id in providers:
                source = sources.get(provider_id)
                if not source:
                    continue
                window = (start or _moment(source.get("start")), end or _moment(source.get("end")))
                if not all(window):
                    continue
                found += [_link(provider_id, source, query, bases, *window, item)
                          for query in _queries(source, item, kind)]
            if found:
                links[item["id"]] = found[:MAX_LINKS]
    return links


def with_links(evidence: dict, bases: dict) -> dict:
    """The bundle with ``links`` added, for readers who may query the sources; as it was when it has none
    (evidence collected before queries were kept)."""
    links = item_links(evidence, bases) if isinstance(evidence, dict) else {}
    return {**evidence, "links": links} if links else evidence


def without_queries(evidence: dict) -> dict:
    """The bundle without the queries, the query parts of references and any links, for every other reader."""
    if not isinstance(evidence, dict):
        return evidence

    def plain(item):
        return {k: v for k, v in item.items() if k != "reference"} if isinstance(item, dict) else item

    return {**{key: value for key, value in evidence.items() if key != "links"},
            **({"sources": [{k: v for k, v in s.items() if k != "queries"} if isinstance(s, dict) else s
                            for s in evidence["sources"]]} if isinstance(evidence.get("sources"), list) else {}),
            **{kind: [plain(item) for item in evidence[kind]] for kind in ("patterns", "records", "metrics")
               if isinstance(evidence.get(kind), list)}}
