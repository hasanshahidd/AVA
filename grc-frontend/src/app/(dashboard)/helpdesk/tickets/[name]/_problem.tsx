"use client";

/** Problem record shown inline on a problem ticket (root cause, workaround, known error,
 *  linked incidents). Editing reuses the Problems page's ProblemPanel. */
import { useState } from "react";
import Link from "next/link";
import { Bug, Pencil } from "lucide-react";
import { ProblemPanel, linkedIds } from "../../problems/_panel";
import { RichView } from "@/components/editor/RichView";

function Row({ label, value }: { label: string; value?: string | null }) {
  return (
    <div>
      <div className="text-[10.5px] font-semibold uppercase tracking-wide text-slate-400">{label}</div>
      <div className="mt-0.5 whitespace-pre-wrap break-words text-[13px] text-slate-600">{value ? <RichView value={value} /> : <span className="text-slate-300">Not recorded yet</span>}</div>
    </div>
  );
}

export function ProblemCard({ t, onChanged }: { t: any; onChanged: () => void }) {
  const [edit, setEdit] = useState(false);
  const incidents = linkedIds(t.linked_incident_ids);
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="mb-2 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400">
        <Bug size={13} /> Problem record
        {t.known_error && <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[10.5px] normal-case text-amber-700">Known error</span>}
        <button onClick={() => setEdit(true)} className="ml-auto inline-flex items-center gap-1 font-semibold normal-case text-[var(--color-base)] hover:underline">
          <Pencil size={12} /> Edit
        </button>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Row label="Root cause" value={t.root_cause} />
        <Row label="Workaround" value={t.workaround} />
        {t.symptom && <Row label="Symptom" value={t.symptom} />}
        {t.problem_resolution && <Row label="Permanent fix" value={t.problem_resolution} />}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[12px] text-slate-500">
        <span className="font-semibold text-slate-400">Linked incidents:</span>
        {incidents.length === 0 ? <span className="text-slate-300">none</span> : incidents.map((i) => (
          <Link key={i} href={`/helpdesk/tickets/${i}`} className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-[var(--color-base)] hover:underline">#{i}</Link>
        ))}
      </div>
      {/* link/unlink save immediately inside the panel, so refresh on any close */}
      {edit && <ProblemPanel problem={t} onClose={() => { setEdit(false); onChanged(); }} onChanged={() => { setEdit(false); onChanged(); }} />}
    </div>
  );
}
