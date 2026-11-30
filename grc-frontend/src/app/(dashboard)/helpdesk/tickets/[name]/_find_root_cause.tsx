"use client";

/** "Find root cause" (rd-rca-kb): an incident or a failed change finds its root cause through a Problem. The agent
 *  raises a new problem from this ticket (pre-filled and linked, as Convert does) or links it to an open problem —
 *  the ones holding similar incidents are suggested first — and the RCA runs on that problem. Needs
 *  helpdesk:tickets:edit + helpdesk:processes:manage (as the API: POST /helpdesk/tickets/{name}/find-root-cause,
 *  audited). Private file: not a route. */
import { useState } from "react";
import { Search } from "lucide-react";
import { Btn, FormError, Modal, hdCall } from "../../_admin";
import { useHd } from "../../_ui";

type Candidate = { name: string; subject?: string | null; status?: string | null; suggested: boolean; reason?: string | null; linked: number };
type RootCause = { rules: { find: boolean; why: string | null }; candidates: Candidate[] };

export function FindRootCauseDialog({ name, onClose, onDone }: { name: string; onClose: () => void; onDone: (msg: string) => void }) {
  const { data, loading, error } = useHd<RootCause>(`/helpdesk/tickets/${encodeURIComponent(name)}/root-cause`);
  const [pick, setPick] = useState<string>(""); // "" = raise a new problem
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const cands = data?.candidates || [];
  const go = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/find-root-cause`, pick ? { problem: pick } : {});
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't find the root cause. Try again.");
    const d = r.data || {};
    onDone(`${d.created ? `Problem #${d.problem} raised from this ticket` : `Linked to problem #${d.problem}`}. `
      + (d.rca_started ? (d.note || "The root cause analysis is running on it.") : d.note || ""));
  };
  const row = (value: string, title: React.ReactNode, sub?: React.ReactNode) => (
    <label key={value || "new"} className={`flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2 text-[12.5px] ${pick === value ? "border-[#005B96]/40 bg-[#005B96]/[0.04]" : "border-slate-200 hover:bg-slate-50"}`}>
      <input type="radio" name="problem" checked={pick === value} onChange={() => setPick(value)} className="mt-0.5 h-4 w-4 accent-[#005B96]" />
      <span className="min-w-0"><span className="block font-medium text-slate-800">{title}</span>{sub && <span className="block text-[11.5px] text-slate-500">{sub}</span>}</span>
    </label>
  );
  return (
    <Modal open onClose={() => !busy && onClose()} title="Find root cause"
      subtitle="The root cause analysis runs on a problem; one problem's RCA covers every ticket linked to it."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" icon={<Search size={14} />} busy={busy} disabled={loading || !data?.rules.find} onClick={go}>
          {pick ? "Link and run RCA" : "Raise problem and run RCA"}
        </Btn></>}>
      <FormError msg={err || error || (data && !data.rules.find ? data.rules.why : null)} />
      {loading && !data ? <p className="text-[12.5px] text-slate-400">Loading open problems…</p> : (
        <div className="flex max-h-[50vh] flex-col gap-1.5 overflow-y-auto">
          {row("", "Raise a new problem from this ticket", "Pre-filled from this ticket and linked to it.")}
          {cands.length > 0 && <div className="pt-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-slate-400">Or link to an open problem</div>}
          {cands.map((c) => row(c.name, <>#{c.name} {c.subject || "Untitled problem"}</>,
            <>{c.suggested && <span className="mr-1 rounded bg-emerald-50 px-1.5 py-0.5 font-semibold text-emerald-700">Suggested</span>}
              {[c.reason, c.status, `${c.linked} linked ticket${c.linked === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}</>))}
        </div>
      )}
    </Modal>
  );
}

/** The button the change's post-implementation review shows for a failed or rolled-back change. */
export function FindRootCauseButton({ name, onDone }: { name: string; onDone: (msg: string) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Btn icon={<Search size={14} />} onClick={() => setOpen(true)}>Find root cause</Btn>
      {open && <FindRootCauseDialog name={name} onClose={() => setOpen(false)} onDone={(m) => { setOpen(false); onDone(m); }} />}
    </>
  );
}
