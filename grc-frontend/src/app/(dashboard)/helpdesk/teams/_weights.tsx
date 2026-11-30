"use client";

// Member weights for the "Weighted" auto-assignment strategy (PUT /helpdesk/teams/{id}/weights).
// Private file: not a route.
import { useEffect, useState } from "react";
import { Btn, FormError, Input, Modal, hdCall } from "../_admin";

const MAX = 100;

export function TeamWeightsModal({ team, onClose, onSaved }: { team: any; onClose: () => void; onSaved: () => void }) {
  const members: any[] = Array.isArray(team?.members) ? team.members : [];
  const [w, setW] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setW(Object.fromEntries(members.map((m) => [m.user_id, String(m.weight ?? 1)])));
    setErr(null);
  }, [team]); // eslint-disable-line react-hooks/exhaustive-deps

  const bad = members.some((m) => {
    const n = Number(w[m.user_id]);
    return !Number.isInteger(n) || n < 1 || n > MAX;
  });
  const total = members.reduce((s, m) => s + (Number(w[m.user_id]) || 0), 0);
  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/helpdesk/teams/${team.id}/weights`,
      { weights: members.map((m) => ({ user_id: m.user_id, weight: Number(w[m.user_id]) })) });
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={onClose} title={`Assignment weights: ${team.team_name || team.name}`}
      subtitle="Used when Settings → General → Auto-assignment is Weighted."
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" busy={busy} disabled={bad || !members.length} onClick={save}>Save weights</Btn></>}>
      <FormError msg={err} />
      <p className="mb-3 text-[12.5px] text-slate-600">
        Each member gets new tickets in proportion to their weight (1–{MAX}). Weight 2 takes twice as many as weight 1.
        Only active Help Desk agents receive tickets; inactive ones are skipped whatever their weight.
      </p>
      {members.length === 0 ? <p className="text-[12.5px] text-slate-500">This team has no members yet. Add agents in Administration → Teams first.</p> : (
        <div className="grid gap-2">
          {members.map((m) => {
            const n = Number(w[m.user_id]) || 0;
            return (
              <div key={m.user_id} className="flex items-center gap-3">
                <span className="min-w-0 flex-1 truncate text-[13px] text-[#0F172A]">{m.name}</span>
                <span className="w-14 text-right text-[11.5px] text-slate-500">{total ? `${Math.round((n / total) * 100)}%` : "—"}</span>
                <Input type="number" min={1} max={MAX} step={1} aria-label={`Weight for ${m.name}`} className="!w-20"
                  value={w[m.user_id] ?? ""} onChange={(e) => setW({ ...w, [m.user_id]: e.target.value })} />
              </div>
            );
          })}
        </div>
      )}
    </Modal>
  );
}
