"use client";

/**
 * Requester portal building blocks (rd-portal), in the Help Desk kit's look (_kit.tsx): a page shell with a
 * breadcrumb and a header band (title left, actions right), plain status words, the priority + SLA line,
 * radio cards, a question wrapper, a step indicator and a draft banner. Private file: not a route.
 */
import type { ReactNode } from "react";
import Link from "next/link";
import {
  AppWindow, Building2, Check, ChevronRight, Clock, Database, FolderOpen, History, KeyRound, Laptop, Mail, Printer,
  ShieldCheck, Users, Wallet, Wifi, type LucideIcon,
} from "lucide-react";
import { statusTone, useHd } from "../_ui";
import { type Choice, slaSentence } from "./_priority";
import { iconKey } from "./request/_catalogue";

const CAT_ICON: Record<string, LucideIcon> = {
  hardware: Laptop, software: AppWindow, access: KeyRound, network: Wifi, mail: Mail, print: Printer,
  security: ShieldCheck, facility: Building2, people: Users, finance: Wallet, data: Database, other: FolderOpen,
};
/** A catalogue category's icon, from its name. */
export function CategoryIcon({ name, size = 20 }: { name: string; size?: number }) {
  const Icon = CAT_ICON[iconKey(name)] || FolderOpen;
  return <Icon size={size} strokeWidth={1.75} />;
}

// ── page shell ──────────────────────────────────────────────────────────────
export function PortalPage({ icon: Icon, title, subtitle, actions, crumbs = [], children }: {
  icon: LucideIcon; title: string; subtitle: string; actions?: ReactNode;
  /** between "Self-service" and the title */
  crumbs?: { label: string; href: string }[];
  children: ReactNode;
}) {
  return (
    <div className="flex w-full flex-col gap-3 text-[#0F172A]">{/* r13: full width of the main area (owner: no padding) */}
      <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-[12px] text-[#64748B]">
        <Link href="/helpdesk/portal" className="hover:text-[#005B96] hover:underline">Self-service</Link>
        {crumbs.map((c) => (
          <span key={c.href} className="inline-flex items-center gap-1">
            <ChevronRight size={13} className="text-[#CBD5E1]" />
            <Link href={c.href} className="hover:text-[#005B96] hover:underline">{c.label}</Link>
          </span>
        ))}
        <ChevronRight size={13} className="text-[#CBD5E1]" />
        <span className="font-semibold text-[#0F172A]">{title}</span>
      </nav>
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#E2E5EC] bg-white px-4 py-3">
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[#005B96]/10 text-[#005B96]"><Icon size={21} strokeWidth={1.75} /></div>
          <div className="min-w-0">
            <h1 className="m-0 text-[18px] font-semibold">{title}</h1>
            <p className="m-0 text-[12.5px] text-[#64748B]">{subtitle}</p>
          </div>
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  );
}

// ── status words ────────────────────────────────────────────────────────────
/** qa5: the ONE wording of each request bucket: the filter, its count tile and the status chip all say it. */
export const BUCKET_LABEL = { awaiting: "Awaiting your reply", approval: "Waiting for approval" } as const;
const FRIENDLY: Record<string, string> = {
  open: "Received", new: "Received", replied: BUCKET_LABEL.awaiting, in_progress: "In progress",
  paused: "On hold", on_hold: "On hold", resolved: "Resolved", closed: "Closed", cancelled: "Cancelled",
  // a tenant's own status name stays in the database; only its chip reads as the filter does
  pending_approval: BUCKET_LABEL.approval, awaiting_approval: BUCKET_LABEL.approval, waiting_for_approval: BUCKET_LABEL.approval,
};
const k = (s?: string | null) => (s || "").toLowerCase().replace(/\s+/g, "_");
/** The agent's status in the requester's words (a tenant's own status names keep their wording). */
export const friendlyStatus = (s?: string | null) => FRIENDLY[k(s)] || (s ? s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, " ") : "Received");

export type Bucket = "open" | "awaiting" | "approval" | "resolved" | "closed";
/** Which tile / filter a request counts in. */
export function bucketOf(t: any): Bucket {
  const s = k(t?.status);
  if (/cancel|closed/.test(s)) return "closed";
  if (t?.status_category === "Resolved" || /resolved/.test(s)) return "resolved";
  if (s === "replied") return "awaiting";
  if (["pending", "pending_approval", "draft"].includes(k(t?.approval_state))) return "approval";
  return "open";
}

export function StatusChip({ status }: { status?: string | null }) {
  const word = friendlyStatus(status);
  return <span className={`inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${statusTone(word)}`}>{word}</span>;
}

// ── priority + SLA ──────────────────────────────────────────────────────────
type Preview = { priority: string | null; hint: string | null; response: string | null; resolution: string | null; window: string | null };
const PRIO_TONE: Record<string, string> = {
  P1: "bg-red-100 text-red-700", P2: "bg-orange-100 text-orange-700", P3: "bg-amber-100 text-amber-700",
  P4: "bg-sky-100 text-sky-700", P5: "bg-slate-100 text-slate-600",
};

export function usePriorityPreview(impact: string, urgency: string, process: string) {
  return useHd<Preview>(`/helpdesk/priority-preview?impact=${encodeURIComponent(impact)}&urgency=${encodeURIComponent(urgency)}&process=${encodeURIComponent(process)}`);
}

/** "Priority: P2 – High · SLA: first response within 1h, resolution within 8h (business hours)" — the same
 *  matrix and targets the ticket gets on create (Settings → Priority targets / SLA). */
export function PriorityLine({ impact, urgency, process, boxed = true }: { impact: string; urgency: string; process: string; boxed?: boolean }) {
  const { data, loading } = usePriorityPreview(impact, urgency, process);
  const sla = data ? slaSentence(data) : "";
  const body = !impact || !urgency ? <span className="text-[#64748B]">Answer {!impact ? "who is affected" : "how urgent it is"} to see the priority and response times.</span>
    : loading ? <span className="text-[#94A3B8]">Working out the priority…</span>
    : !data?.priority ? <span className="text-[#64748B]">The team sets the priority when they pick it up.</span>
    : (
      <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <span className="font-semibold text-[#334155]">Priority:</span>
        <span className={`rounded-full px-2 py-0.5 text-[11.5px] font-bold ${PRIO_TONE[(data.priority.match(/^P\d/) || [""])[0]] || "bg-slate-100 text-slate-700"}`}
          title={data.hint || undefined}>{data.priority}</span>
        {sla && <><span className="text-[#CBD5E1]">·</span><span className="font-semibold text-[#334155]">SLA:</span><span>{sla}</span></>}
      </span>
    );
  if (!boxed) return <div className="text-[12.5px] text-[#475569]" aria-live="polite">{body}</div>;
  return (
    <div aria-live="polite" className="flex items-start gap-2 rounded-[10px] border border-[#E2E5EC] bg-[#FAFBFD] px-3 py-2 text-[12.5px] text-[#475569]">
      <Clock size={14} className="mt-0.5 shrink-0 text-[#005B96]" /> {body}
    </div>
  );
}

// ── questions ───────────────────────────────────────────────────────────────
/** A question: label (+ where its answer came from) above the control, error after an attempt, hint below. */
export function Question({ label, n, required, tag, hint, error, children }: {
  label: string; n?: number; required?: boolean; tag?: ReactNode; hint?: string; error?: string | null; children: ReactNode;
}) {
  return (
    <div data-invalid={error ? "" : undefined}
      className={`flex flex-col gap-1.5 rounded-lg ${error ? "ring-2 ring-rose-200 ring-offset-4" : ""}`}>
      <div className="flex flex-wrap items-center gap-2">
        {n != null && <span className="grid h-5 w-5 place-items-center rounded-full bg-[#005B96] text-[11px] font-bold text-white">{n}</span>}
        <span className="text-[13px] font-semibold text-[#0F172A]">{label}{required && <span className="text-rose-500"> *</span>}</span>
        {tag}
      </div>
      {children}
      {error ? <span role="alert" className="text-[12px] font-medium text-rose-600">{error}</span>
        : hint ? <span className="text-[11.5px] text-[#94A3B8]">{hint}</span> : null}
    </div>
  );
}

/** The one-line key for the red asterisks. */
export function RequiredLegend() {
  return <p className="m-0 text-[11.5px] text-[#94A3B8]"><span className="text-rose-500">*</span> required</p>;
}

/** After Next / Send found a gap: bring the first highlighted question into view and put the cursor in it once
 *  (deploy 4). Runs after the render that shows the messages; nothing is trapped. */
export function showFirstInvalid() {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const q = document.querySelector<HTMLElement>("[data-invalid]");
    if (!q) return;
    q.scrollIntoView({ behavior: "smooth", block: "center" });
    q.querySelector<HTMLElement>("input, select, textarea, [contenteditable='true'], button[role='radio'], button")?.focus({ preventScroll: true });
  }));
}

const DOT: Record<string, string> = { low: "bg-sky-400", medium: "bg-amber-400", high: "bg-red-500" };
/** Pick-one cards (a radio group). */
export function ChoiceCards({ id, label, options, value, onChange, cols = 3 }: {
  id?: string; label: string; options: Choice[]; value: string; onChange: (v: string) => void; cols?: 2 | 3;
}) {
  return (
    <div id={id} role="radiogroup" aria-label={label} className={`grid gap-2 ${cols === 3 ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
      {options.map((o) => {
        const on = value === o.value;
        return (
          <button key={o.value} type="button" role="radio" aria-checked={on} onClick={() => onChange(o.value)}
            className={`cursor-pointer rounded-xl border px-3.5 py-2.5 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#005B96]/40 ${
              on ? "border-[#005B96] bg-[#005B96]/5 shadow-sm" : "border-[#E2E5EC] bg-white hover:border-[#005B96]/40"}`}>
            <span className="flex items-center gap-2">
              <span className={`h-2 w-2 shrink-0 rounded-full ${DOT[o.value] || "bg-slate-400"}`} aria-hidden="true" />
              <span className="text-[13px] font-semibold">{o.label}</span>
              {on && <Check size={13} className="ml-auto text-[#005B96]" aria-hidden="true" />}
            </span>
            <span className="mt-0.5 block text-[11.5px] text-[#64748B]">{o.hint}</span>
          </button>
        );
      })}
    </div>
  );
}

// ── steps ───────────────────────────────────────────────────────────────────
/** Numbered progress. Finished steps are buttons that go back (answers are kept). */
export function StepIndicator({ steps, step, onJump }: { steps: string[]; step: number; onJump: (i: number) => void }) {
  return (
    <nav aria-label="Progress" className="rounded-xl border border-[#E2E5EC] bg-white px-4 py-3">
      <ol className="m-0 flex list-none items-center gap-2 p-0">
        {steps.map((label, i) => {
          const done = i < step, active = i === step, last = i === steps.length - 1;
          const dot = (
            <span className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-[12px] font-semibold ${
              done ? "bg-emerald-500 text-white" : active ? "bg-[#005B96] text-white ring-4 ring-[#005B96]/15" : "bg-[#EEF1F5] text-[#94A3B8]"}`}>
              {done ? <Check size={14} strokeWidth={3} /> : i + 1}
            </span>
          );
          const text = <span className={`text-[12.5px] font-medium ${active ? "text-[#0F172A]" : done ? "text-emerald-700" : "hidden text-[#94A3B8] xl:inline"}`}>{label}</span>;
          return (
            <li key={label} aria-current={active ? "step" : undefined} className={`flex items-center gap-2 ${last ? "" : "flex-1"}`}>
              {done ? (
                <button type="button" onClick={() => onJump(i)} title={`Back to ${label} (your answers are kept)`}
                  className="flex items-center gap-2 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400">{dot}{text}</button>
              ) : <>{dot}{text}</>}
              {!last && <span className={`h-0.5 min-w-3 flex-1 rounded-full ${done ? "bg-emerald-300" : "bg-[#E2E5EC]"}`} />}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** "We kept your unsaved answers" with Start over. */
export function DraftBanner({ onDiscard }: { onDiscard: () => void }) {
  return (
    <div role="status" className="flex flex-wrap items-center gap-2 rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-900">
      <History size={14} className="shrink-0" />
      <span className="flex-1">We restored the answers you hadn&apos;t sent yet. Files have to be added again.</span>
      <button type="button" onClick={onDiscard} className="rounded-md px-2 py-0.5 font-semibold text-amber-900 hover:bg-amber-100">Start over</button>
    </div>
  );
}

/** A side card with a header band (the kit's Card, compact). */
export function SideCard({ title, icon: Icon, children }: { title: string; icon?: LucideIcon; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-[#E2E5EC] bg-white">
      <div className="flex items-center gap-1.5 border-b border-[#EEF1F5] px-4 py-2.5">
        {Icon && <Icon size={14} className="text-[#005B96]" />}
        <h3 className="m-0 text-[13px] font-bold">{title}</h3>
      </div>
      <div className="p-4 text-[12.5px] text-[#475569]">{children}</div>
    </section>
  );
}

/** "What happens next" steps. */
export function NextSteps({ items }: { items: ReactNode[] }) {
  return (
    <ol className="m-0 flex list-none flex-col gap-2 p-0">
      {items.map((it, i) => (
        <li key={i} className="flex items-start gap-2">
          <span className="mt-px grid h-5 w-5 shrink-0 place-items-center rounded-full bg-[#005B96]/10 text-[11px] font-bold text-[#005B96]">{i + 1}</span>
          <span>{it}</span>
        </li>
      ))}
    </ol>
  );
}
