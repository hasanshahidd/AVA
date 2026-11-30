"""Script reports: the reporting views and the read-only SQL check (pure, no DB).

An admin writes a SELECT over the ``rpt_hd_*`` views below. Before anything reaches the database the text
is checked here, token by token:

* one statement that starts with SELECT or WITH (one trailing ``;`` is allowed);
* no comments, no dollar-quoted / escape (E'') / Unicode (U&) strings, no backslashes;
* no write or session keyword (INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, GRANT, COPY, CALL, DO,
  EXECUTE, INTO, SET, TABLE (the ``(TABLE x)`` shorthand reads a table without FROM), ...), no ``pg_`` / ``lo_`` / ``grc_`` name, no dblink / set_config / current_setting;
* every function call is on a short allowlist (count, sum, date_trunc, coalesce, ...), so functions that
  run SQL from a string (query_to_xml, ts_stat, ...) never pass;
* every table after FROM / JOIN / a FROM-list comma is an allowed view or a CTE the query defines, never a
  schema-qualified name or a function.

This is the first wall. The run itself (script_reports.py) adds the others: a READ ONLY transaction, a
15-second statement timeout, a row cap, and the ``ava_hd_report`` role that can read the views only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_SQL = 20000
MAX_TOKENS = 6000


class ScriptSqlError(ValueError):
    """A query the check refuses. The message is written for the person who typed the query."""


# --- the views ---------------------------------------------------------------------------------------------
# name -> (label, [(column, description)], SELECT body). ``{tid}`` is the tenant id (an int from the DB).
# Safe columns only: no message bodies, descriptions, notes, contacts' phones, secrets or tokens.
VIEWS: dict[str, tuple[str, list[tuple[str, str]], str]] = {
    "rpt_hd_tickets": ("Tickets", [
        ("ticket_id", "Ticket number"), ("subject", "Subject line"),
        ("process", "incident, service_request, problem, change or question"),
        ("status", "Status label"), ("status_category", "Open, Paused or Resolved"),
        ("priority", "Priority name, e.g. P2 – High"), ("ticket_type", "Ticket type"),
        ("department", "Intake department"), ("team", "Assigned team"),
        ("assigned_agent", "Assigned agent's email"), ("requester", "Requester's email"),
        ("impact", "low, medium or high"), ("urgency", "low, medium or high"),
        ("sla_status", "SLA agreement status"), ("is_major", "Major incident (true/false)"),
        ("via_portal", "Raised in the portal (true/false)"), ("request_category", "Service request category"),
        ("resolution_code", "Resolution code"), ("feedback_rating", "Feedback rating, 0 to 1"),
        ("first_response_seconds", "Working seconds to first response"),
        ("resolution_seconds", "Working seconds to resolution"),
        ("created_at", "Created (UTC)"), ("first_responded_at", "First response (UTC)"),
        ("resolved_at", "Resolved (UTC)"), ("modified_at", "Last change (UTC)"),
        ("ci_id", "Primary configuration item id"), ("business_service_id", "Business service id"),
    ], """SELECT t.id AS ticket_id, t.subject, t.process, s.label_agent AS status, t.status_category,
       COALESCE(p.name, p.level) AS priority, ty.name AS ticket_type, d.name AS department, tm.name AS team,
       t.assigned_agent, t.raised_by AS requester, t.impact, t.urgency, t.agreement_status AS sla_status,
       COALESCE(t.is_major, false) AS is_major, COALESCE(t.via_customer_portal, false) AS via_portal,
       t.request_category, t.resolution_code, t.feedback_rating,
       t.first_response_time AS first_response_seconds, t.resolution_time AS resolution_seconds,
       t.created_at, t.first_responded_on AS first_responded_at, t.resolution_date AS resolved_at,
       t.updated_at AS modified_at, t.ci_id, t.business_service_id
FROM grc_hd_ticket t
LEFT JOIN grc_hd_ticket_status s ON s.id = t.status_id
LEFT JOIN grc_hd_ticket_priority p ON p.id = t.priority_id
LEFT JOIN grc_hd_ticket_type ty ON ty.id = t.ticket_type_id
LEFT JOIN grc_hd_department d ON d.id = t.department_id
LEFT JOIN grc_teams tm ON tm.id = t.agent_group_id
WHERE t.tenant_id = {tid}"""),
    "rpt_hd_sla": ("SLA", [
        ("ticket_id", "Ticket number"), ("process", "Ticket process"), ("priority", "Priority name"),
        ("sla_name", "Service level agreement"), ("sla_status", "SLA agreement status"),
        ("response_due", "First response due (UTC)"), ("first_responded_at", "First response (UTC)"),
        ("response_met", "First response on time (true/false, empty = not yet)"),
        ("resolution_due", "Resolution due (UTC)"), ("resolved_at", "Resolved (UTC)"),
        ("resolution_met", "Resolved on time (true/false, empty = not yet)"),
        ("hold_seconds", "Total time on hold, seconds"), ("team", "Assigned team"),
        ("assigned_agent", "Assigned agent's email"), ("created_at", "Created (UTC)"),
    ], """SELECT t.id AS ticket_id, t.process, COALESCE(p.name, p.level) AS priority, a.service_level AS sla_name,
       t.agreement_status AS sla_status, t.response_by AS response_due, t.first_responded_on AS first_responded_at,
       CASE WHEN t.first_responded_on IS NULL OR t.response_by IS NULL THEN NULL
            ELSE t.first_responded_on <= t.response_by END AS response_met,
       t.resolution_by AS resolution_due, t.resolution_date AS resolved_at,
       CASE WHEN t.resolution_date IS NULL OR t.resolution_by IS NULL THEN NULL
            ELSE t.resolution_date <= t.resolution_by END AS resolution_met,
       t.total_hold_time AS hold_seconds, tm.name AS team, t.assigned_agent, t.created_at
FROM grc_hd_ticket t
LEFT JOIN grc_hd_ticket_priority p ON p.id = t.priority_id
LEFT JOIN grc_hd_service_level_agreement a ON a.id = t.sla_id
LEFT JOIN grc_teams tm ON tm.id = t.agent_group_id
WHERE t.tenant_id = {tid}"""),
    "rpt_hd_agents": ("Agents", [
        ("agent_email", "Agent's sign-in email"), ("agent_name", "Display name"),
        ("is_active", "Active agent (true/false)"), ("availability", "Current availability"),
        ("open_tickets", "Tickets assigned and not resolved"), ("resolved_tickets", "Tickets assigned and resolved"),
        ("created_at", "Became an agent (UTC)"),
    ], """SELECT a."user" AS agent_email, a.agent_name, COALESCE(a.is_active, false) AS is_active, a.availability,
       (SELECT count(*) FROM grc_hd_ticket t WHERE t.tenant_id = {tid} AND t.assigned_agent = a."user"
          AND COALESCE(t.status_category, '') <> 'Resolved') AS open_tickets,
       (SELECT count(*) FROM grc_hd_ticket t WHERE t.tenant_id = {tid} AND t.assigned_agent = a."user"
          AND t.status_category = 'Resolved') AS resolved_tickets,
       a.created_at
FROM grc_hd_agent a
WHERE a.tenant_id = {tid}"""),
    "rpt_hd_changes": ("Changes", [
        ("ticket_id", "Change number"), ("subject", "Subject line"), ("change_type", "standard, normal or emergency"),
        ("change_risk", "Risk level"), ("approval_state", "draft, pending_approval, approved, scheduled, ..."),
        ("planned_start", "Planned start (UTC)"), ("planned_end", "Planned end (UTC)"),
        ("approved_by", "Approver's email"), ("approved_at", "Approved (UTC)"),
        ("has_review", "Post-implementation review recorded (true/false)"), ("status", "Status label"),
        ("priority", "Priority name"), ("team", "Assigned team"), ("ci_id", "Primary configuration item id"),
        ("business_service_id", "Business service id"), ("origin_ticket_id", "Incident/problem it came from"),
        ("created_at", "Created (UTC)"),
    ], """SELECT t.id AS ticket_id, t.subject, t.change_type, t.change_risk, COALESCE(t.approval_state, 'draft') AS approval_state,
       t.planned_start, t.planned_end, t.approved_by, t.approved_at, (t.pir IS NOT NULL) AS has_review,
       s.label_agent AS status, COALESCE(p.name, p.level) AS priority, tm.name AS team, t.ci_id,
       t.business_service_id, t.origin_ticket_id, t.created_at
FROM grc_hd_ticket t
LEFT JOIN grc_hd_ticket_status s ON s.id = t.status_id
LEFT JOIN grc_hd_ticket_priority p ON p.id = t.priority_id
LEFT JOIN grc_teams tm ON tm.id = t.agent_group_id
WHERE t.tenant_id = {tid} AND t.process = 'change'"""),
    "rpt_hd_problems": ("Problems", [
        ("ticket_id", "Problem number"), ("subject", "Subject line"), ("status", "Status label"),
        ("status_category", "Open, Paused or Resolved"), ("priority", "Priority name"),
        ("known_error", "Known error (true/false)"), ("linked_incident_ids", "Linked incident numbers (JSON list)"),
        ("team", "Assigned team"), ("assigned_agent", "Assigned agent's email"), ("ci_id", "Primary configuration item id"),
        ("created_at", "Created (UTC)"), ("resolved_at", "Resolved (UTC)"),
    ], """SELECT t.id AS ticket_id, t.subject, s.label_agent AS status, t.status_category,
       COALESCE(p.name, p.level) AS priority, COALESCE(t.known_error, false) AS known_error, t.linked_incident_ids,
       tm.name AS team, t.assigned_agent, t.ci_id, t.created_at, t.resolution_date AS resolved_at
FROM grc_hd_ticket t
LEFT JOIN grc_hd_ticket_status s ON s.id = t.status_id
LEFT JOIN grc_hd_ticket_priority p ON p.id = t.priority_id
LEFT JOIN grc_teams tm ON tm.id = t.agent_group_id
WHERE t.tenant_id = {tid} AND t.process = 'problem'"""),
    "rpt_hd_contracts": ("Contracts", [
        ("contract_id", "Contract id"), ("reference", "Contract number"), ("title", "Title"),
        ("kind", "customer, internal or supplier"), ("contract_type", "support, maintenance, ..."),
        ("supplier_name", "Supplier"), ("status", "draft, active or terminated"),
        ("start_date", "Start (UTC)"), ("end_date", "End (UTC), empty = open-ended"),
        ("auto_renew", "Renews automatically (true/false)"), ("notice_days", "Renewal notice, days"),
        ("contract_value", "Value"), ("currency", "Currency"), ("hours_total", "Support hours per period"),
        ("hours_period", "one_off, monthly or yearly"), ("po_number", "Purchase order number"),
        ("created_at", "Created (UTC)"),
    ], """SELECT c.id AS contract_id, c.reference, c.title, c.kind, c.contract_type, c.supplier_name, c.status,
       c.start_date, c.end_date, c.auto_renew, c.notice_days, c.value AS contract_value, c.currency,
       c.hours_total, c.hours_period, c.po_number, c.created_at
FROM grc_contracts c
WHERE c.tenant_id = {tid}"""),
}


def view_sql(name: str, tid: int) -> str:
    """The CREATE VIEW body for one view, the tenant id baked in as an integer."""
    return VIEWS[name][2].replace("{tid}", str(int(tid)))


# --- tokens ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Tok:
    kind: str    # word | qident | str | num | op | semi
    value: str   # word: lower-case; qident: exactly as quoted; op: the character


_WORD = re.compile(r"[^\W\d]\w*", re.UNICODE)
_NUM = re.compile(r"\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?")


def tokenize(sql: str) -> list[Tok]:
    """Tokens of the query, string contents kept out of the keyword checks. Refuses what can hide text from
    this scanner: comments, dollar quoting, escape / Unicode strings and backslashes."""
    out: list[Tok] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif c == "'":
            j = i + 1
            while True:
                k = sql.find("'", j)
                if k < 0:
                    raise ScriptSqlError("A text value is missing its closing quote (').")
                if k + 1 < n and sql[k + 1] == "'":
                    j = k + 2
                    continue
                break
            out.append(Tok("str", sql[i + 1:k]))
            i = k + 1
        elif c == '"':
            j = i + 1
            while True:
                k = sql.find('"', j)
                if k < 0:
                    raise ScriptSqlError('A quoted name is missing its closing quote (").')
                if k + 1 < n and sql[k + 1] == '"':
                    j = k + 2
                    continue
                break
            name = sql[i + 1:k].replace('""', '"')
            if not name:
                raise ScriptSqlError("A quoted name is empty.")
            out.append(Tok("qident", name))
            i = k + 1
        elif sql.startswith("--", i) or sql.startswith("/*", i):
            raise ScriptSqlError("Comments (-- or /* */) are not allowed in script reports. Remove them and try again.")
        elif c == "$":
            raise ScriptSqlError("The $ character (dollar quoting or parameters) is not allowed in script reports.")
        elif c == "\\":
            raise ScriptSqlError("Backslashes are not allowed in script reports.")
        elif c == ";":
            out.append(Tok("semi", ";"))
            i += 1
        elif c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            m = _NUM.match(sql, i)
            out.append(Tok("num", m.group(0)))
            i = m.end()
        else:
            m = _WORD.match(sql, i)
            if m:
                word = m.group(0).lower()
                nxt = sql[m.end():m.end() + 1]
                if word == "e" and nxt == "'":
                    raise ScriptSqlError("Escape strings (E'...') are not allowed. Write the text in plain quotes.")
                if word == "u" and nxt == "&":
                    raise ScriptSqlError("Unicode escape strings (U&'...') are not allowed.")
                out.append(Tok("word", word))
                i = m.end()
            else:
                out.append(Tok("op", c))
                i += 1
        if len(out) > MAX_TOKENS:
            raise ScriptSqlError("The query is too long. Split it into smaller reports.")
    return out


# --- what may appear -----------------------------------------------------------------------------------------
FORBIDDEN_WORDS = frozenset("""
insert update delete drop alter create grant revoke copy call do execute exec truncate merge into lock
vacuum reindex cluster refresh listen notify unlisten prepare deallocate discard reset set show comment
security load import checkpoint begin commit rollback savepoint release abort transaction session
table
""".split())
FORBIDDEN_NAMES = ("dblink", "set_config", "current_setting")
FORBIDDEN_PREFIXES = ("pg_", "lo_", "grc_", "information_schema")

# Keywords that may be followed by "(" (they are not function calls).
PAREN_KEYWORDS = frozenset("""
select from join on using where and or not in exists any all some as over filter within group by order
having when then else case union intersect except values lateral distinct limit offset between like ilike
is null with recursive materialized partition rows range groups preceding following unbounded current row
array cast extract position substring trim overlay grouping rollup cube sets asc desc nulls first last
interval numeric decimal varchar char character varying timestamp time bit float
""".split())

ALLOWED_FUNCTIONS = frozenset("""
count sum avg min max coalesce nullif greatest least round ceil ceiling floor abs trunc mod power sqrt sign
lower upper length char_length initcap btrim ltrim rtrim substr replace concat concat_ws left right
split_part strpos lpad rpad reverse to_char to_date to_timestamp to_number date_trunc date_part age now
justify_days justify_hours justify_interval make_date make_timestamp make_interval date_bin timezone
string_agg array_agg array_length array_to_string unnest bool_and bool_or every percentile_cont
percentile_disc mode stddev stddev_pop stddev_samp variance var_pop var_samp corr row_number rank
dense_rank ntile lag lead first_value last_value nth_value cume_dist percent_rank width_bucket
""".split())

_CLAUSE_END = frozenset("""
where group order having limit offset union intersect except window fetch for returning
""".split())
_JOINERS = frozenset("join inner left right full outer cross natural on using".split())
_FROM_ARG_FUNCS = frozenset("extract substring trim overlay position".split())


@dataclass
class Checked:
    sql: str                                   # the query without its trailing ';'
    views: list[str] = field(default_factory=list)
    ctes: list[str] = field(default_factory=list)


def _is_name(t: Tok) -> bool:
    return t.kind in ("word", "qident")


def _skip_parens(toks: list[Tok], i: int) -> int:
    """Index just after the ')' closing the '(' at i."""
    depth = 0
    for j in range(i, len(toks)):
        if toks[j].kind == "op" and toks[j].value == "(":
            depth += 1
        elif toks[j].kind == "op" and toks[j].value == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    raise ScriptSqlError("A bracket ( is never closed.")


def _ctes(toks: list[Tok]) -> list[str]:
    """Names the query's WITH clauses define (WITH [RECURSIVE] name [(cols)] AS [NOT] [MATERIALIZED] (...), ...)."""
    names: list[str] = []
    for i, t in enumerate(toks):
        if not (t.kind == "word" and t.value == "with"):
            continue
        j = i + 1
        if j < len(toks) and toks[j].kind == "word" and toks[j].value in ("time", "ordinality", "ties"):
            continue  # "timestamp with time zone", "with ordinality", "fetch ... with ties"
        if j < len(toks) and toks[j].kind == "word" and toks[j].value == "recursive":
            j += 1
        while True:
            if j >= len(toks) or not _is_name(toks[j]):
                raise ScriptSqlError("The WITH clause could not be read: write WITH name AS (SELECT ...).")
            names.append(toks[j].value)
            j += 1
            if j < len(toks) and toks[j].kind == "op" and toks[j].value == "(":
                j = _skip_parens(toks, j)
            if j >= len(toks) or toks[j].kind != "word" or toks[j].value != "as":
                raise ScriptSqlError("The WITH clause could not be read: write WITH name AS (SELECT ...).")
            j += 1
            while j < len(toks) and toks[j].kind == "word" and toks[j].value in ("not", "materialized"):
                j += 1
            if j >= len(toks) or toks[j].kind != "op" or toks[j].value != "(":
                raise ScriptSqlError("The WITH clause could not be read: write WITH name AS (SELECT ...).")
            j = _skip_parens(toks, j)
            if j < len(toks) and toks[j].kind == "op" and toks[j].value == ",":
                j += 1
                continue
            break
    return names


def _check_names(toks: list[Tok], ctes: set) -> None:
    for i, t in enumerate(toks):
        if not _is_name(t):
            continue
        low = t.value.lower()
        if t.kind == "word" and low in FORBIDDEN_WORDS:
            raise ScriptSqlError(f"Script reports only read data: '{low.upper()}' is not allowed.")
        if any(low.startswith(p) for p in FORBIDDEN_PREFIXES) or any(x in low for x in FORBIDDEN_NAMES):
            raise ScriptSqlError(f"'{t.value}' is not allowed in script reports. Read from the report views listed.")
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if not (nxt and nxt.kind == "op" and nxt.value == "("):
            continue
        prev = toks[i - 1] if i else None
        if t.kind == "qident":
            if t.value in ctes:
                continue
            raise ScriptSqlError(f'"{t.value}"(...) is not allowed: call functions by their plain name.')
        if low in PAREN_KEYWORDS or low in ALLOWED_FUNCTIONS or low in ctes:
            continue
        if prev and prev.kind == "word" and prev.value == "as":
            continue  # an alias with a column list: ... AS v(a, b)
        raise ScriptSqlError(f"The function {low}() is not allowed in script reports.")


def _paren_owner(toks: list[Tok], i: int) -> str | None:
    """The word just before the innermost '(' that is still open at token i."""
    depth = 0
    for j in range(i - 1, -1, -1):
        t = toks[j]
        if t.kind == "op" and t.value == ")":
            depth += 1
        elif t.kind == "op" and t.value == "(":
            if depth == 0:
                return toks[j - 1].value if j and toks[j - 1].kind == "word" else None
            depth -= 1
    return None


def _from_item(toks: list[Tok], j: int, allowed: set, ctes: set, used: list) -> int:
    """Check the FROM / JOIN item at j; return the index just after it (and its alias)."""
    if j < len(toks) and toks[j].kind == "word" and toks[j].value == "lateral":
        j += 1
    if j >= len(toks):
        raise ScriptSqlError("FROM or JOIN must be followed by a report view.")
    t = toks[j]
    if t.kind == "op" and t.value == "(":
        inner = toks[j + 1] if j + 1 < len(toks) else None
        if not (inner and inner.kind == "word" and inner.value in ("select", "with", "values")):
            _from_item(toks, j + 1, allowed, ctes, used)  # a bracketed join: (a JOIN b ON ...)
        j = _skip_parens(toks, j)
    elif _is_name(t):
        name = t.value if t.kind == "qident" else t.value.lower()
        nxt = toks[j + 1] if j + 1 < len(toks) else None
        if nxt and nxt.kind == "op" and nxt.value == ".":
            raise ScriptSqlError(f"'{t.value}.…' is not allowed: read the report views by their plain name.")
        if nxt and nxt.kind == "op" and nxt.value == "(":
            raise ScriptSqlError(f"Reading from {t.value}(...) is not allowed: read from the report views listed.")
        if name not in allowed and name not in ctes:
            raise ScriptSqlError(f"'{t.value}' is not a report view. Use one of: {', '.join(sorted(allowed))}.")
        if name in allowed and name not in used:
            used.append(name)
        j += 1
    else:
        raise ScriptSqlError("FROM or JOIN must be followed by a report view.")
    # optional alias, with an optional column list
    if j < len(toks) and toks[j].kind == "word" and toks[j].value == "as":
        j += 1
    if j < len(toks) and _is_name(toks[j]) and not (
            toks[j].kind == "word" and (toks[j].value in _CLAUSE_END or toks[j].value in _JOINERS)):
        j += 1
        if j < len(toks) and toks[j].kind == "op" and toks[j].value == "(":
            j = _skip_parens(toks, j)
    return j


def _check_tables(toks: list[Tok], allowed: set, ctes: set) -> list[str]:
    used: list[str] = []
    for i, t in enumerate(toks):
        if t.kind != "word" or t.value not in ("from", "join"):
            continue
        prev = toks[i - 1] if i else None
        if t.value == "from":
            if prev and prev.kind == "word" and prev.value == "distinct":
                continue  # IS [NOT] DISTINCT FROM
            if _paren_owner(toks, i) in _FROM_ARG_FUNCS:
                continue  # extract(epoch FROM x), substring(x FROM 2), trim(both FROM x)
        j = _from_item(toks, i + 1, allowed, ctes, used)
        if t.value == "join":
            continue
        # FROM a, b, c: every item after a comma at this depth is a table too
        while j < len(toks):
            x = toks[j]
            if x.kind == "op" and x.value == "(":
                j = _skip_parens(toks, j)
                continue
            if (x.kind == "op" and x.value == ")") or x.kind == "semi":
                break
            if x.kind == "word" and (x.value in _CLAUSE_END or x.value == "select"):
                break
            if x.kind == "op" and x.value == ",":
                j = _from_item(toks, j + 1, allowed, ctes, used)
                continue
            j += 1
    return used


def check(sql: str, allowed: set) -> Checked:
    """The query as it may run, or ScriptSqlError saying why not. ``allowed``: the view names."""
    if not isinstance(sql, str) or not sql.strip():
        raise ScriptSqlError("Write a SELECT query first.")
    if len(sql) > MAX_SQL:
        raise ScriptSqlError(f"The query is longer than {MAX_SQL:,} characters.")
    if "\x00" in sql:
        raise ScriptSqlError("The query contains an invalid character.")
    toks = tokenize(sql)
    semis = [i for i, t in enumerate(toks) if t.kind == "semi"]
    if semis and (len(semis) > 1 or semis[0] != len(toks) - 1):
        raise ScriptSqlError("Only one statement can run. Remove the extra ';'.")
    if semis:
        toks = toks[:-1]
    if not toks or toks[0].kind != "word" or toks[0].value not in ("select", "with"):
        raise ScriptSqlError("A script report must start with SELECT or WITH.")
    ctes = _ctes(toks)
    _check_names(toks, set(ctes))
    views = _check_tables(toks, set(allowed), set(ctes))
    clean = sql.strip()
    if clean.endswith(";"):
        clean = clean[:-1].rstrip()
    return Checked(sql=clean, views=views, ctes=ctes)
