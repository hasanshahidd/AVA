"use client";

/**
 * Bulk actions for the ticket list. Each change goes through the SAME per-ticket
 * endpoints the detail page uses (status / update / assign), so RBAC, transition
 * rules, audit, SLA recompute and notifications all apply per ticket. Results are
 * reported per ticket: a refused transition on one never blocks the others.
 */
import { useState } from "react";
import { X } from "lucide-react";
import { hdCall } from "../_admin";

type Kind = "status" | "priority" | "team" | "agent";

const CALL: Record<Kind, (v: string) => { path: (n: string) => string; body: any }> = {
  status: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/status`, body: { status: v } }),
  priority: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/update`, body: { priority: v } }),
  team: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/assign`, body: { team: v } }),
  agent: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/assign`, body: { agent: v } }),
};

const BATCH = 5; // concurrent requests, so "select all" can't flood the API / DB pool

async function applyAll(names: string[], kind: Kind, value: string) {
  const { path, body } = CALL[kind](value);
  const failed: { name: string; err: string }[] = [];
  for (let i = 0; i < names.length; i += BATCH) {
    await Promise.all(names.slice(i, i + BATCH).map(async (n) => {
      const r = await hdCall("post", path(encodeURIComponent(n)), body);
      // some endpoints answer 200 with {ok:false,error} (e.g. an illegal status transition)
      const err = !r.ok ? r.error : r.data?.ok === false ? r.data?.error || "refused" : null;
      if (err) failed.push({ name: n, err });
    }));
  }
  return failed;
}

const SEL =
  "h-8 rounded-[9px] border border-white/30 bg-white/10 px-2 text-[12.5px] text-white outline-none [&>option]:text-[#0F172A]";

export function BulkBar({ selected, statuses, priorities, teams, agents, onDone, onClear }: {
  selected: string[];
  statuses: string[];
  priorities: string[];
  teams: string[];
  agents: { email: string; label: string }[];
  onDone: (msg: string) => void;
  onClear: () => void;
}) {
  const [busy, setBusy] = useState(false);
  if (!selected.length) return null;

  const run = async (kind: Kind, value: string) => {
    if (!value) return;
    setBusy(true);
    const failed = await applyAll(selected, kind, value);
    setBusy(false);
    const okCount = selected.length - failed.length;
    onDone(
      failed.length
        ? `Updated ${okCount} of ${selected.length}. Not changed: ${failed.map((f) => `#${f.name} (${f.err})`).join("; ")}`
        : `Updated ${okCount} ticket${okCount === 1 ? "" : "s"}.`,
    );
  };

  const pick = (kind: Kind, label: string, opts: { v: string; l: string }[]) => (
    <select aria-label={label} disabled={busy} value="" className={SEL}
      onChange={(e) => run(kind, e.target.value)}>
      <option value="">{label}…</option>
      {opts.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
    </select>
  );
  const plain = (xs: string[]) => xs.map((x) => ({ v: x, l: x }));

  return (
    <div role="region" aria-label="Bulk actions"
      className="sticky top-0 z-10 flex flex-wrap items-center gap-2 rounded-xl !bg-[#005B96] px-4 py-2.5 text-white shadow-sm">
      <span className="text-[13px] font-semibold">{selected.length} selected</span>
      {pick("status", "Set status", plain(statuses))}
      {pick("priority", "Set priority", plain(priorities))}
      {pick("team", "Assign team", plain(teams))}
      {pick("agent", "Assign agent", agents.map((a) => ({ v: a.email, l: a.label })))}
      {busy && <span className="text-[12px] opacity-80">Applying…</span>}
      <button onClick={onClear} className="ml-auto inline-flex items-center gap-1 text-[12.5px] opacity-90 hover:opacity-100">
        <X size={14} /> Clear selection
      </button>
    </div>
  );
}
