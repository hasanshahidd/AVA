"use client";

// Incident memory (port of Avacom app/(avacom)/memory/memory-page.tsx): every resolved ticket leaves an episode,
// what its cause was, whether its RCA was right and the fix that worked; the AI RCA and the ticket page show the
// most similar ones, and playbooks are drawn from them. Here an administrator reads, searches and forgets
// episodes, adds the tickets resolved before the memory existed, and reads the playbooks.
// Backend: /helpdesk/rca/memory/* (helpdesk_native/rca/router.py). Forgetting and the backfill need
// helpdesk:settings:manage; the memory's own switches live in Settings → AI root cause analysis.
import { useEffect, useState } from "react";
import Link from "next/link";
import { BookOpen, Brain, DatabaseBackup, Eye, Search, Trash2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Empty, ErrorBanner, Loading, PageHeader, useHd, utcDate } from "../../_ui";
import { Btn, FormError, Input, Modal, Note, Section, Toggle, hdCall } from "../../_admin";
import { PlaybookView } from "../../tickets/[name]/_rca_similar";
import { Pill, TONE } from "../../tickets/[name]/_rca_parts";
import type { Choice, Playbook } from "../../tickets/[name]/_rca_types";
import { confirmDialog } from "../../_confirm";
import { useQueryParam } from "@/lib/useQueryParam";
import { fmtDate } from "../../_dates";
import { NoAccess } from "../../_access";

type Episode = {
  id: string; incident_id: number; name: string | null; resolved_at: string | null; source: string; problem_summary: string;
  problem_shape: string; hosts: string[]; services: string[]; cause_category: string | null; note: string | null;
  rca_verdict: "right" | "partly" | "wrong" | null; resolved_by: string | null; recorded_by: string | null; recorded_at: string | null;
  rca_title: string | null; rca_cause: string | null; rca_confidence: string | null; fix_outcome: string; mttr_s: number | null;
  forgotten_at: string | null; forgotten_by: string | null; has_embedding: boolean;
};
type EpisodeList = { items: Episode[]; more: boolean; options: { causes: Choice[] } };
type Group = { kind: "shape" | "cause"; key: string; title: string; episodes: number; playbook: Playbook | null };

const VERDICTS: Record<string, [string, string]> = { right: ["right", TONE.green], partly: ["partly right", TONE.amber], wrong: ["wrong", TONE.red] };
const OUTCOMES: Record<string, string> = { worked: "worked", ran: "ran, not confirmed", did_not_help: "did not help", rejected: "rejected", none: "no fix" };
const RESOLVED_BY: Record<string, string> = { fix: "the fix", manual: "by hand", self: "recovered by itself" };
const day = (v: string | null) => fmtDate(v);
const minutes = (s: number | null) => (s == null ? "—" : `${Math.round(s / 60)} min`);

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-[11px] text-slate-400">{label}</dt>
      <dd className="text-[13px] text-slate-700">{children}</dd>
    </div>
  );
}

function Verdict({ v }: { v: Episode["rca_verdict"] }) {
  if (!v) return <span className="text-slate-400">not judged</span>;
  const [text, cls] = VERDICTS[v];
  return <Pill cls={cls}>{text}</Pill>;
}

function EpisodeModal({ e, cause, canManage, onClose, onForget }: {
  e: Episode; cause: string; canManage: boolean; onClose: () => void; onForget: () => void;
}) {
  return (
    <Modal open onClose={onClose} title={e.name || `Ticket #${e.incident_id}`} subtitle={`Episode of ticket #${e.incident_id}, resolved ${day(e.resolved_at)}`} wide
      footer={<>
        <Link href={`/helpdesk/tickets/${e.incident_id}`} className="mr-auto text-[12.5px] font-semibold text-[#005B96] hover:underline">Open the ticket</Link>
        {canManage && !e.forgotten_at && <Btn variant="danger" icon={<Trash2 size={14} />} onClick={onForget}>Forget</Btn>}
        <Btn onClick={onClose}>Close</Btn>
      </>}>
      <div className="flex flex-col gap-4 text-[13px] text-slate-600">
        {e.forgotten_at && <Note>Forgotten by {e.forgotten_by} on {day(e.forgotten_at)}: no RCA or ticket page shows it any more.</Note>}
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Fact label="Kind of problem"><Pill cls={TONE.gray}>{e.problem_shape}</Pill></Fact>
          <Fact label="Confirmed cause">{cause}</Fact>
          <Fact label="The RCA was"><Verdict v={e.rca_verdict} /></Fact>
          <Fact label="Fix">{OUTCOMES[e.fix_outcome] ?? e.fix_outcome}</Fact>
          <Fact label="Resolved">{e.resolved_by ? RESOLVED_BY[e.resolved_by] ?? e.resolved_by : "—"}</Fact>
          <Fact label="Time to resolve">{minutes(e.mttr_s)}</Fact>
          <Fact label="Recorded by">{e.recorded_by || (e.source === "backfill" ? "added by the backfill" : "—")}</Fact>
          <Fact label="Found by meaning">{e.has_embedding ? "yes (embedded)" : "by its words"}</Fact>
        </dl>
        {e.note && <div><p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Note</p><p>{e.note}</p></div>}
        {e.problem_summary && <div><p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">What happened</p><p className="whitespace-pre-line">{e.problem_summary}</p></div>}
        {(e.rca_title || e.rca_cause) && (
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">What the RCA said{e.rca_confidence ? ` (${e.rca_confidence} confidence)` : ""}</p>
            {e.rca_title && <p className="font-medium text-slate-700">{e.rca_title}</p>}
            {e.rca_cause && <p>{e.rca_cause}</p>}
          </div>
        )}
        {(e.hosts.length > 0 || e.services.length > 0) && (
          <p><span className="font-medium text-slate-700">On: </span>{[...e.services, ...e.hosts].join(", ")}</p>
        )}
      </div>
    </Modal>
  );
}

function Backfill({ canManage, onDone }: { canManage: boolean; onDone: () => void }) {
  const preview = useHd<{ resolved: number; missing: number }>("/helpdesk/rca/memory/backfill");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  if (!canManage || !preview.data) return null;
  const { resolved, missing } = preview.data;
  const run = async () => {
    if (!(await confirmDialog({ message: `Add ${missing} resolved ticket${missing === 1 ? "" : "s"} to the memory? Each becomes an episode the RCA can recall. Tickets already in the memory, or forgotten, are left as they are.`, confirmLabel: "Add to memory" }))) return;
    setBusy(true); setMsg(null); setErr(null);
    const r = await hdCall("post", "/helpdesk/rca/memory/backfill");
    setBusy(false);
    if (!r.ok) { setErr(r.error || "The backfill failed."); return; }
    const c = r.data || {};
    setMsg(`${c.built ?? 0} episode${c.built === 1 ? "" : "s"} built, ${c.unchanged ?? 0} already in the memory, ${c.forgotten ?? 0} forgotten left out` +
      (c.failed ? `, ${c.failed} could not be built (see the server log)` : "") + ".");
    preview.reload(); onDone();
  };
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-[#E2E5EC] bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-[13px] text-slate-600">
          <span className="font-semibold text-slate-800">{resolved}</span> resolved ticket{resolved === 1 ? "" : "s"};{" "}
          <span className="font-semibold text-slate-800">{missing}</span> {missing === 1 ? "is" : "are"} not in the memory yet
          {missing ? " (resolved before it existed)." : "."}
        </p>
        <Btn variant="primary" icon={<DatabaseBackup size={14} />} busy={busy} disabled={!missing} onClick={run}>
          {busy ? "Building episodes…" : `Add ${missing} resolved ticket${missing === 1 ? "" : "s"}`}
        </Btn>
      </div>
      <FormError msg={err} />
      {msg && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700" role="status">{msg}</div>}
    </div>
  );
}

function EpisodesTab({ canManage }: { canManage: boolean }) {
  const [q, setQParam] = useQueryParam<string>("q", ""); // r10: in the URL, so a ticket's Back keeps the search
  const setQ = (v: string) => setQParam(v || null, { replace: true });
  const [query, setQuery] = useState(q.trim());
  const [forgotten, setForgotten] = useState(false);
  const [open, setOpen] = useState<Episode | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { const t = setTimeout(() => setQuery(q.trim()), 300); return () => clearTimeout(t); }, [q]);
  const { data, loading, error, reload, denied } = useHd<EpisodeList>(
    `/helpdesk/rca/memory/episodes?forgotten=${forgotten}&limit=100${query ? `&q=${encodeURIComponent(query)}` : ""}`);
  const causeLabel = (key: string | null) => data?.options.causes.find((c) => c.key === key)?.label ?? "—";

  const forget = async (e: Episode) => {
    if (!(await confirmDialog({ message: `Take “${e.name || `ticket #${e.incident_id}`}” out of the memory? New RCAs and ticket pages will no longer show it.`, confirmLabel: "Remove from memory", danger: true }))) return;
    setErr(null);
    const r = await hdCall("delete", `/helpdesk/rca/memory/episodes/${e.id}`);
    if (!r.ok) { setErr(r.error || "The episode could not be forgotten."); return; }
    setOpen(null); reload();
  };

  return (
    <div className="flex flex-col gap-3">
      <Backfill canManage={canManage} onDone={reload} />
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative w-80">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" />
          <Input aria-label="Search episodes" placeholder="Search by ticket, #number, cause or note" value={q} maxLength={100}
            onChange={(e) => setQ(e.target.value)} className="!pl-8" />
        </div>
        <Toggle checked={forgotten} onChange={setForgotten} label="Show forgotten episodes" />
      </div>
      {denied ? <NoAccess what="incident memory" perm="helpdesk:settings:manage" /> : error && <ErrorBanner msg={error} />}
      <FormError msg={err} />
      {denied ? null : loading && !data ? <Loading what="episodes" /> : !data?.items.length ? (
        <Empty icon={Brain} title={query ? "No episode matches" : forgotten ? "Nothing has been forgotten" : "No episodes yet"}
          hint={query ? "Try another word or a ticket number." : forgotten ? undefined
            : "Each resolved ticket leaves one. Resolve a ticket, or add the tickets resolved earlier with the button above."} />
      ) : (
        <>
          <ul className="grid gap-3 xl:grid-cols-2">
            {data.items.map((e) => (
              <li key={e.id} className="flex flex-col gap-3 rounded-xl border border-[#E2E5EC] bg-white p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <Link href={`/helpdesk/tickets/${e.incident_id}`} className="text-[14px] font-semibold text-slate-800 hover:underline">
                      #{e.incident_id} {e.name || "Unnamed ticket"}
                    </Link>
                    {e.forgotten_at && <span className="ml-2"><Pill cls={TONE.gray}>Forgotten</Pill></span>}
                    <p className="text-[12px] text-slate-400">Resolved {day(e.resolved_at)}{e.mttr_s != null && ` after ${minutes(e.mttr_s)}`}</p>
                  </div>
                  <div className="flex shrink-0 gap-1">
                    <Btn variant="subtle" icon={<Eye size={14} />} onClick={() => setOpen(e)}>View</Btn>
                    {canManage && !e.forgotten_at && <Btn variant="danger" icon={<Trash2 size={14} />} onClick={() => forget(e)}>Forget</Btn>}
                  </div>
                </div>
                {e.note && <p className="text-[13px] text-slate-600">{e.note}</p>}
                <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <Fact label="Kind"><Pill cls={TONE.gray}>{e.problem_shape}</Pill></Fact>
                  <Fact label="Cause">{causeLabel(e.cause_category)}</Fact>
                  <Fact label="The RCA was"><Verdict v={e.rca_verdict} /></Fact>
                  <Fact label="Fix">{OUTCOMES[e.fix_outcome] ?? e.fix_outcome}</Fact>
                </dl>
              </li>
            ))}
          </ul>
          {data.more && <p className="text-[12px] text-slate-400">The latest {data.items.length} episodes are shown; search to find older ones.</p>}
        </>
      )}
      {open && <EpisodeModal e={open} cause={causeLabel(open.cause_category)} canManage={canManage} onClose={() => setOpen(null)} onForget={() => forget(open)} />}
    </div>
  );
}

function PlaybooksTab() {
  const { data, loading, error } = useHd<{ groups: Group[]; min_episodes: number }>("/helpdesk/rca/memory/playbooks");
  if (error) return <ErrorBanner msg={error} />;
  if (loading && !data) return <Loading what="playbooks" />;
  if (!data?.groups.length) {
    return <Empty icon={BookOpen} title="No playbooks yet"
      hint={`They come once ${data?.min_episodes ?? 2} resolved tickets share a kind of problem or a cause: the steps that worked, the usual causes and what did not help.`} />;
  }
  return (
    <div className="grid gap-3 xl:grid-cols-2">
      {data.groups.map((g) => (
        <div key={`${g.kind}:${g.key}`} className="flex flex-col gap-3 rounded-xl border border-[#E2E5EC] bg-white p-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[14px] font-semibold text-slate-800">{g.title}</span>
            <Pill cls={TONE.gray}>{g.kind === "shape" ? "kind of problem" : "cause"}</Pill>
            <Pill cls={TONE.blue}>{g.episodes} episode{g.episodes === 1 ? "" : "s"}</Pill>
          </div>
          {g.playbook ? (
            <>
              <PlaybookView playbook={g.playbook} />
              {g.playbook.error && <p className="text-[12px] text-amber-700">{g.playbook.error}</p>}
            </>
          ) : (
            <p className="text-[13px] text-slate-400">
              {g.episodes >= data.min_episodes ? "No playbook yet: the AI drafts one when the next ticket of this kind is resolved, if “Draft playbooks automatically” is on in Settings → AI root cause analysis."
                : `A playbook needs at least ${data.min_episodes} episodes of this kind.`}
            </p>
          )}
        </div>
      ))}
    </div>
  );
}

export default function IncidentMemoryPage() {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:settings:manage");
  const [tab, setTab] = useQueryParam<"episodes" | "playbooks">("tab", "episodes", ["episodes", "playbooks"]); // ?tab=: Back/reload keep it
  const tabCls = (on: boolean) => `rounded-md px-3 py-1.5 text-[12.5px] font-semibold ${on ? "bg-[#005B96]/10 text-[#005B96]" : "text-slate-500 hover:bg-slate-50"}`;
  return (
    <div className="flex flex-col gap-4 p-6 text-[#0F172A]">
      <PageHeader icon={Brain} title="Incident memory"
        subtitle="What resolved tickets taught: the cause people confirmed, whether the AI RCA was right and the fix that worked." />
      <Section title="How this works">
        <div className="rounded-xl border border-[#E2E5EC] bg-white p-4 text-[12.5px] leading-relaxed text-slate-600">
          <p>Every ticket that is resolved leaves an <b>episode</b> here. When the AI analyses a Problem or a major incident it recalls
            the most similar episodes and shows them on the ticket, with what fixed them. Once enough tickets share a kind of problem
            or a cause, a <b>playbook</b> is drawn from them.</p>
          <p className="mt-1.5">Start by adding the tickets resolved before the memory existed. Record the confirmed cause and the RCA&apos;s
            verdict when resolving a ticket (its RCA card), and forget an episode that would mislead. Finding similar tickets by meaning
            and drafting playbooks automatically are switched in{" "}
            <Link href="/helpdesk/settings" className="font-semibold text-[#005B96] hover:underline">Settings → AI root cause analysis</Link>.</p>
          {!canManage && <p className="mt-1.5 text-slate-400">You can read the memory; changing it needs the Help Desk settings manage permission.</p>}
        </div>
      </Section>
      <div className="flex gap-1" role="tablist" aria-label="Incident memory">
        <button role="tab" aria-selected={tab === "episodes"} className={tabCls(tab === "episodes")} onClick={() => setTab("episodes")}>Episodes</button>
        <button role="tab" aria-selected={tab === "playbooks"} className={tabCls(tab === "playbooks")} onClick={() => setTab("playbooks")}>Playbooks</button>
      </div>
      {tab === "episodes" ? <EpisodesTab canManage={canManage} /> : <PlaybooksTab />}
    </div>
  );
}
