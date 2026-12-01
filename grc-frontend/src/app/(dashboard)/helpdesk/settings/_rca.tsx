"use client";

/** Help Desk Settings: the tenant's AI root cause analysis switches (GET/PUT /helpdesk/rca/settings). Reading
 *  takes helpdesk:settings:view, changing helpdesk:settings:manage (the API enforces both). */
import { useState } from "react";
import { usePermissions } from "@/hooks/usePermissions";
import { ErrorBanner, Loading, useHd } from "../_ui";
import { Btn, FormError, Note, Section, Toggle, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";

export { Sparkles as RcaIcon } from "lucide-react";

type RcaSettings = {
  rca_auto_major: boolean; rca_fixes: boolean; rca_drilldown: boolean; rca_ai_chains: boolean; rca_reanalyse_auto: boolean;
  drilldown_server_allows: boolean; memory_embeddings: boolean; memory_auto_playbooks: boolean; ai_configured: boolean;
};
type Key = "rca_auto_major" | "rca_fixes" | "rca_drilldown" | "rca_ai_chains" | "rca_reanalyse_auto" | "memory_embeddings" | "memory_auto_playbooks";

const SWITCHES: [Key, string][] = [
  ["rca_auto_major", "Analyse a major incident automatically when it is declared"],
  ["rca_fixes", "Allow fix plans: prepare, approve and run (each run needs approval)"],
  ["rca_drilldown", "Let the AI ask the evidence sources for more while it writes"],
  ["rca_ai_chains", "AI builds the cause chains"],
  ["rca_reanalyse_auto", "Re-analyse automatically when newer evidence arrives"],
  ["memory_embeddings", "Find similar past tickets by meaning (embeddings), not only by their words"],
  ["memory_auto_playbooks", "Draft playbooks automatically from resolved tickets"],
];

export function RcaSettingsSection() {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:settings:manage");
  const { data, loading, error, reload } = useHd<RcaSettings>("/helpdesk/rca/settings");
  const [draft, setDraft] = useState<Partial<Record<Key, boolean>>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const value = (k: Key) => (k in draft ? !!draft[k] : !!data?.[k]);

  const save = async () => {
    setBusy(true); setErr(null); setMsg(null);
    const r = await hdCall("put", "/helpdesk/rca/settings", draft);
    setBusy(false);
    if (r.ok) { setMsg("Settings saved."); setDraft({}); reload(); } else setErr(r.error || "Save failed.");
  };

  return (
    <Section title="AI root cause analysis" description="How the AI analyses Problems and major incidents, and what it may do with the result."
      action={canManage ? <Btn variant="primary" busy={busy} disabled={!Object.keys(draft).length} onClick={save}>Save changes</Btn> : undefined}>
      <HowThisWorks id="settings-rca">
        Agents run an analysis from the root cause analysis card on a Problem or major incident ticket; the AI reads the ticket&apos;s evidence
        and writes a likely cause and supporting chain for an agent to review. These switches turn the optional parts
        on or off for the whole workspace: running it automatically when a major incident is declared, re-running it
        when newer evidence arrives, letting it build cause chains, and allowing fix plans, where every run still
        needs an approval. Changes apply to the next analysis; finished analyses are not changed. Nothing here works
        until an AI provider is connected in Administration → AI provider.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      <FormError msg={err} />
      {msg && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{msg}</div>}
      {loading && !data ? <Loading what="settings" /> : data && (
        <div className="flex max-w-xl flex-col gap-3 rounded-xl border border-[#E2E5EC] bg-white p-4">
          {data.ai_configured === false && <Note>No AI is connected yet. Provider and keys are set in Administration → AI provider.</Note>}
          {SWITCHES.map(([k, label]) => (
            <div key={k} className="flex flex-col gap-0.5">
              {canManage
                ? <Toggle checked={value(k)} onChange={(v) => setDraft((d) => ({ ...d, [k]: v }))} label={label} />
                : <span className="text-[12.5px] text-[#334155]">{label}: <b>{value(k) ? "on" : "off"}</b></span>}
              {k === "rca_reanalyse_auto" && (
                <span className="pl-11 text-[11.5px] text-[#64748B]"
                  title="Newer evidence: an incident linked to an analysed major incident or Problem, or a reply or note on an analysed Problem. At most once every 30 minutes and 6 times a day per ticket.">
                  Re-runs about 5 minutes after newer evidence arrives. Off: the RCA card shows a &ldquo;Newer evidence&rdquo; banner instead.
                </span>
              )}
              {k === "rca_drilldown" && data.drilldown_server_allows === false && (
                <span className="pl-11 text-[11.5px] text-amber-700">The server does not allow the drill-down, so this has no effect.</span>
              )}
            </div>
          ))}
          {!canManage && <p className="text-[11.5px] text-[#94A3B8]">Read only: changing these needs the Help Desk settings manage permission.</p>}
        </div>
      )}
    </Section>
  );
}
