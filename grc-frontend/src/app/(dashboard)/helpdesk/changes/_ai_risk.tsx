"use client";

/**
 * AI risk assessment card on a change (RFP row 46). GET/POST /helpdesk/changes/{id}/ai-risk.
 * The AI reads evidence the server gathers (type, plans, affected CIs, linked incidents / problems,
 * similar past changes, freezes and clashes) and picks impact x likelihood from the tenant's risk
 * matrix. It never sets the risk: a person presses Apply.
 */
import { useState } from "react";
import { Check, Loader2, ShieldAlert, Sparkles } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd, timeAgo } from "../_ui";
import { Btn, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";

interface Evidence { id: string; kind: string; text: string }
interface Factor { title: string; weight: "high" | "medium" | "low"; evidence: Evidence[] }
interface Assessment {
  id: number; level: string; impact: string | null; likelihood: string | null; confidence: number | null;
  summary: string | null; factors: Factor[]; mitigations: string[];
  created_by: string | null; created_at: string | null; applied_at: string | null; applied_by: string | null;
}
interface RiskResp { configured: boolean; message: string | null; current_risk: string | null; finished: boolean; assessment: Assessment | null }

const LEVEL_STYLE = (level: string) =>
  /very|critical|severe/i.test(level) ? "bg-red-100 text-red-800 border-red-200"
    : /high/i.test(level) ? "bg-orange-100 text-orange-800 border-orange-200"
    : /medium|moderate/i.test(level) ? "bg-amber-100 text-amber-800 border-amber-200"
    : "bg-emerald-100 text-emerald-800 border-emerald-200";
const WEIGHT_DOT: Record<string, string> = { high: "bg-red-500", medium: "bg-amber-500", low: "bg-slate-400" };
const nice = (s?: string | null) => (s || "").replace(/_/g, " ");

export function AiRiskCard({ t, onChanged }: { t: any; onChanged: () => void }) {
  const { data, loading, error, reload } = useHd<RiskResp>(`/helpdesk/changes/${encodeURIComponent(t.name)}/ai-risk`);
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:processes:manage");
  const [busy, setBusy] = useState<"" | "assess" | "apply">("");
  const [err, setErr] = useState<string | null>(null);
  const a = data?.assessment ?? null;

  const assess = async () => {
    setBusy("assess"); setErr(null);
    const r = await hdCall("post", `/helpdesk/changes/${encodeURIComponent(t.name)}/ai-risk`);
    setBusy("");
    if (!r.ok) { setErr(r.error || "The assessment could not be made. Try again."); return; }
    if (r.data?.configured === false) { setErr(r.data.message || "AI risk assessment is off."); return; }
    reload();
  };
  const apply = async () => {
    if (!a) return;
    setBusy("apply"); setErr(null);
    const r = await hdCall("post", `/helpdesk/changes/${encodeURIComponent(t.name)}/ai-risk/${a.id}/apply`);
    setBusy("");
    if (!r.ok) { setErr(r.error || "The risk level could not be applied. Try again."); return; }
    reload();
    onChanged();
  };

  const current = (data?.current_risk ?? t.change_risk) || "";
  const applied = !!a && current.toLowerCase() === a.level.toLowerCase();
  return (
    <div className="space-y-2.5 rounded-xl border border-slate-200 bg-white p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400">
          <Sparkles size={12} /> AI risk assessment
        </span>
        {canManage && data?.configured && !data.finished && (
          <Btn onClick={assess} busy={busy === "assess"} disabled={!!busy} icon={<ShieldAlert size={13} />}>
            {a ? "Re-assess" : "Assess risk"}
          </Btn>
        )}
      </div>
      <HowThisWorks id="change-ai-risk">
        The AI reads this change&apos;s type and plans, the affected CIs and how critical or exposed they are, linked
        incidents and problems, how similar past changes went in their reviews, and any freeze or clash in the window.
        It picks impact and likelihood from your change risk matrix (Service Desk Admin → Governance), so the level is always one
        of yours. Each factor shows the evidence it rests on. Nothing changes until you press <b>Apply</b>; the risk
        decides whether the change needs CAB when it is submitted.
      </HowThisWorks>

      {loading ? (
        <div className="flex items-center gap-1.5 text-[12px] text-slate-400"><Loader2 size={13} className="animate-spin" /> Loading…</div>
      ) : error ? (
        <p className="text-[12px] text-rose-700">{error}</p>
      ) : !data?.configured ? (
        <p className="text-[12px] text-slate-500">{data?.message || "AI risk assessment is off: an admin can connect an AI provider in Administration → AI provider."}</p>
      ) : !a ? (
        <p className="text-[12px] text-slate-500">
          {canManage ? "No assessment yet. Press Assess risk once the plans and affected CIs are filled in." : "No assessment yet. A change manager can run one."}
        </p>
      ) : (
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`rounded-full border px-2 py-0.5 text-[12px] font-semibold capitalize ${LEVEL_STYLE(a.level)}`}>{nice(a.level)}</span>
            {a.impact && a.likelihood && (
              <span className="text-[11.5px] text-slate-500">impact {nice(a.impact)} × likelihood {nice(a.likelihood)}</span>
            )}
            {a.confidence != null && <span className="text-[11.5px] text-slate-400">· {Math.round(a.confidence * 100)}% sure</span>}
          </div>
          {a.summary && <p className="text-[12.5px] leading-relaxed text-slate-700">{a.summary}</p>}
          <div>
            <div className="mb-1 text-[11px] font-medium text-slate-400">Top factors</div>
            <ul className="space-y-1.5">
              {a.factors.map((f, i) => (
                <li key={i} className="text-[12px]">
                  <div className="flex items-start gap-1.5 font-medium text-slate-800">
                    <span className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${WEIGHT_DOT[f.weight] || WEIGHT_DOT.medium}`} title={`${f.weight} weight`} />
                    {f.title}
                  </div>
                  <ul className="ml-3 mt-0.5 space-y-0.5 border-l border-slate-200 pl-2">
                    {f.evidence.map((e) => <li key={e.id} className="text-[11.5px] text-slate-500">{e.text}</li>)}
                  </ul>
                </li>
              ))}
            </ul>
          </div>
          {a.mitigations.length > 0 && (
            <div>
              <div className="mb-1 text-[11px] font-medium text-slate-400">Recommended mitigations</div>
              <ul className="list-disc space-y-0.5 pl-4 text-[12px] text-slate-700">
                {a.mitigations.map((m, i) => <li key={i}>{m}</li>)}
              </ul>
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2">
            <span className="text-[11px] text-slate-400">
              Assessed {timeAgo(a.created_at || "")}{a.created_by ? ` by ${a.created_by}` : ""}
              {a.applied_at ? ` · applied by ${a.applied_by || "—"}` : ""}
            </span>
            {applied ? (
              <span className="inline-flex items-center gap-1 text-[11.5px] font-medium text-emerald-700"><Check size={12} /> Risk is {nice(a.level)}</span>
            ) : canManage && !data.finished ? (
              <Btn variant="primary" onClick={apply} busy={busy === "apply"} disabled={!!busy}>Apply {nice(a.level)}</Btn>
            ) : null}
          </div>
        </div>
      )}
      {err && <p role="alert" className="text-[12px] text-rose-700">{err}</p>}
    </div>
  );
}
