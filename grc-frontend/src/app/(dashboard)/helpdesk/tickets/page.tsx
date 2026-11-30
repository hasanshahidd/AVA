"use client";

/**
 * Help Desk — the unified ticket list (every process, every department).
 *
 * Reads GET /helpdesk/tickets and filters client-side. Every filter lives in
 * the URL query (?process=&status=&priority=&team=&agent=&source=&sla=&tag=&q=), so a
 * filtered list survives Back/refresh and can be shared as a link; saved views
 * store the same filter object. Rows can be multi-selected for bulk changes.
 * Dashboard drill-downs add the _drill.ts SERVER_KEYS (created/resolved window, category,
 * department, channel, has, csat, fr_sla, res_sla, fcr), which the server applies with the
 * dashboard's own definitions, and `back` (the dashboard URL to return to).
 * shortcut: the whole list is loaded and filtered in the browser — fine for a few
 * thousand tickets; move filtering server-side (list_tickets **filters) beyond that.
 */
import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Ticket, Inbox, Search, X, Download, ChevronLeft, ChevronRight, ArrowLeft } from "lucide-react";
import { Chip, PRIORITY_CHIP, ErrorBanner, Empty, Loading, PageHeader, SlaBadge, Table, timeAgo, useHd, changeSlaWaiting, slaNotApplicable, slaPaused, slaStatusLabel } from "../_ui";
import { Btn, NewBtn } from "../_admin";
import { downloadCsv, downloadXlsx, toCsv } from "../_csv";
import { NewTicketDialog } from "../_newticket";
import { useOverlayParam } from "@/lib/useQueryParam";
import { useScrollRestore } from "../_scroll";
import { HowThisWorks } from "../_how";
import { BulkBar } from "./_bulk";
import { ViewsMenu, type Filters } from "./_views";
import { TagChip } from "../_tagchip";
import { CHIP_KEYS, NONE, SERVER_KEYS, backLabel, chipKeys, chipLabel, ofText, safeBack, slaLabel } from "../_drill";
import { ageBucket, isOpenT } from "../_dash";
import { humanize, matchVerb } from "@/lib/hdFormat";

const PROCESSES: { v: string; l: string }[] = [
  { v: "incident", l: "Incidents" }, { v: "problem", l: "Problems" }, { v: "change", l: "Changes" },
  { v: "service_request", l: "Service Requests" }, { v: "question", l: "Questions" },
];
const PROCESS_LABEL: Record<string, string> = {
  incident: "Incident", problem: "Problem", change: "Change", service_request: "Service Request", question: "Question",
};
// backend _origin_fields source_kind -> filter label
const SOURCE_LABEL: Record<string, string> = {
  vulnerability: "Vulnerability finding", linked: "Linked ticket", email: "Email", portal: "Portal",
  agent: "Agent", integration: "Integration", whatsapp: "WhatsApp",
};
const FILTER_KEYS = ["process", "status", "priority", "team", "agent", "source", "sla", "major", "location", "tag", "q", ...CHIP_KEYS] as const;
const OPEN = "__open", UNASSIGNED = NONE, ME = "__me";
const SLA_OPTS = [{ v: "breached", l: "Breached" }, { v: "at_risk", l: "At risk (≤24h)" }, { v: "on_track", l: "On track" }, { v: "met", l: "Met" }];
const PAGE_SIZE = 50;

/** "Where did this ticket come from" cell: a finding deep-links to the vuln. */
function SourceCell({ t }: { t: any }) {
  if (t.source_kind === "vulnerability" && t.source_finding_id) {
    return (
      <Link href={`/vulnerabilities/${encodeURIComponent(String(t.source_finding_id))}`}
        className="font-medium text-[#005B96] hover:underline">
        {t.source || "Vulnerability finding"}
      </Link>
    );
  }
  return <span className="text-[#475569]">{t.source || <span className="text-[#CBD5E1]">—</span>}</span>;
}

function readUrl(p: URLSearchParams): Filters {
  const f: Filters = {};
  FILTER_KEYS.forEach((k) => { const v = p.get(k); if (v) f[k] = v; });
  return f;
}

function writeUrl(f: Filters, page = 1) {
  const p = new URLSearchParams();
  FILTER_KEYS.forEach((k) => f[k] && p.set(k, f[k]));
  const back = new URLSearchParams(window.location.search).get("back");
  if (back) p.set("back", back); // keep the way back to the dashboard while filters change
  if (page > 1) p.set("page", String(page));
  const qs = p.toString();
  window.history.replaceState(null, "", `${window.location.pathname}${qs ? `?${qs}` : ""}`);
}

export default function HelpDeskTicketsPage() {
  return (
    <Suspense fallback={<Loading what="tickets" />}>
      <HelpDeskTickets />
    </Suspense>
  );
}

function HelpDeskTickets() {
  const searchParams = useSearchParams();
  // drill-down filters go to the server (same definitions as the dashboard card); the rest filter here
  const serverQs = useMemo(() => {
    const sp = new URLSearchParams();
    SERVER_KEYS.forEach((k) => { const v = searchParams.get(k); if (v) sp.set(k, v); });
    const qs = sp.toString();
    return qs ? `?${qs}` : "";
  }, [searchParams]);
  const back = safeBack(searchParams.get("back"));
  const { data, loading, error, reload } = useHd<{ tickets: any[] }>(`/helpdesk/tickets${serverQs}`);
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, !loading); // Back from a ticket lands on the row it was opened from
  const { data: meta } = useHd<any>("/helpdesk/meta");
  const { data: teamsData } = useHd<any>("/helpdesk/teams");
  const { data: agentsData } = useHd<any>("/helpdesk/agents");
  const { data: meData, loading: meLoading } = useHd<any>("/auth/me");
  const { data: tagsData } = useHd<{ tags: { name: string; color?: string }[] }>("/helpdesk/tags");
  const me: string | null = meData?.user?.email || null;

  const [f, setF] = useState<Filters>({});
  // "assigned to me" can't be matched until we know who "me" is: keep loading, never flash "0 match"
  const listLoading = loading || (f.agent === ME && meLoading);
  const newForm = useOverlayParam("new"); // ?new=1: browser Back closes the form, not the page
  const showNew = newForm.isOpen;
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [page, setPage] = useState(1);

  // follow the URL (also when a link lands on this same route with a different query)
  useEffect(() => {
    setF(readUrl(new URLSearchParams(searchParams.toString())));
    setPage(Math.max(1, Number(searchParams.get("page")) || 1));
  }, [searchParams]);
  const apply = useCallback((next: Filters) => {
    const clean = Object.fromEntries(Object.entries(next).filter(([, v]) => v)) as Filters;
    setF(clean); setPage(1); writeUrl(clean); setSel(new Set());
  }, []);
  const set = (k: string, v: string) => apply({ ...f, [k]: v });

  const [now] = useState(() => Date.now()); // one clock for the age filter, like the dashboard's backlog card
  const tickets = data?.tickets || [];
  // open/done and the SLA state come from the server row (status_category, sla_state): the dashboard's definitions
  const isDone = useCallback((t: any) => !isOpenT(t), []);

  // everything but the process filter (so the process tabs can show counts)
  const base = useMemo(() => {
    const needle = (f.q || "").trim().toLowerCase().replace(/^#/, "");
    return tickets.filter((t) => {
      if (f.status === OPEN ? isDone(t) : f.status && t.status !== f.status) return false;
      if (f.priority && (f.priority === NONE ? !!t.priority : t.priority !== f.priority)) return false;
      if (f.team && (f.team === NONE ? !!t.team : t.team !== f.team)) return false;
      if (f.status_category && (t.status_category || "Open") !== f.status_category) return false;
      if (f.age && ageBucket(t, now) !== f.age) return false;
      if (f.agent === UNASSIGNED ? !!t.agent
        : f.agent === ME ? !me || (t.agent || "").toLowerCase() !== me.toLowerCase()
        : f.agent && t.agent !== f.agent) return false;
      if (f.source && t.source_kind !== f.source) return false;
      if (f.location && t.location !== f.location && !(t.location || "").startsWith(`${f.location} › `)) return false; // a site matches its buildings/floors
      if (f.tag && !(t.tags || []).includes(f.tag)) return false;
      if (f.sla && !f.sla.split(",").includes(t.sla_state || "")) return false;
      if (f.major === "major" ? !t.is_major : f.major === "linked" ? !t.is_major && !t.major_parent_id : false) return false;
      if (needle && ![t.subject, t.name, t.contact].some((v) => String(v || "").toLowerCase().includes(needle))) return false;
      return true;
    });
  }, [tickets, f, me, isDone, now]);
  const rows = useMemo(
    () => (f.process ? base.filter((t) => (t.process || "incident") === f.process) : base),
    [base, f.process],
  );
  const countBy = useMemo(() => {
    const c: Record<string, number> = {};
    base.forEach((t) => { const p = t.process || "incident"; c[p] = (c[p] || 0) + 1; });
    return c;
  }, [base]);

  const sources = useMemo(
    () => (Array.from(new Set(tickets.map((t) => t.source_kind).filter(Boolean))) as string[]).sort()
      .map((k) => ({ v: k, l: SOURCE_LABEL[k] || humanize(k) })),
    [tickets],
  );
  // every path on a ticket plus its ancestors ("HQ", "HQ › Tower B", …)
  const locs = useMemo(() => Array.from(new Set(tickets.flatMap((t) => (t.location ? t.location.split(" › ").map((_: string, i: number, a: string[]) => a.slice(0, i + 1).join(" › ")) : []))))
    .sort().map((p) => ({ v: p, l: p })), [tickets]);
  // r9: one option per label (processes may each have their own "Open"); the filter matches by label, so all of them
  const statuses: string[] = Array.from(new Set<string>((meta?.statuses || []).map((s: any) => s.name)));
  // r4: the bulk "Set status" offers only the statuses of the selected tickets' processes
  // (each ticket's workflow still decides per ticket, and a refusal is reported per ticket)
  const bulkStatuses: string[] = useMemo(() => {
    const procs = new Set(tickets.filter((t) => sel.has(t.name)).map((t) => t.process || "incident"));
    return (meta?.statuses || []).filter((s: any) => !s.process || s.process === "shared" || procs.has(s.process))
      .map((s: any) => s.name).filter((n: string, i: number, a: string[]) => a.indexOf(n) === i);
  }, [meta, tickets, sel]);
  // r9: a resolving status on a selection with open tickets needs a code + notes (bulk Resolve dialog);
  // already-resolved tickets move on (Resolved -> Closed) directly
  const bulkResolving: string[] = useMemo(() => {
    if (!tickets.some((t) => sel.has(t.name) && !isDone(t))) return [];
    return (meta?.statuses || []).filter((s: any) => s.resolves).map((s: any) => s.name);
  }, [meta, tickets, sel, isDone]);
  const tagColor = useMemo(() => new Map((tagsData?.tags || []).map((x) => [x.name, x.color])), [tagsData]);
  const priorities: string[] = meta?.priorities || [];
  const teams: string[] = (teamsData?.teams || []).filter((t: any) => !t.disabled).map((t: any) => t.name);
  const agents = (agentsData?.agents || []).filter((a: any) => a.is_active && a.can_work !== false)
    .map((a: any) => ({ email: a.email, label: a.agent_name || a.email }));

  // client-side pages; select-all covers the current page only
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const cur = Math.min(page, pages);
  const pageRows = rows.slice((cur - 1) * PAGE_SIZE, cur * PAGE_SIZE);
  const goPage = (n: number) => { setPage(n); writeUrl(f, n); setSel(new Set()); };
  const allSelected = pageRows.length > 0 && pageRows.every((t) => sel.has(t.name));
  const toggleAll = () => setSel(allSelected ? new Set() : new Set(pageRows.map((t) => t.name)));
  const EXPORT_HEAD = ["#", "Subject", "Type", "Source", "Department", "Status", "Priority", "Team", "Assignee", "Contact",
    "SLA status", "Resolution by", "Time spent (min)", "Created", "Modified"];
  const exportRows = () => rows.map((t) => [t.name, t.subject, PROCESS_LABEL[t.process] || "Incident", t.source, t.department, t.status,
    t.priority, t.team, t.agent, t.contact, slaStatusLabel(t.agreement_status), t.resolution_by, t.time_spent_minutes ?? 0,
    t.created, t.modified]);
  const exportCsv = () => downloadCsv(`tickets-${new Date().toISOString().slice(0, 10)}.csv`, toCsv(EXPORT_HEAD, exportRows()));
  const exportXlsx = () => downloadXlsx(`tickets-${new Date().toISOString().slice(0, 10)}.xlsx`, EXPORT_HEAD, exportRows(), "Tickets");
  const toggle = (n: string) => setSel((s) => { const x = new Set(s); x.has(n) ? x.delete(n) : x.add(n); return x; });
  const active = FILTER_KEYS.some((k) => f[k]);
  // filters with no dropdown (from a dashboard link), each removable
  const chips = CHIP_KEYS.flatMap((k) => {
    const v = f[k];
    const label = v ? chipLabel(k, v, f as Record<string, string>) : null;
    return label ? [{ k, label }] : [];
  });
  const drop = (k: string) => apply(Object.fromEntries(Object.entries(f).filter(([key]) => !chipKeys(k).includes(key))) as Filters);
  // the dropdowns can show a value that came from a link even when it is not a stock option
  const withCurrent = (k: string, opts: { v: string; l: string }[], label: (v: string) => string) =>
    f[k] && !opts.some((o) => o.v === f[k]) ? [...opts, { v: f[k]!, l: label(f[k]!) }] : opts;

  const SEL = "h-8 rounded-[9px] border border-[#E2E5EC] bg-white px-2 text-[12.5px] text-[#334155] outline-none focus:border-[#005B96]";
  const pick = (k: string, label: string, opts: { v: string; l: string }[]) => (
    <select aria-label={label} value={f[k] || ""} onChange={(e) => set(k, e.target.value)}
      className={`${SEL} ${f[k] ? "!border-[#005B96] font-semibold text-[#005B96]" : ""}`}>
      <option value="">{label}: any</option>
      {opts.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
    </select>
  );
  const plain = (xs: string[]) => xs.map((x) => ({ v: x, l: x }));
  const tab = (v: string, l: string, n: number) => (
    <button key={v || "all"} onClick={() => set("process", v)} aria-pressed={(f.process || "") === v}
      className={`rounded-full px-3 py-1 text-[12.5px] font-medium ${(f.process || "") === v ? "!bg-[#005B96] !text-white" : "bg-[#EEF1F5] text-[#475569] hover:bg-[#E2E5EC]"}`}>
      {l} <span className="opacity-70">{n}</span>
    </button>
  );

  return (
    <div ref={rootRef} className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={Ticket} title="Tickets" subtitle="Every request across all processes and departments"
        actions={<>
          {back && <Link href={back} className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]"><ArrowLeft size={14} /> {backLabel(back)}</Link>}
          <Btn icon={<Download size={14} />} onClick={exportCsv} disabled={!rows.length} title="Download every ticket matching the filters">Export CSV</Btn>
          <Btn icon={<Download size={14} />} onClick={exportXlsx} disabled={!rows.length} title="Download every ticket matching the filters">Excel</Btn>
          <NewBtn label="New ticket" onClick={newForm.open} />
        </>} />

      <HowThisWorks>
        Every ticket from every process and department is listed here, most recently updated first. The tabs split it by type (incident, service
        request, problem, change); the dropdowns narrow it further, and every filter is kept in the page address so you can bookmark
        or share a filtered list. <b>Save view</b> stores the current filters for one-click reuse. Tick rows to change status,
        priority, team or assignee, or send one reply, for all of them at once. <b>Export CSV</b> downloads whatever the filters currently show.
        Opened from a dashboard number, the list applies that card&apos;s exact rule (listed under <b>Also filtered by</b>), the
        ticket total above equals the number you clicked, and <b>Back to Help Desk dashboard</b> returns to the same window and view.
      </HowThisWorks>

      {error && <ErrorBanner msg={error} />}

      <div className="flex flex-wrap items-center gap-1.5">
        {tab("", "All", base.length)}
        {PROCESSES.filter((p) => p.v !== "question" || countBy.question || f.process === "question")
          .map((p) => tab(p.v, p.l, countBy[p.v] || 0))}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-full max-w-xs">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
          <input value={f.q || ""} onChange={(e) => set("q", e.target.value)} aria-label="Search tickets"
            placeholder="Search subject, #id or contact…"
            className="h-8 w-full rounded-[9px] border border-[#E2E5EC] bg-white pl-9 pr-3 text-[13px] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15" />
        </div>
        {pick("status", "Status", [{ v: OPEN, l: "Any open status (not resolved)" }, ...plain(statuses)])}
        {pick("priority", "Priority", withCurrent("priority", [...plain(priorities), { v: NONE, l: "No priority" }], (v) => v))}
        {pick("team", "Team", withCurrent("team", [...plain(teams), { v: NONE, l: "No team" }], (v) => v))}
        {pick("agent", "Assignee", withCurrent("agent", [{ v: ME, l: "Me" }, { v: UNASSIGNED, l: "Unassigned" }, ...agents.map((a: any) => ({ v: a.email, l: a.label }))], (v) => v))}
        {pick("source", "Source", sources)}
        {locs.length > 0 && pick("location", "Location", locs)}
        {(tagsData?.tags || []).length > 0 && pick("tag", "Tag", plain((tagsData?.tags || []).map((x) => x.name)))}
        {pick("sla", "SLA", withCurrent("sla", SLA_OPTS, slaLabel))}
        {pick("major", "Major", [{ v: "major", l: "Major incidents" }, { v: "linked", l: "Major + linked incidents" }])}
        {active && (
          <button onClick={() => apply({})} className="inline-flex items-center gap-1 text-[12.5px] font-medium text-[#475569] hover:text-[#005B96]">
            <X size={14} /> Clear filters
          </button>
        )}
      </div>

      {chips.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" aria-label="Filters from the dashboard">
          <span className="text-[12px] text-[#64748B]">Also filtered by:</span>
          {chips.map((c) => (
            <button key={c.k} onClick={() => drop(c.k)} title="Remove this filter"
              className="inline-flex items-center gap-1 rounded-full border border-[#005B96]/30 bg-[#005B96]/5 px-2.5 py-0.5 text-[12px] font-medium text-[#005B96] hover:bg-[#005B96]/10">
              {c.label} <X size={12} aria-hidden />
            </button>
          ))}
        </div>
      )}

      <p className="m-0 text-[13px] text-[#334155]" aria-live="polite">
        {listLoading ? "Counting tickets…" : ofText(rows.length, (k) => searchParams.get(k)) ?? <><b className="text-[15px] font-semibold text-[#0F172A]">{rows.length.toLocaleString()}</b> {rows.length === 1 ? "ticket" : "tickets"}{active ? ` ${matchVerb(rows.length)} these filters` : ""}</>}
      </p>

      <ViewsMenu me={me} current={f} onApply={apply} />

      {notice && (
        <div role="status" className="flex items-start justify-between gap-3 rounded-lg border border-[#E2E5EC] bg-white px-4 py-2.5 text-[12.5px] text-[#334155]">
          <span>{notice}</span>
          <button onClick={() => setNotice(null)} aria-label="Dismiss"><X size={14} /></button>
        </div>
      )}

      <BulkBar selected={Array.from(sel)} statuses={bulkStatuses} resolving={bulkResolving} priorities={priorities} teams={teams} agents={agents}
        onClear={() => setSel(new Set())}
        onDone={(msg) => { setNotice(msg); setSel(new Set()); reload(); }} />

      {listLoading ? (
        <Loading what="tickets" />
      ) : rows.length === 0 ? (
        <Empty icon={Inbox} title={active ? "No tickets match these filters" : "No tickets yet"}
          hint={active ? "Change the filters or use Clear filters above." : "Create your first ticket with the New ticket button, or let requesters raise one from the portal."} />
      ) : (
        <div className="overflow-x-auto">
          <label className="mb-2 inline-flex items-center gap-2 text-[12.5px] text-[#475569]">
            <input type="checkbox" checked={allSelected} onChange={toggleAll} className="h-4 w-4 accent-[#005B96]" />
            Select all {pageRows.length} on this page
          </label>
          <Table head={["", "#", "Subject", "Type", "Source", "Status", "Priority", "Team", "Location", "Assignee", "SLA", "Created"]}>
            {pageRows.map((t) => (
              <tr key={t.name} className={sel.has(t.name) ? "bg-[#005B96]/5" : "hover:bg-[#F9FAFC]"}>
                <td className="w-8 px-4 py-2.5">
                  <input type="checkbox" checked={sel.has(t.name)} onChange={() => toggle(t.name)}
                    aria-label={`Select ticket ${t.name}`} className="h-4 w-4 accent-[#005B96]" />
                </td>
                <td className="px-4 py-2.5 font-mono text-[11px] text-[#94A3B8]">
                  <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="hover:text-[#005B96]">#{t.name}</Link>
                </td>
                <td className="px-4 py-2.5">
                  <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="font-medium text-[#0F172A] hover:text-[#005B96]">
                    {t.subject || "(no subject)"}
                  </Link>
                  {t.is_major && <span className="ml-2 rounded-full bg-red-600 px-1.5 py-0.5 text-[10px] font-bold uppercase text-white">Major</span>}
                  {(t.tags || []).length > 0 && (
                    <div className="mt-1 flex flex-wrap gap-1">
                      {t.tags.map((g: string) => (
                        <button key={g} onClick={() => set("tag", g)} title={`Show tickets tagged ${g}`}><TagChip name={g} color={tagColor.get(g)} /></button>
                      ))}
                    </div>
                  )}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{PROCESS_LABEL[t.process] || "Incident"}</td>
                <td className="px-4 py-2.5 text-[12.5px]"><SourceCell t={t} /></td>
                <td className="px-4 py-2.5"><Chip value={t.status} /></td>
                <td className="px-4 py-2.5"><Chip value={t.priority} map={PRIORITY_CHIP} /></td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.team || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.location || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.agent || <span className="text-[#CBD5E1]">Unassigned</span>}</td>
                <td className="px-4 py-2.5">
                  <SlaBadge due={t.resolution_by} done={isDone(t)} waiting={changeSlaWaiting(t)} failed={t.agreement_status === "Failed"} na={slaNotApplicable(t)} paused={slaPaused(t)} />
                  {t.sla_state === "at_risk" && <span className="ml-1.5 rounded-full bg-amber-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-amber-700">At risk</span>}
                </td>
                <td className="px-4 py-2.5 text-[11.5px] text-[#94A3B8]">{timeAgo(t.created)}</td>
              </tr>
            ))}
          </Table>
          <div className="mt-2 flex items-center justify-between text-[12.5px] text-[#475569]">
            <span>Showing {((cur - 1) * PAGE_SIZE + 1).toLocaleString()}–{((cur - 1) * PAGE_SIZE + pageRows.length).toLocaleString()} of {rows.length.toLocaleString()}</span>
            {pages > 1 && (
              <div className="flex items-center gap-1.5">
                <Btn icon={<ChevronLeft size={14} />} disabled={cur <= 1} onClick={() => goPage(cur - 1)} aria-label="Previous page">Prev</Btn>
                <span>Page {cur} of {pages}</span>
                <Btn disabled={cur >= pages} onClick={() => goPage(cur + 1)} aria-label="Next page">Next <ChevronRight size={14} /></Btn>
              </div>
            )}
          </div>
        </div>
      )}

      <NewTicketDialog open={showNew} onClose={newForm.close}
        onCreated={reload} />
    </div>
  );
}
