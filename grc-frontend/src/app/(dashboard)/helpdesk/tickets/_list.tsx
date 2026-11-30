"use client";

/**
 * Help Desk — the one ticket list behind "All tickets" and every process page (owner, 30 Nov: one compact toolbar,
 * the same on every list; process pages are the guided flows).
 *
 *   All tickets   row 1: process tabs + count + Save view; row 2: search, Status, Priority, Assignee, SLA, More filters.
 *   Process page  a header saying what the process is, its flow (who acts at each step), the stage tiles ("Needs
 *                 action" first; each count = the rows its click shows), then the same toolbar (row 1 shows the
 *                 stage and count) and the rows that need action first, each with its next step and who acts.
 *
 * Every filter lives in the URL (?process=&stage=&status=&priority=&team=&agent=&source=&sla=&tag=&q= …), so Back,
 * refresh and shared links are exact; saved views store the same filter object. Dashboard drill-downs add the
 * _drill.ts SERVER_KEYS (applied server-side with the dashboard's own definitions) and `back`. Select-all is in the
 * table header and covers the current page.
 * shortcut: the whole list is loaded and filtered in the browser — fine for a few thousand tickets; move filtering
 * server-side (list_tickets **filters) beyond that.
 */
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Inbox, Search, X, Download, ChevronLeft, ChevronRight, ArrowLeft, SlidersHorizontal, ArrowRight, type LucideIcon } from "lucide-react";
import { Chip, PRIORITY_CHIP, ErrorBanner, Empty, Loading, SlaBadge, timeAgo, useHd, changeSlaWaiting, slaNotApplicable, slaPaused, slaStatusLabel } from "../_ui";
import { Btn, NewBtn } from "../_admin";
import { downloadCsv, downloadXlsx, toCsv } from "../_csv";
import { NewTicketDialog } from "../_newticket";
import { useOverlayParam } from "@/lib/useQueryParam";
import { useScrollRestore } from "../_scroll";
import { HowThisWorks } from "../_how";
import { KpiStrip, KpiTile } from "../_kit";
import { BulkBar } from "./_bulk";
import { ViewsMenu, type Filters } from "./_views";
import { TagChip } from "../_tagchip";
import { CHIP_KEYS, NONE, SERVER_KEYS, backLabel, chipKeys, chipLabel, ofText, safeBack, slaLabel } from "../_drill";
import { ageBucket, isOpenT } from "../_dash";
import { humanize, impactUrgency, matchVerb } from "@/lib/hdFormat";
import { FLOWS, STAGES, flowPosition, needsAction, stageOf, type Proc } from "../_flows";
import { ChangeActions } from "../changes/_actions";
import { ProblemPanel } from "../problems/_panel";
import { fmtDateTime } from "../_dates";

const PROCESSES: { v: string; l: string }[] = [
  { v: "incident", l: "Incidents" }, { v: "service_request", l: "Service requests" }, { v: "problem", l: "Problems" },
  { v: "change", l: "Changes" }, { v: "question", l: "Questions" },
];
const PROCESS_LABEL: Record<string, string> = {
  incident: "Incident", problem: "Problem", change: "Change", service_request: "Service request", question: "Question",
};
// backend _origin_fields source_kind -> filter label
const SOURCE_LABEL: Record<string, string> = {
  vulnerability: "Vulnerability finding", linked: "Linked ticket", email: "Email", portal: "Portal",
  agent: "Agent", integration: "Integration", whatsapp: "WhatsApp",
};
const FILTER_KEYS = ["process", "stage", "status", "priority", "team", "agent", "source", "sla", "major", "location", "tag", "q", ...CHIP_KEYS] as const;
const MORE_KEYS = ["team", "source", "location", "tag", "major"] as const;
const OPEN = "__open", UNASSIGNED = NONE, ME = "__me";
const SLA_OPTS = [{ v: "breached", l: "Breached" }, { v: "at_risk", l: "At risk (≤24h)" }, { v: "on_track", l: "On track" }, { v: "met", l: "Met" }];
const PAGE_SIZE = 50;
const LINK = "inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]";

/** "Where did this ticket come from" cell: a finding deep-links to the vuln. */
function SourceCell({ t }: { t: any }) {
  if (t.source_kind === "vulnerability" && t.source_finding_id) {
    return <Link href={`/vulnerabilities/${encodeURIComponent(String(t.source_finding_id))}`} className="font-medium text-[#005B96] hover:underline">{t.source || "Vulnerability finding"}</Link>;
  }
  return <span className="text-[#475569]">{t.source || <span className="text-[#CBD5E1]">—</span>}</span>;
}

/** The process-specific column of a process page (what that process is judged on). */
const EXTRA: Record<Proc, { head: string; cell: (t: any) => React.ReactNode; csv: (t: any) => unknown }> = {
  incident: { head: "Impact · urgency", cell: (t) => impactUrgency(t.impact, t.urgency) || "—", csv: (t) => impactUrgency(t.impact, t.urgency) },
  service_request: { head: "Catalogue item", cell: (t) => [t.request_category, t.request_subcategory].filter(Boolean).join(" › ") || "—", csv: (t) => [t.request_category, t.request_subcategory].filter(Boolean).join(" › ") },
  problem: {
    head: "Root cause",
    cell: (t) => t.known_error ? <span className="rounded-full bg-rose-100 px-2 py-0.5 text-[11px] font-medium text-rose-700">Known error</span>
      : t.root_cause ? <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">Recorded</span>
        : <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-500">Not yet</span>,
    csv: (t) => (t.known_error ? "Known error" : t.root_cause ? "Recorded" : "Not yet"),
  },
  change: {
    head: "Type · window",
    cell: (t) => <span className="text-[12px]"><span className="capitalize">{t.change_type || "—"}</span>{t.planned_start ? <span className="block text-[11px] text-[#64748B]">{fmtDateTime(t.planned_start)}</span> : null}</span>,
    csv: (t) => [t.change_type, t.planned_start].filter(Boolean).join(" · "),
  },
};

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

export function TicketList({ proc, icon: Icon, nav, how }: {
  /** A process page; none = All tickets. */
  proc?: Proc; icon: LucideIcon;
  /** Sub-navigation under the header (Changes · Calendar · Releases). */
  nav?: React.ReactNode;
  how: React.ReactNode;
}) {
  const searchParams = useSearchParams();
  // drill-down filters go to the server (same definitions as the dashboard card); the rest filter here
  const serverQs = useMemo(() => {
    if (proc) return "";
    const sp = new URLSearchParams();
    SERVER_KEYS.forEach((k) => { const v = searchParams.get(k); if (v) sp.set(k, v); });
    const qs = sp.toString();
    return qs ? `?${qs}` : "";
  }, [searchParams, proc]);
  const back = safeBack(searchParams.get("back"));
  const flow = proc ? FLOWS[proc] : null;
  const { data, loading, error, reload } = useHd<{ tickets: any[] }>(flow ? flow.endpoint : `/helpdesk/tickets${serverQs}`);
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, !loading); // Back from a ticket lands on the row it was opened from
  const { data: meta } = useHd<any>("/helpdesk/meta");
  const { data: teamsData } = useHd<any>("/helpdesk/teams");
  const { data: agentsData } = useHd<any>("/helpdesk/agents");
  const { data: meData, loading: meLoading } = useHd<any>("/auth/me");
  const { data: tagsData } = useHd<{ tags: { name: string; color?: string }[] }>("/helpdesk/tags");
  const me: string | null = meData?.user?.email || null;

  const [f, setF] = useState<Filters>({});
  const listLoading = loading || (f.agent === ME && meLoading); // never flash "0 match" before "me" is known
  const newForm = useOverlayParam("new"); // ?new=1: browser Back closes the form, not the page
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [more, setMore] = useState(false);
  const [managing, setManaging] = useState<any | null>(null); // a problem's quick edit panel

  useEffect(() => {
    setF(readUrl(new URLSearchParams(searchParams.toString())));
    setPage(Math.max(1, Number(searchParams.get("page")) || 1));
  }, [searchParams]);
  const apply = useCallback((next: Filters) => {
    const clean = Object.fromEntries(Object.entries(next).filter(([k, v]) => v && !(proc && k === "process"))) as Filters;
    setF(clean); setPage(1); writeUrl(clean); setSel(new Set());
  }, [proc]);
  const set = (k: string, v: string) => apply({ ...f, [k]: v });

  const [now] = useState(() => Date.now()); // one clock for the age filter, like the dashboard's backlog card
  const tickets = data?.tickets || [];
  const isDone = useCallback((t: any) => !isOpenT(t), []);

  // every filter but the process tab and the stage tile, so both can show counts that equal their rows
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
  const stage = proc ? stageOf(proc, f.stage) : null;
  const rows = useMemo(() => {
    const r = proc ? (stage ? base.filter(stage.test) : base) : f.process ? base.filter((t) => (t.process || "incident") === f.process) : base;
    // process pages: what needs action first (stable: the server's most-recently-updated order otherwise)
    return proc ? [...r].sort((a, b) => Number(needsAction(b)) - Number(needsAction(a))) : r;
  }, [base, f.process, proc, stage]);
  const countBy = useMemo(() => {
    const c: Record<string, number> = {};
    base.forEach((t) => { const p = t.process || "incident"; c[p] = (c[p] || 0) + 1; });
    return c;
  }, [base]);

  const sources = useMemo(() => (Array.from(new Set(tickets.map((t) => t.source_kind).filter(Boolean))) as string[]).sort()
    .map((k) => ({ v: k, l: SOURCE_LABEL[k] || humanize(k) })), [tickets]);
  const locs = useMemo(() => Array.from(new Set(tickets.flatMap((t) => (t.location ? t.location.split(" › ").map((_: string, i: number, a: string[]) => a.slice(0, i + 1).join(" › ")) : []))))
    .sort().map((p) => ({ v: p, l: p })), [tickets]);
  const statuses: string[] = Array.from(new Set<string>((meta?.statuses || [])
    .filter((s: any) => !proc || !s.process || s.process === "shared" || s.process === proc).map((s: any) => s.name)));
  const bulkStatuses: string[] = useMemo(() => {
    const procs = new Set(tickets.filter((t) => sel.has(t.name)).map((t) => t.process || "incident"));
    return (meta?.statuses || []).filter((s: any) => !s.process || s.process === "shared" || procs.has(s.process))
      .map((s: any) => s.name).filter((n: string, i: number, a: string[]) => a.indexOf(n) === i);
  }, [meta, tickets, sel]);
  const bulkResolving: string[] = useMemo(() => {
    if (!tickets.some((t) => sel.has(t.name) && !isDone(t))) return [];
    return (meta?.statuses || []).filter((s: any) => s.resolves).map((s: any) => s.name);
  }, [meta, tickets, sel, isDone]);
  const tagColor = useMemo(() => new Map((tagsData?.tags || []).map((x) => [x.name, x.color])), [tagsData]);
  const priorities: string[] = meta?.priorities || [];
  const teams: string[] = (teamsData?.teams || []).filter((t: any) => !t.disabled).map((t: any) => t.name);
  const agents = (agentsData?.agents || []).filter((a: any) => a.is_active && a.can_work !== false)
    .map((a: any) => ({ email: a.email, label: a.agent_name || a.email }));

  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const cur = Math.min(page, pages);
  const pageRows = rows.slice((cur - 1) * PAGE_SIZE, cur * PAGE_SIZE);
  const goPage = (n: number) => { setPage(n); writeUrl(f, n); setSel(new Set()); };
  const allSelected = pageRows.length > 0 && pageRows.every((t) => sel.has(t.name));
  const toggleAll = () => setSel(allSelected ? new Set() : new Set(pageRows.map((t) => t.name)));
  const toggle = (n: string) => setSel((s) => { const x = new Set(s); x.has(n) ? x.delete(n) : x.add(n); return x; });

  const extra = proc ? EXTRA[proc] : null;
  const EXPORT_HEAD = ["#", "Subject", "Type", "Source", "Department", "Status", "Priority", "Team", "Assignee", "Contact",
    ...(extra ? [extra.head] : []), "SLA status", "Resolution by", "Time spent (min)", "Created", "Modified"];
  const exportRows = () => rows.map((t) => [t.name, t.subject, PROCESS_LABEL[t.process] || "Incident", t.source, t.department, t.status,
    t.priority, t.team, t.agent, t.contact, ...(extra ? [extra.csv(t)] : []), slaStatusLabel(t.agreement_status), t.resolution_by,
    t.time_spent_minutes ?? 0, t.created, t.modified]);
  const stem = `${proc ? flow!.plural.toLowerCase().replace(/ /g, "-") : "tickets"}-${new Date().toISOString().slice(0, 10)}`;

  const active = FILTER_KEYS.some((k) => f[k] && !(k === "stage"));
  const chips = [
    ...CHIP_KEYS.flatMap((k) => { const v = f[k]; const label = v ? chipLabel(k, v, f as Record<string, string>) : null; return label ? [{ k, label }] : []; }),
    ...MORE_KEYS.flatMap((k) => (f[k] ? [{ k, label: `${humanize(k)}: ${k === "source" ? SOURCE_LABEL[f[k]!] || f[k] : k === "major" ? (f.major === "major" ? "Major incidents" : "Major + linked") : f[k] === NONE ? "None" : f[k]}` }] : [])),
  ];
  const drop = (k: string) => {
    const gone = (CHIP_KEYS as readonly string[]).includes(k) ? chipKeys(k) : [k];
    apply(Object.fromEntries(Object.entries(f).filter(([key]) => !gone.includes(key))) as Filters);
  };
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
  const noun = (n: number) => (proc ? (n === 1 ? flow!.noun : flow!.plural.toLowerCase()) : n === 1 ? "ticket" : "tickets");
  const moreCount = MORE_KEYS.filter((k) => f[k]).length;

  return (
    <div ref={rootRef} className="flex flex-col gap-4 text-[#0F172A]">
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#E2E5EC] bg-white px-5 py-3.5">
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[#005B96]/10 text-[#005B96]"><Icon size={21} strokeWidth={1.75} /></div>
          <div className="min-w-0">
            <h1 className="m-0 text-[18px] font-semibold">{flow ? flow.plural : "All tickets"}</h1>
            <p className="m-0 max-w-3xl text-[12.5px] text-[#64748B]">{flow ? flow.what : "Every ticket from every process and department. The process pages (Incidents, Service requests, Problems, Changes) guide each one through its steps."}</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {back && <Link href={back} className={LINK}><ArrowLeft size={14} /> {backLabel(back)}</Link>}
          <Btn icon={<Download size={14} />} onClick={() => downloadCsv(`${stem}.csv`, toCsv(EXPORT_HEAD, exportRows()))} disabled={!rows.length} title="Download every row the filters show">CSV</Btn>
          <Btn icon={<Download size={14} />} onClick={() => downloadXlsx(`${stem}.xlsx`, EXPORT_HEAD, exportRows(), flow ? flow.plural : "Tickets")} disabled={!rows.length} title="Download every row the filters show">Excel</Btn>
          <NewBtn label={flow ? `New ${flow.noun}` : "New ticket"} onClick={newForm.open} />
        </div>
      </header>
      {nav}

      {flow && (
        <ol aria-label={`How a ${flow.noun} moves`} className="m-0 flex list-none flex-wrap items-stretch gap-1.5 p-0">
          {flow.steps.map((s, i) => (
            <li key={s.key} title={s.what} className="flex items-center gap-1.5">
              <span className="rounded-lg border border-[#E2E5EC] bg-white px-2.5 py-1.5 text-[12px] leading-tight">
                <b className="font-semibold text-[#0F172A]">{i + 1}. {s.label}</b>
                <span className="block text-[11px] text-[#64748B]">{s.who}</span>
              </span>
              {i < flow.steps.length - 1 && <ArrowRight size={13} className="text-[#CBD5E1]" aria-hidden />}
            </li>
          ))}
        </ol>
      )}

      <HowThisWorks>{how}</HowThisWorks>

      {flow && (
        <KpiStrip>
          {STAGES[proc!].map((st) => {
            const n = base.filter(st.test).length;
            const on = f.stage === st.key;
            return (
              <div key={st.key} className={on ? "rounded-xl ring-2 ring-[#005B96]" : ""}>
                <KpiTile label={st.label} value={listLoading ? "…" : n} sub={on ? "Showing these · click to show all" : st.hint}
                  hint={on ? "Show every row again" : `Show the ${n} ${noun(n)} that are: ${st.label.toLowerCase()}`}
                  tone={n ? st.tone : "default"} onClick={() => set("stage", on ? "" : st.key)} />
              </div>
            );
          })}
        </KpiStrip>
      )}

      {error && <ErrorBanner msg={error} />}

      {/* owner screenshot: row 1 = tabs (or the stage) + count + Save view */}
      <div className="flex flex-col gap-2 rounded-xl border border-[#E2E5EC] bg-white px-3 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          {proc ? (
            <span className="text-[13px] font-semibold text-[#0F172A]">{stage ? stage.label : `All ${flow!.plural.toLowerCase()}`}
              {stage && <button onClick={() => set("stage", "")} className="ml-1.5 text-[12px] font-medium text-[#005B96] hover:underline">show all</button>}</span>
          ) : (
            <>
              {tab("", "All", base.length)}
              {PROCESSES.filter((p) => p.v !== "question" || countBy.question || f.process === "question").map((p) => tab(p.v, p.l, countBy[p.v] || 0))}
            </>
          )}
          <span className="ml-1 text-[12.5px] text-[#475569]" aria-live="polite">
            {listLoading ? "Counting…" : (!proc && ofText(rows.length, (k) => searchParams.get(k))) || <><b className="text-[#0F172A]">{rows.length.toLocaleString()}</b> {noun(rows.length)}{active ? ` ${matchVerb(rows.length)} the filters` : ""}</>}
          </span>
          <div className="ml-auto"><ViewsMenu me={me} current={f} onApply={apply} /></div>
        </div>
        {/* row 2 = search + Status, Priority, Assignee, SLA + More filters, with removable chips */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative w-full max-w-[260px]">
            <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
            <input value={f.q || ""} onChange={(e) => set("q", e.target.value)} aria-label={`Search ${noun(2)}`} placeholder="Search subject, #id or contact…"
              className="h-8 w-full rounded-[9px] border border-[#E2E5EC] bg-white pl-9 pr-3 text-[13px] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15" />
          </div>
          {pick("status", "Status", [{ v: OPEN, l: "Any open status (not resolved)" }, ...plain(statuses)])}
          {pick("priority", "Priority", withCurrent("priority", [...plain(priorities), { v: NONE, l: "No priority" }], (v) => v))}
          {pick("agent", "Assignee", withCurrent("agent", [{ v: ME, l: "Me" }, { v: UNASSIGNED, l: "Unassigned" }, ...agents.map((a: any) => ({ v: a.email, l: a.label }))], (v) => v))}
          {pick("sla", "SLA", withCurrent("sla", SLA_OPTS, slaLabel))}
          <button onClick={() => setMore((v) => !v)} aria-expanded={more}
            className={`inline-flex h-8 items-center gap-1.5 rounded-[9px] border px-2.5 text-[12.5px] font-semibold ${more || moreCount ? "border-[#005B96] text-[#005B96]" : "border-[#E2E5EC] text-[#334155] hover:bg-[#F6F7FB]"}`}>
            <SlidersHorizontal size={14} /> More filters{moreCount ? ` (${moreCount})` : ""}
          </button>
          {chips.map((c) => (
            <button key={c.k} onClick={() => drop(c.k)} title="Remove this filter"
              className="inline-flex items-center gap-1 rounded-full border border-[#005B96]/30 bg-[#005B96]/5 px-2.5 py-0.5 text-[12px] font-medium text-[#005B96] hover:bg-[#005B96]/10">
              {c.label} <X size={12} aria-hidden />
            </button>
          ))}
          {active && (
            <button onClick={() => apply(proc && f.stage ? { stage: f.stage } : {})} className="inline-flex items-center gap-1 text-[12.5px] font-medium text-[#475569] hover:text-[#005B96]">
              <X size={14} /> Clear filters
            </button>
          )}
        </div>
        {more && (
          <div className="flex flex-wrap items-center gap-2 border-t border-[#EEF1F5] pt-2">
            {pick("team", "Team", withCurrent("team", [...plain(teams), { v: NONE, l: "No team" }], (v) => v))}
            {pick("source", "Source", sources)}
            {locs.length > 0 && pick("location", "Location", locs)}
            {(tagsData?.tags || []).length > 0 && pick("tag", "Tag", plain((tagsData?.tags || []).map((x) => x.name)))}
            {(!proc || proc === "incident") && pick("major", "Major", [{ v: "major", l: "Major incidents" }, { v: "linked", l: "Major + linked incidents" }])}
          </div>
        )}
      </div>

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
        <Loading what={noun(2)} />
      ) : rows.length === 0 ? (
        <Empty icon={Inbox} title={active || stage ? `No ${noun(2)} match` : `No ${noun(2)} yet`}
          hint={active || stage ? "Change the filters, pick another tile, or use Clear filters." : `Use New ${flow ? flow.noun : "ticket"} to raise the first one.`} />
      ) : (
        <div>
          <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase tracking-wide">
                <tr>
                  <th className="w-8 !bg-[#005B96] px-4 py-2.5">
                    <input type="checkbox" checked={allSelected} onChange={toggleAll} aria-label={`Select all ${pageRows.length} on this page`}
                      title={`Select all ${pageRows.length} on this page`} className="h-4 w-4 accent-white" />
                  </th>
                  {["#", proc ? "Subject · next step" : "Subject", ...(proc ? [] : ["Type", "Source"]), "Status", "Priority", ...(extra ? [extra.head] : []),
                    "Team · assignee", "SLA", "Created", ...(proc === "change" || proc === "problem" ? [""] : [])].map((h, i) => (
                    <th key={`${h}${i}`} className="!bg-[#005B96] px-4 py-2.5 !font-semibold !text-white">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pageRows.map((t) => {
                  const next = proc ? flowPosition(t).next : null;
                  const urgent = proc && needsAction(t);
                  return (
                    <tr key={t.name} className={sel.has(t.name) ? "bg-[#005B96]/5" : "hover:bg-[#F9FAFC]"}>
                      <td className="w-8 px-4 py-2.5">
                        <input type="checkbox" checked={sel.has(t.name)} onChange={() => toggle(t.name)} aria-label={`Select ticket ${t.name}`} className="h-4 w-4 accent-[#005B96]" />
                      </td>
                      <td className="px-4 py-2.5 font-mono text-[11px] text-[#94A3B8]">
                        <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="hover:text-[#005B96]">#{t.name}</Link>
                      </td>
                      <td className="px-4 py-2.5">
                        <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} title={t.subject || undefined} className="line-clamp-2 font-medium text-[#0F172A] hover:text-[#005B96]">
                          {t.subject || "(no subject)"}
                        </Link>
                        {t.is_major && <span className="ml-0 mt-0.5 inline-block rounded-full bg-red-600 px-1.5 py-0.5 text-[10px] font-bold uppercase text-white">Major</span>}
                        {next && (
                          <span className={`mt-0.5 block text-[11.5px] ${urgent ? "font-medium text-amber-800" : "text-[#64748B]"}`}>
                            {urgent && "● "}{next.title} · {next.who}
                          </span>
                        )}
                        {(t.tags || []).length > 0 && (
                          <div className="mt-1 flex flex-wrap gap-1">
                            {t.tags.map((g: string) => (
                              <button key={g} onClick={() => set("tag", g)} title={`Show tickets tagged ${g}`}><TagChip name={g} color={tagColor.get(g)} /></button>
                            ))}
                          </div>
                        )}
                      </td>
                      {!proc && <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{PROCESS_LABEL[t.process] || "Incident"}</td>}
                      {!proc && <td className="px-4 py-2.5 text-[12.5px]"><SourceCell t={t} /></td>}
                      <td className="px-4 py-2.5"><Chip value={t.status} /></td>
                      <td className="px-4 py-2.5"><Chip value={t.priority} map={PRIORITY_CHIP} /></td>
                      {extra && <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{extra.cell(t)}</td>}
                      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                        <span className="block">{t.team || "—"}</span>
                        <span className="block text-[11.5px]">{t.agent || <span className="text-[#CBD5E1]">Unassigned</span>}</span>
                      </td>
                      <td className="px-4 py-2.5">
                        <SlaBadge due={t.resolution_by || t.response_by} done={isDone(t)} waiting={changeSlaWaiting(t)} failed={t.agreement_status === "Failed"} na={slaNotApplicable(t)} paused={slaPaused(t)} />
                        {t.sla_state === "at_risk" && <span className="ml-1.5 rounded-full bg-amber-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-amber-700">At risk</span>}
                      </td>
                      <td className="px-4 py-2.5 text-[11.5px] text-[#94A3B8]">{timeAgo(t.created)}</td>
                      {proc === "change" && <td className="px-4 py-2.5 text-right"><ChangeActions change={t} onChanged={reload} /></td>}
                      {proc === "problem" && <td className="px-4 py-2.5 text-right"><Btn variant="ghost" onClick={() => setManaging(t)}>Edit</Btn></td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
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

      {managing && <ProblemPanel problem={managing} onClose={() => setManaging(null)} onChanged={() => { setManaging(null); reload(); }} />}
      {newForm.isOpen && <NewTicketDialog open lockProcess={proc} onClose={newForm.close} onCreated={reload} />}
    </div>
  );
}
