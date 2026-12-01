"use client";

/** The ticket page's header band (r14, owner on prod #82): #, process, subject and the status / priority / SLA chips
 *  on the left; on the right ONLY the inline Assignee picker, ONE primary button for the next step (the same one the
 *  progress line shows), the "AI" menu and the "More" menu (every other action). Private file: not a route. */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter } from "next/navigation";
import { ArrowLeft, ArrowUpCircle, Ban, Bug, Search, CheckCircle2, ChevronDown, Clock, FileText, GitPullRequest, RotateCcw, ShieldAlert, Siren, Sparkles, UserPlus, XCircle } from "lucide-react";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import { BackLink, processList } from "../../_back";
import { AI_OFF, useAiStatus } from "../../_ai_assist";
import { Avatar, Chip, PRIORITY_CHIP, changeSlaWaiting, dueWords, slaPaused, slaState } from "../../_ui";
import { useMyEmail } from "../../_me";
import { flowPosition } from "../../_flows";
import { EscalateDialog } from "./_escalate";
import { ConvertDialog } from "./_convert";
import { MoreMenu, type MoreItem } from "./_workspace";
import { VipChip } from "./_vip";
import { useCreateKbArticle } from "./_kbdraft";
import { aiMenu, assignLocked, headerActions, incidentReportHref, processLabel, type AiItem } from "./_view";
import { isEnded, rcaRules } from "./_rca_rules"; // rd-rca-kb: RCA per ITIL process
import { FindRootCauseDialog } from "./_find_root_cause";
import { CancelChangeDialog } from "../../changes/_cancel";
import { NextButton, ctxOf, type FlowProps } from "./_flow";
import { SlaVerdict } from "./_sla";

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
/** "Breached 6d" / "Due in 5h" / "SLA paused" for an open ticket; the final verdict once it is resolved. */
export function SlaChip({ t }: { t: any }) {
  const sla = t?.sla || {};
  if (changeSlaWaiting(t) || sla.cancelled || t?.agreement_status === "Not Applicable") return null;
  if (/resolved|closed/i.test(t.status_category || "")) return <SlaVerdict t={t} />;
  const response = !sla.first_responded_on && !!t.response_by;
  const due = response ? t.response_by : t.resolution_by;
  if (!due) return null;
  const s = slaState(due, false, false, sla.agreement_status === "Failed", null, false, slaPaused(t));
  const label = s.label === "Paused" ? "SLA paused" : dueWords(s.label);
  const tone = label.startsWith("Breached") ? "bg-red-100 text-red-700" : label === "SLA paused" ? "bg-slate-100 text-slate-500"
    : s.cls.includes("amber") ? "bg-amber-50 text-amber-700" : "bg-sky-50 text-sky-700";
  return (
    <span title={`${response ? "First response" : "Resolution"} deadline (SLA)`} className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${tone}`}>
      <Clock size={11} /> {label}
    </span>
  );
}

/** The inline Assignee: avatar + name (click to change), or "Assign to me" (and a picker) when nobody has it. */
function AssigneePicker({ t, data, agents, canEdit: can, assign }: { t: any; data: any; agents: any[]; canEdit: boolean; assign: FlowProps["assign"] }) {
  const canEdit = can && !assignLocked(t); // a closed / cancelled ticket shows its assignee, offers no assignment
  const me = useMyEmail();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  // owner #23: with a team, only its members who can take tickets (workable.py); else every agent
  const eligible: { email: string; name: string }[] | null = data?.assign?.eligible ?? null;
  const people = eligible ? eligible.map((e) => ({ value: e.email, label: e.name || e.email }))
    : agents.map((a) => ({ value: a.email || a.name || "", label: a.agent_name || a.email || a.name || "" }));
  const low = (v?: string | null) => (v || "").toLowerCase();
  const who = t.agent ? (people.find((x) => low(x.value) === low(t.agent))?.label
    || agents.find((a) => low(a.email) === low(t.agent))?.agent_name || t.agent) : "";
  const canTake = !!me && people.some((x) => low(x.value) === me);
  return (
    <div ref={ref} className="relative">
      {t.agent ? (
        <button disabled={!canEdit} onClick={() => setOpen((v) => !v)} title={canEdit ? `Assigned to ${who}: click to change` : `Assigned to ${who}`}
          className="inline-flex h-8 max-w-[200px] items-center gap-1.5 rounded-lg border border-slate-200 bg-white pl-1 pr-2 text-[12.5px] font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-default disabled:hover:bg-white">
          <Avatar name={who} size={24} /><span className="truncate">{who}</span>{canEdit && <ChevronDown size={13} className="shrink-0 text-slate-400" />}
        </button>
      ) : canEdit ? (
        <span className="inline-flex h-8 items-stretch overflow-hidden rounded-lg bg-[var(--color-base)] text-white">
          {canTake && (
            <button onClick={() => assign(me, undefined)} title="Make yourself the person working this ticket"
              className="inline-flex items-center gap-1.5 px-3 text-[12.5px] font-semibold hover:bg-white/10"><UserPlus size={13} /> Assign to me</button>
          )}
          <button onClick={() => setOpen((v) => !v)} aria-label="Pick someone to assign" title="Pick someone"
            className={`inline-flex items-center gap-1.5 text-[12.5px] font-semibold hover:bg-white/10 ${canTake ? "border-l border-white/25 px-2" : "px-3"}`}>
            {!canTake && <><UserPlus size={13} /> Assign</>}<ChevronDown size={13} />
          </button>
        </span>
      ) : <span className="text-[12.5px] text-slate-400">Unassigned</span>}
      {open && (
        <div className="absolute right-0 top-full z-50 mt-1 w-72 rounded-xl border border-slate-200 bg-white p-2 shadow-lg">
          {people.length ? (
            <ComboBoxInput ariaLabel="Assignee" value={t.agent || ""} allowCustom={false} displayLabelInsteadOfValue
              placeholder="Search people…" options={people} onChange={(v) => { setOpen(false); assign(v || null, undefined); }} />
          ) : (
            <p className="m-0 p-1 text-[12px] text-amber-800">{data?.assign?.reason || "No agent can take tickets yet: give someone the Help Desk agent role."}</p>
          )}
        </div>
      )}
    </div>
  );
}

export function TicketHeader({ t, data, name, base, canEdit, canManage, canConvert, rcaApproved, onNote, reload, act, onResolve, onDeclare, onAssist, goTab, flow, agents }: {
  t: any; data: any; name: string; base: string; canEdit: boolean; canManage: boolean; canConvert: boolean; rcaApproved: boolean;
  onNote: (msg: string) => void; reload: () => void;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  /** ai: open Resolve and fill it with AI straight away (the AI menu's "Suggest a resolution") */
  onResolve: (ai?: boolean) => void; onDeclare: () => void; onAssist: (kind: "summary" | "reply") => void;
  goTab: (tab: string, extra?: Record<string, string | null>) => void;
  /** the progress line's props: the header's primary button is the same next step */
  flow: FlowProps; agents: any[];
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
    else if (id === "resolution") onResolve(true);
    else if (id === "rca" && rca.mode === "own") goTab("rca", { view: null, run: isEnded(t) ? null : "1", step: "analyse" });
    else if (id === "rca") (rca.find ? setFinding(true) : goTab("rca", { view: null, run: null }));
    else if (id === "fill_record") goTab("rca", { view: null, run: null, step: "record", fill: "1" });
    else if (id === "kb") kb.create();
  };
  const [list, listLabel] = processList(t.process);
  const router = useRouter();
  const [dlg, setDlg] = useState<"escalate" | "problem" | "change" | "cancel_change" | null>(null);
  const esc = data?.escalation;
  const id = t.name || name;
  const cta = flowPosition(t, ctxOf(flow)).next?.cta;
  // r16 (prod #108): already under an open problem = open it, never raise a second one
  const underProblem = (data?.related?.problems || []).find((x: any) => !/closed|resolved|cancel/i.test(x.status || ""));
  // r14: every action but the next step lives in More (Resolve / Close / Reopen too, when they are not the next step)
  const more: MoreItem[] = [
    ...(canEdit && cta !== "resolve" && t.status_category !== "Resolved" && (data?.can_resolve || data?.resolve_hint) ? [{ key: "resolve", label: "Resolve",
      title: data?.can_resolve ? "Add a resolution code and notes; the requester is told" : String(data.resolve_hint), icon: <CheckCircle2 size={14} />,
      onClick: () => (data?.can_resolve ? onResolve() : onNote(data.resolve_hint)) }] : []),
    ...(canEdit && canClose && t.status_category === "Resolved" && cta !== "close" ? [{ key: "close", label: "Close", title: "Close it now that the requester confirmed the fix",
      icon: <XCircle size={14} />, onClick: () => { void act("status", { status: "Closed" }, "Ticket closed."); } }] : []),
    ...(canEdit && reopenTo ? [{ key: "reopen", label: "Reopen", title: `Move it back to ${reopenTo}`, icon: <RotateCcw size={14} />,
      onClick: () => { void act("status", { status: reopenTo }, `Ticket reopened: it is back in ${reopenTo}.`); } }] : []),
    ...(actions.includes("find_root_cause") ? [{ key: "find", label: "Find root cause",
      title: t.process === "change" ? "Raise a problem from this failed change (or link an open one) and run the RCA on it" : "Open Root cause and run the AI analysis",
      icon: <Search size={14} />, onClick: () => (t.process === "change" ? setFinding(true) : goTab("rca", { view: null, run: "1", step: "analyse" })) }] : []),
    ...(actions.includes("escalate") && esc?.can_escalate && canEdit ? [{ key: "escalate", label: `Escalate to tier L${esc.level + 1}`,
      title: `Move it to the next support tier (now L${esc.level}) with a reason; the team lead is told`, icon: <ArrowUpCircle size={14} />, onClick: () => setDlg("escalate") }] : []),
    ...(underProblem ? [{ key: "problem", label: `Open problem #${underProblem.name}`, title: "This incident is linked to that problem: its root cause and workaround are there",
      icon: <Bug size={14} />, onClick: () => router.push(`/helpdesk/tickets/${encodeURIComponent(underProblem.name)}`) }] : []),
    ...(canConvert && actions.includes("convert_problem") && !underProblem ? [{ key: "problem", label: "Convert to problem",
      title: "Create a linked problem record to find the cause behind this incident", icon: <Bug size={14} />, onClick: () => setDlg("problem") }] : []),
    ...(canConvert && actions.includes("raise_change") ? [{ key: "change", label: "Raise change request",
      title: "Create a linked draft change to deliver the fix", icon: <GitPullRequest size={14} />, onClick: () => setDlg("change") }] : []),
    ...(actions.includes("declare_major") ? [{ key: "major", label: "Declare major incident", danger: true,
      title: "Flag it to everyone, link its child incidents and open a root-cause analysis", icon: <Siren size={14} />, onClick: onDeclare }] : []),
    ...(actions.includes("incident_report") ? [{ key: "report", label: "Incident report",
      title: "Open Reports → Incident reports with this ticket filled in", icon: <FileText size={14} />, onClick: () => router.push(incidentReportHref(id)) }] : []),
    // deploy 4: a change can be cancelled from its own page too, with a reason
    ...(t.process === "change" && canManage && !/^(closed|cancelled|rejected)$/i.test(t.approval_state || "") ? [{ key: "cancel_change",
      label: "Cancel change", danger: true, title: "End this change with a reason; a waiting approval is withdrawn and the SLA stops",
      icon: <Ban size={14} />, onClick: () => setDlg("cancel_change") }] : []),
  ];

  return (
    <div data-hd-header className="border-b border-slate-200 bg-white px-6 py-2.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <BackLink fallback={list} label={listLabel} className="inline-flex h-8 shrink-0 items-center gap-1 whitespace-nowrap rounded-lg px-2 text-[12px] font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-700"><ArrowLeft size={16} /></BackLink>
        <div className="min-w-[260px] flex-1">
          <div className="flex min-w-0 items-baseline gap-2">
            <span className="shrink-0 text-[12px] text-slate-400"><span className="font-mono">#{id}</span> · {processLabel(t.process)}</span>
            <h1 className="m-0 min-w-0 truncate text-[16px] font-semibold leading-snug text-[var(--color-text)]" title={t.subject || undefined}>{t.subject || `Ticket ${name}`}</h1>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            <Chip value={t.status} />
            {t.priority && <Chip value={t.priority} map={PRIORITY_CHIP} />}
            <SlaChip t={t} />
            {major?.is_major && <span className="inline-flex items-center gap-1 rounded-full bg-red-600 px-2 py-0.5 text-[11px] font-semibold text-white"><Siren size={11} /> Major</span>}
            <VipChip vip={data?.requester_vip} />
            {(t.severity || t.cve_id) && (
              <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
                <ShieldAlert size={11} />{[t.severity, t.cve_id].filter(Boolean).join(" · ")}
              </span>
            )}
          </div>
        </div>
        <div className="flex max-w-full flex-wrap items-center justify-end gap-1.5">
          <AssigneePicker t={t} data={data} agents={agents} canEdit={canEdit} assign={flow.assign} />
          {/* the Assignee control already offers "Assign to me": no second one */}
          {cta !== "assign_me" && <NextButton {...flow} />}
          <AiMenu items={aiMenu(t, { isMajor: !!major?.is_major, canEdit, canManage, canResolve: !!data?.can_resolve, rca })} onPick={pick} busy={kb.busy} />
          <MoreMenu name={id} data={data} items={more} />
        </div>
        {dlg === "cancel_change" && <CancelChangeDialog id={id} onClose={() => setDlg(null)} onDone={() => { setDlg(null); done("Change cancelled."); }} />}
        {dlg === "escalate" && data?.escalation && <EscalateDialog t={t} esc={data.escalation} onClose={() => setDlg(null)} onDone={(m) => { setDlg(null); done(m); }} />}
        {(dlg === "problem" || dlg === "change") && <ConvertDialog base={base} target={dlg} onClose={() => setDlg(null)} />}
        {finding && <FindRootCauseDialog name={id} onClose={() => setFinding(false)}
          onDone={(msg) => { setFinding(false); done(msg); goTab("rca", { view: null, run: null }); }} />}
      </div>
    </div>
  );
}
