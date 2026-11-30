"use client";

/**
 * Settings → Feedback options → Low-rating follow-up. One setting on the HD
 * Settings row (csat_followup_threshold, 0 = off, default 2 stars of 5).
 */
import { useState } from "react";
import { Btn, Field, FormError, Section, Select, hdCall } from "../_admin";
import { useHd } from "../_ui";
import { HowThisWorks } from "../_how";

export function CsatFollowupCard() {
  const { data, loading, reload } = useHd<any>("/helpdesk/settings");
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const value = draft ?? String(data?.csat_followup_threshold ?? 2);

  const save = async () => {
    setBusy(true); setErr(null); setMsg(null);
    const r = await hdCall("post", "/helpdesk/settings", { csat_followup_threshold: Number(value) });
    setBusy(false);
    if (r.ok) { setMsg("Saved."); setDraft(null); reload(); } else setErr(r.error || "Save failed.");
  };

  return (
    <Section title="Low-rating follow-up"
      description="Win back unhappy customers: a poor rating automatically opens a follow-up ticket for a lead to call them."
      action={<Btn variant="primary" busy={busy} onClick={save} disabled={loading}>Save</Btn>}>
      <FormError msg={err} />
      {msg && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{msg}</div>}
      <div className="rounded-xl border border-[#E2E5EC] bg-white p-4">
        <div className="max-w-xs">
          <Field label="Open a follow-up when the rating is at or below">
            <Select value={value} onChange={(e) => setDraft(e.target.value)} disabled={loading}>
              <option value="0">Off — never open a follow-up</option>
              {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n} star{n === 1 ? "" : "s"} of 5</option>)}
            </Select>
          </Field>
        </div>
        <div className="mt-3"><HowThisWorks id="hd-csat-followup">
          when a requester rates a ticket (portal or the email rating link) at or below this,
          a ticket “Low CSAT follow-up: #…” opens, linked to the original. It goes to the original ticket&apos;s team (or the
          original agent&apos;s team), assigned to that team&apos;s lead, who gets a bell and email. Teams without a lead
          route it as usual. One follow-up per ticket, even if the customer rates again. Set team leads under
          Administration → Teams.
        </HowThisWorks></div>
      </div>
    </Section>
  );
}
