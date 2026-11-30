"use client";

/** The ticket page's header band (rd-ticket): number, process, subject and the status / priority / SLA chips on the
 *  left; on the right the actions that fit this process and state, and one "AI" menu holding every AI action.
 *  Private file: not a route. */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft, CheckCircle2, ChevronDown, FileText, MessageSquare, RotateCcw, Search, ShieldAlert, Siren, Sparkles, XCircle } from "lucide-react";
import { Chip, PRIORITY_CHIP } from "../../_ui";
import { BackLink, processList } from "../../_back";
import { AI_OFF, useAiStatus } from "../../_ai_assist";
import { EscalateButton } from "./_escalate";
import { ApplyMacro } from "./_macro";
import { ConvertButtons } from "./_convert";
import { MoreMenu } from "./_workspace";
import { VipChip } from "./_vip";
import { SlaVerdict } from "./_sla";
import { useCreateKbArticle } from "./_kbdraft";
import { aiMenu, headerActions, processLabel, type AiItem } from "./_view";
import { btn, btnPrimary } from "./_kit";
import { rcaRules } from "./_rca_rules"; // rd-rca-kb: RCA per ITIL process
import { FindRootCauseDialog } from "./_find_root_cause";

function AiMenu({ items, onPick, busy }: { items: AiItem[]; onPick: (id: AiItem["id"]) => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const status = useAiStatus();
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button onClick={() => setOpen((v) => !v)} aria-haspopup="menu" aria-expanded={open} disabled={busy}
        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-[#005B96]/[0.06] px-3 text-[12.5px] font-semibold text-[#005B96] hover:bg-[#005B96]/10 disabled:opacity-50">
        <Sparkles size={14} /> AI <ChevronDown size={13} className={`transition-transform ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-1 w-72 overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-lg">
          <div className="px-3 pb-1 pt-1.5 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">AI on this ticket</div>
          {items.map((it) => (
            <button key={it.id} role="menuitem" disabled={!!it.disabled} title={it.disabled || it.hint}
              onClick={() => { setOpen(false); onPick(it.id); }}
              className="flex w-full flex-col items-start gap-0.5 px-3 py-2 text-left hover:bg-[#F5F9FC] disabled:cursor-not-allowed disabled:hover:bg-transparent">
              <span className={`text-[13px] font-medium ${it.disabled ? "text-slate-400" : "text-slate-800"}`}>{it.label}</span>
              <span className="text-[11.5px] text-slate-400">{it.disabled || it.hint}</span>
            </button>
          ))}
          {status && !status.configured && <p className="m-0 border-t border-slate-100 px-3 py-2 text-[11.5px] text-amber-700">{AI_OFF}</p>}
        </div>
      )}
    </div>
  );
}

export function TicketHeader({ t, data, name, base, canEdit, canManage, canConvert, rcaApproved, onNote, reload, act, onReply, onResolve, onDeclare, onAssist, goTab }: {
  t: any; data: any; name: string; base: string; canEdit: boolean; canManage: boolean; canConvert: boolean; rcaApproved: boolean;
  onNote: (msg: string) => void; reload: () => void;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  onReply: () => void; onResolve: () => void; onDeclare: () => void; onAssist: (kind: "summary" | "reply") => void;
  goTab: (tab: string, extra?: Record<string, string | null>) => void;
}) {
  const major = data?.major;
  const statuses: { name: string; category?: string; current?: boolean }[] = data?.next_statuses || [];
  const canClose = statuses.some((s) => s.name === "Closed" && !s.current);
  const reopenTo = /resolved|closed/i.test(statuses.find((s) => s.current)?.category || "")
    ? statuses.find((s) => !s.current && s.category === "Open")?.name : undefined;
  const rca = rcaRules(t, !!data?.related?.problems?.length, !!major?.is_major);
  const [finding, setFinding] = useState(false);
  const actions = headerActions(t, { isMajor: !!major?.is_major, isChild: !!major?.parent, canEdit, canManage, rcaApproved, rca });
  const kb = useCreateKbArticle(t, onNote);
  const done = (msg: string) => { onNote(msg); reload(); };
  const pick = (id: AiItem["id"]) => {
    if (id === "reply" || id === "summary") onAssist(id);
    else if (id === "resolution") onResolve();
    else if (id === "rca" && rca.mode === "own") goTab("rca", { view: null, run: "1" });
    else if (id === "rca") (rca.find ? setFinding(true) : goTab("rca", { view: null, run: null }));
    else if (id === "kb") kb.create();
  };
  const [list, listLabel] = processList(t.process);

  return (
    <div className="border-b border-slate-200 bg-white px-6 pb-3 pt-3">
      <BackLink fallback={list} label={listLabel} className="mb-1.5 inline-flex items-center gap-1.5 text-[11.5px] text-slate-400 hover:text-slate-600"><ArrowLeft size={13} /></BackLink>
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-[280px] flex-1">
          <div className="text-[11.5px] text-slate-400"><span className="font-mono">#{t.name || name}</span> · {processLabel(t.process)}{major?.is_major ? " · Major incident" : ""}</div>
          <h1 className="mt-0.5 line-clamp-2 text-[17px] font-semibold leading-snug tracking-[-0.01em] text-[var(--color-text)]" title={t.subject || undefined}>{t.subject || `Ticket ${name}`}</h1>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            {/* r9: the real status everywhere (a change's status follows its approval lifecycle, change.py) */}
            <Chip value={t.status} />
            <Chip value={t.priority} map={PRIORITY_CHIP} />
            <SlaVerdict t={t} />
            {major?.is_major && <span className="inline-flex items-center gap-1 rounded-full bg-red-600 px-2 py-0.5 text-[11px] font-semibold text-white"><Siren size={11} /> Major</span>}
            <VipChip vip={data?.requester_vip} />
            {(t.severity || t.cve_id) && (
              <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700">
                <ShieldAlert size={11} />{[t.severity, t.cve_id].filter(Boolean).join(" · ")}
              </span>
            )}
          </div>
        </div>
        <div className="flex max-w-full flex-wrap items-center justify-end gap-1.5">
          <AiMenu items={aiMenu(t, { isMajor: !!major?.is_major, canEdit, canManage, canResolve: !!data?.can_resolve, rca })} onPick={pick} busy={kb.busy} />
          <button onClick={onReply} className={btnPrimary}><MessageSquare size={14} /> Reply</button>
          {data?.can_resolve ? (
            <button onClick={onResolve} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 text-[12.5px] font-medium text-emerald-700 hover:bg-emerald-100"><CheckCircle2 size={14} /> Resolve</button>
          ) : data?.resolve_hint && (
            // r9: not resolvable from here: say why instead of hiding the button
            <button aria-disabled onClick={() => onNote(data.resolve_hint)} title={data.resolve_hint} className={`${btn} cursor-not-allowed !text-slate-400`}><CheckCircle2 size={14} /> Resolve</button>
          )}
          {canClose && <button onClick={() => (t.status_category !== "Resolved" ? onResolve() : act("status", { status: "Closed" }, "Ticket closed."))} className={btn}><XCircle size={14} /> Close</button>}
          {reopenTo && <button onClick={() => act("status", { status: reopenTo }, `Ticket reopened: it is back in ${reopenTo}.`)} title={`Move it back to ${reopenTo}`} className={btn}><RotateCcw size={14} /> Reopen</button>}
          {actions.includes("run_rca") && (
            <button onClick={() => goTab("rca", { view: null, run: "1" })} title="Collect the evidence and have the AI write a draft root cause"
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-white px-3 text-[12.5px] font-medium text-[#005B96] hover:bg-[#F5F9FC]"><Sparkles size={14} /> Run RCA</button>
          )}
          {actions.includes("find_root_cause") && (
            <button onClick={() => setFinding(true)} title="Raise a problem from this ticket (or link an open one) and run the RCA on it"
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-white px-3 text-[12.5px] font-medium text-[#005B96] hover:bg-[#F5F9FC]"><Search size={14} /> Find root cause</button>
          )}
          {actions.includes("incident_report") && (
            // owner decision C: the incident report is written in Reports → Incident reports (SBP)
            <Link href={`/reports?tab=incident&ticket=${encodeURIComponent(t.name || name)}`} title="Write or open this ticket's incident report in Reports" className={btn}><FileText size={14} /> Incident report</Link>
          )}
          {actions.includes("declare_major") && (
            <button onClick={onDeclare} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-red-200 bg-white px-3 text-[12.5px] font-medium text-red-700 hover:bg-red-50"><Siren size={14} /> Declare major incident</button>
          )}
          <EscalateButton t={t} esc={data?.escalation} onDone={done} />
          <ConvertButtons base={base} process={t.process} canConvert={canConvert} />
          <ApplyMacro name={t.name || name} onDone={done} />
          <MoreMenu name={t.name || name} data={data} />
        </div>
        {finding && <FindRootCauseDialog name={t.name || name} onClose={() => setFinding(false)}
          onDone={(msg) => { setFinding(false); done(msg); goTab("rca", { view: null, run: null }); }} />}
      </div>
    </div>
  );
}
