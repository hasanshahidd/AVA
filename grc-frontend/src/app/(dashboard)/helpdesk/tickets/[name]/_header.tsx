"use client";

/** The ticket page's header band (rd-ticket): number, process, subject and the status / priority / SLA chips on the
 *  left; on the right the actions that fit this process and state, and one "AI" menu holding every AI action.
 *  Private file: not a route. */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter } from "next/navigation";
import { ArrowLeft, ArrowUpCircle, Ban, Bug, Search, CheckCircle2, ChevronDown, FileText, GitPullRequest, MessageSquare, RotateCcw, ShieldAlert, Siren, Sparkles, XCircle } from "lucide-react";
import { BackLink, processList } from "../../_back";
import { AI_OFF, useAiStatus } from "../../_ai_assist";
import { EscalateDialog } from "./_escalate";
import { ConvertDialog } from "./_convert";
import { MoreMenu, type MoreItem } from "./_workspace";
import { VipChip } from "./_vip";
import { useCreateKbArticle } from "./_kbdraft";
import { aiMenu, headerActions, incidentReportHref, processLabel, type AiItem } from "./_view";
import { btn, btnPrimary } from "./_kit";
import { isEnded, rcaRules } from "./_rca_rules"; // rd-rca-kb: RCA per ITIL process
import { FindRootCauseDialog } from "./_find_root_cause";
import { CancelChangeDialog } from "../../changes/_cancel";

const MENU_W = 288;

function AiMenu({ items, onPick, busy }: { items: AiItem[]; onPick: (id: AiItem["id"]) => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const status = useAiStatus();
  // qa7: anchored to the button (fixed, in a portal) and kept inside the viewport: when the actions wrap to a
  // second row the button sits at the left and a right-aligned absolute menu ran under the sidebar.
  useLayoutEffect(() => {
    if (!open || !ref.current) return;
    const place = () => {
      const r = ref.current!.getBoundingClientRect();
      // right-aligned under the button, unless that would leave the header band (then left-aligned)
      const band = ref.current!.closest("[data-hd-header]")?.getBoundingClientRect().left ?? 8;
      const left = r.right - MENU_W >= band ? r.right - MENU_W : r.left;
      setPos({ top: r.bottom + 4, left: Math.max(8, Math.min(left, window.innerWidth - MENU_W - 8)) });
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => { window.removeEventListener("resize", place); window.removeEventListener("scroll", place, true); };
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { const n = e.target as Node; if (!ref.current?.contains(n) && !menu.current?.contains(n)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button onClick={() => setOpen((v) => !v)} aria-haspopup="menu" aria-expanded={open} disabled={busy} title="Every AI action on this ticket: summary, reply draft, resolution, root cause, knowledge article"
        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-[#005B96]/[0.06] px-3 text-[12.5px] font-semibold text-[#005B96] hover:bg-[#005B96]/10 disabled:opacity-50">
        <Sparkles size={14} /> AI <ChevronDown size={13} className={`transition-transform ${open ? "rotate-180" : ""}`} />
      </button>
      {open && pos && createPortal(
        <div ref={menu} role="menu" style={{ top: pos.top, left: pos.left, width: MENU_W }}
          className="fixed z-[60] overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-lg">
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
        </div>,
        document.body,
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
    else if (id === "rca" && rca.mode === "own") goTab("rca", { view: null, run: isEnded(t) ? null : "1", step: "analyse" });
    else if (id === "rca") (rca.find ? setFinding(true) : goTab("rca", { view: null, run: null }));
    else if (id === "fill_record") goTab("rca", { view: null, run: null, step: "record", fill: "1" });
    else if (id === "kb") kb.create();
  };
  const [list, listLabel] = processList(t.process);
  const router = useRouter();
  const [dlg, setDlg] = useState<"escalate" | "problem" | "change" | "cancel_change" | null>(null);
  const esc = data?.escalation;
  const more: MoreItem[] = [
    ...(actions.includes("escalate") && esc?.can_escalate && canEdit ? [{ key: "escalate", label: `Escalate to tier L${esc.level + 1}`,
      title: `Move it to the next support tier (now L${esc.level}) with a reason; the team lead is told`, icon: <ArrowUpCircle size={14} />, onClick: () => setDlg("escalate") }] : []),
    ...(canConvert && actions.includes("convert_problem") ? [{ key: "problem", label: "Convert to problem",
      title: "Create a linked problem record to find the cause behind this incident", icon: <Bug size={14} />, onClick: () => setDlg("problem") }] : []),
    ...(canConvert && actions.includes("raise_change") ? [{ key: "change", label: "Raise change request",
      title: "Create a linked draft change to deliver the fix", icon: <GitPullRequest size={14} />, onClick: () => setDlg("change") }] : []),
    ...(actions.includes("declare_major") ? [{ key: "major", label: "Declare major incident", danger: true,
      title: "Flag it to everyone, link its child incidents and open a root-cause analysis", icon: <Siren size={14} />, onClick: onDeclare }] : []),
    ...(actions.includes("incident_report") ? [{ key: "report", label: "Incident report",
      title: "Open Reports → Incident reports with this ticket filled in", icon: <FileText size={14} />, onClick: () => router.push(incidentReportHref(t.name || name)) }] : []),
    // deploy 4: a change can be cancelled from its own page too, with a reason
    ...(t.process === "change" && canManage && !/^(closed|cancelled|rejected)$/i.test(t.approval_state || "") ? [{ key: "cancel_change",
      label: "Cancel change", danger: true, title: "End this change with a reason; a waiting approval is withdrawn and the SLA stops",
      icon: <Ban size={14} />, onClick: () => setDlg("cancel_change") }] : []),
  ];

  return (
    <div data-hd-header className="border-b border-slate-200 bg-white px-6 pb-3 pt-3">
      <BackLink fallback={list} label={listLabel} className="mb-1.5 inline-flex items-center gap-1.5 text-[11.5px] text-slate-400 hover:text-slate-600"><ArrowLeft size={13} /></BackLink>
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-[280px] flex-1">
          <div className="text-[11.5px] text-slate-400"><span className="font-mono">#{t.name || name}</span> · {processLabel(t.process)}{major?.is_major ? " · Major incident" : ""}</div>
          <h1 className="mt-0.5 line-clamp-2 text-[17px] font-semibold leading-snug tracking-[-0.01em] text-[var(--color-text)]" title={t.subject || undefined}>{t.subject || `Ticket ${name}`}</h1>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 empty:hidden">
            {/* owner #32: status, priority and SLA show once, in the right rail (no field twice on the page) */}
            {major?.is_major && <span className="inline-flex items-center gap-1 rounded-full bg-red-600 px-2 py-0.5 text-[11px] font-semibold text-white"><Siren size={11} /> Major</span>}
            <VipChip vip={data?.requester_vip} />
            {(t.severity || t.cve_id) && (
              <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700">
                <ShieldAlert size={11} />{[t.severity, t.cve_id].filter(Boolean).join(" · ")}
              </span>
            )}
          </div>
        </div>
        {/* owner #30: primary actions only (Reply, Resolve; Close once resolved; Reopen when finished); everything
            else is in More, per the process/state rules (_view.ts). Every button says what it does. */}
        <div className="flex max-w-full flex-wrap items-center justify-end gap-1.5">
          <AiMenu items={aiMenu(t, { isMajor: !!major?.is_major, canEdit, canManage, canResolve: !!data?.can_resolve, rca })} onPick={pick} busy={kb.busy} />
          {actions.includes("reply") && <button onClick={onReply} title="Write to the requester, or add an internal note" className={btnPrimary}><MessageSquare size={14} /> Reply</button>}
          {data?.can_resolve ? (
            <button onClick={onResolve} title="Mark the fix as done: add a resolution code and notes; the requester is told"
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 text-[12.5px] font-medium text-emerald-700 hover:bg-emerald-100"><CheckCircle2 size={14} /> Resolve</button>
          ) : data?.resolve_hint && (
            // r9: not resolvable from here: say why instead of hiding the button
            <button aria-disabled onClick={() => onNote(data.resolve_hint)} title={data.resolve_hint} className={`${btn} cursor-not-allowed !text-slate-400`}><CheckCircle2 size={14} /> Resolve</button>
          )}
          {canClose && t.status_category === "Resolved" && (
            <button onClick={() => act("status", { status: "Closed" }, "Ticket closed.")} title="Close it now that the requester confirmed the fix" className={btn}><XCircle size={14} /> Close</button>
          )}
          {reopenTo && <button onClick={() => act("status", { status: reopenTo }, `Ticket reopened: it is back in ${reopenTo}.`)} title={`Reopen it: move it back to ${reopenTo}`} className={btn}><RotateCcw size={14} /> Reopen</button>}
          {actions.includes("find_root_cause") && (
            <button onClick={() => (t.process === "change" ? setFinding(true) : goTab("rca", { view: null, run: "1", step: "analyse" }))}
              title={t.process === "change" ? "Raise a problem from this failed change (or link an open one) and run the RCA on it" : "Open Root cause and run the AI analysis on this incident"}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-white px-3 text-[12.5px] font-medium text-[#005B96] hover:bg-[#F5F9FC]"><Search size={14} /> Find root cause</button>
          )}
          <MoreMenu name={t.name || name} data={data} items={more} />
        </div>
        {dlg === "cancel_change" && <CancelChangeDialog id={t.name || name} onClose={() => setDlg(null)} onDone={() => { setDlg(null); done("Change cancelled."); }} />}
        {dlg === "escalate" && data?.escalation && <EscalateDialog t={t} esc={data.escalation} onClose={() => setDlg(null)} onDone={(m) => { setDlg(null); done(m); }} />}
        {(dlg === "problem" || dlg === "change") && <ConvertDialog base={base} target={dlg} onClose={() => setDlg(null)} />}
        {finding && <FindRootCauseDialog name={t.name || name} onClose={() => setFinding(false)}
          onDone={(msg) => { setFinding(false); done(msg); goTab("rca", { view: null, run: null }); }} />}
      </div>
    </div>
  );
}
