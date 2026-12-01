"use client";

/** r16 (owner): "when the root cause is known, suggest linking the other tickets with the same cause". A calm card:
 *  "N open incidents look like the same cause", each with its # (opens it), subject and reason chips, a tick per row
 *  (pre-ticked unless the only reason is the category) and ONE button. Suggestions only: nothing links until the
 *  click. Reads GET /tickets/{n}/same-cause (same_cause.py, no AI); the button POSTs /same-cause/link, which links
 *  through the problem's incident links (raising the problem from this incident when it has none). Nothing shows
 *  when there is nothing to suggest. Private file: not a route. */
import { useEffect, useState } from "react";
import Link from "next/link";
import { Link2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd } from "../../_ui";
import { Btn, FormError, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";

type Item = { name: string; subject?: string | null; status?: string | null; reasons: string[]; strong: boolean };
type Answer = { items: Item[]; target: { mode: "this" | "existing" | "new"; problem: string | null } | null };

export function SameCause({ name, onDone }: { name: string; onDone: (msg: string) => void }) {
  const { hasPermission } = usePermissions();
  const canLink = hasPermission("helpdesk:tickets:edit") && hasPermission("helpdesk:processes:manage");
  const { data, reload } = useHd<Answer>(`/helpdesk/tickets/${encodeURIComponent(name)}/same-cause`);
  const [picked, setPicked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const items = data?.items || [];
  useEffect(() => { setPicked(items.filter((i) => i.strong).map((i) => i.name)); }, [data]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!items.length || !data?.target) return null;
  const { mode, problem } = data.target;
  const go = mode === "this" ? "Link these incidents to this problem" : mode === "existing" ? `Link to problem #${problem}` : "Raise a problem and link them";
  const link = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/same-cause/link`, { incident_ids: picked.map(Number) });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "The incidents weren't linked. Refresh the page and try again."); return; }
    const n = r.data?.linked?.length || 0;
    onDone(`${n} incident${n === 1 ? "" : "s"} linked to ${r.data?.created ? "the new " : ""}problem #${r.data?.problem}.`);
    reload();
  };
  const toggle = (n: string) => setPicked((p) => (p.includes(n) ? p.filter((x) => x !== n) : [...p, n]));
  return (
    <section aria-label="Incidents with the same cause" className="rounded-xl border border-[#E2E5EC] bg-white px-4 py-3">
      <div className="flex items-center gap-2">
        <Link2 size={14} className="text-[#005B96]" />
        <h3 className="m-0 flex-1 text-[13px] font-semibold text-[#0F172A]">
          {items.length} open incident{items.length === 1 ? "" : "s"} look{items.length === 1 ? "s" : ""} like the same cause
        </h3>
        <HowThisWorks compact>
          Matched without AI on the same CVE or vulnerability finding, the same asset, a description similar to the root
          cause, and the same category (that alone is not ticked). Closed, cancelled, merged and already-linked incidents
          are left out. Nothing is linked until you click; who linked each one is recorded.
        </HowThisWorks>
      </div>
      <FormError msg={err} />
      <ul className="m-0 mt-2 list-none space-y-1 p-0">
        {items.map((i) => (
          <li key={i.name} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12.5px]">
            {canLink && <input type="checkbox" aria-label={`Link incident #${i.name}`} className="h-4 w-4 accent-[#005B96]"
              checked={picked.includes(i.name)} onChange={() => toggle(i.name)} />}
            <Link href={`/helpdesk/tickets/${encodeURIComponent(i.name)}`} className="font-mono text-[11.5px] text-[#005B96] hover:underline">#{i.name}</Link>
            <span className="min-w-0 flex-1 truncate text-slate-700" title={i.subject || undefined}>{i.subject || "(no subject)"}</span>
            {i.reasons.map((r) => <span key={r} className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">{r}</span>)}
          </li>
        ))}
      </ul>
      {canLink && (
        <div className="mt-2 flex justify-end">
          <Btn variant="primary" busy={busy} disabled={!picked.length} onClick={link}>{go}</Btn>
        </div>
      )}
    </section>
  );
}
