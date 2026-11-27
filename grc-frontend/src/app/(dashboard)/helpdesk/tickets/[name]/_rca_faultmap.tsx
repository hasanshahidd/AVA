"use client";

/** The fault map in brief (from Avacom fault-map ui/fault-panel.tsx, without the React Flow graph): what failed,
 *  why the RCA thinks so, the cause, the first fix steps, and the components grouped by module with their state. */
import { useHd } from "../../_ui";
import type { FaultMap } from "./_rca_types";
import { Block, CARD, CONFIDENCE_TONE, Pill, RISK_TONE, TONE, rcaBase } from "./_rca_parts";

const STATE: Record<string, [string, string]> = {
  root_cause: ["root cause", TONE.red], affected: ["affected", TONE.amber], ruled_out: ["ruled out", TONE.gray], uninvolved: ["not involved", TONE.gray],
};

export function FaultMapBrief({ name }: { name: string }) {
  const { data } = useHd<FaultMap>(`${rcaBase(name)}/fault-map`);
  if (!data || data.outcome === "not_analyzed" || (!data.brief && !data.modules?.length)) return null;
  const b = data.brief;
  return (
    <Block title={`Fault map · ${data.system?.name || "this ticket"}`}>
      <div className={`${CARD} flex flex-col gap-3 p-4 text-[13px] text-slate-600`}>
        {b && (
          <div className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-slate-800">{b.component}</span>
              <Pill cls={CONFIDENCE_TONE[b.confidence] ?? TONE.gray}>{b.confidence} confidence</Pill>
            </div>
            {b.what && <p><span className="font-medium text-slate-700">What: </span>{b.what}</p>}
            {b.why?.length > 0 && <div><span className="font-medium text-slate-700">Why: </span><ul className="ml-4 list-disc">{b.why.map((w, i) => <li key={i}>{w}</li>)}</ul></div>}
            {b.cause && <p><span className="font-medium text-slate-700">Cause: </span>{b.cause}</p>}
            {b.fix?.length > 0 && (
              <div><span className="font-medium text-slate-700">Fix{b.fix_steps > b.fix.length ? ` (first ${b.fix.length} of ${b.fix_steps})` : ""}: </span>
                <ol className="ml-4 list-decimal">{b.fix.map((f, i) => <li key={i}>{f.action}{f.host ? ` on ${f.host}` : ""} <Pill cls={RISK_TONE[f.risk as keyof typeof RISK_TONE] ?? TONE.gray}>{f.risk} risk</Pill></li>)}</ol>
              </div>
            )}
            {b.owner?.team && <p><span className="font-medium text-slate-700">Owner: </span>{b.owner.team}{b.owner.reason ? ` (${b.owner.reason})` : ""}</p>}
          </div>
        )}
        {data.modules?.length > 0 && (
          <div className="grid gap-2 border-t border-slate-100 pt-3 sm:grid-cols-2">
            {data.modules.map((m) => (
              <div key={m.name} className="flex flex-col gap-1">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{m.name}</span>
                {m.components.map((c) => {
                  const [label, cls] = STATE[c.state] ?? [c.state, TONE.gray];
                  return (
                    <div key={c.id} className="flex flex-wrap items-center gap-1.5" title={c.reason}>
                      <span className="text-slate-700">{c.name}</span>
                      <Pill cls={cls}>{label}</Pill>
                      {c.fault && <span className="text-[12px] text-slate-400">{c.fault.label || c.fault.name}</span>}
                      {c.alerts_count > 0 && <span className="text-[12px] text-slate-400">· {c.alerts_count} alert{c.alerts_count === 1 ? "" : "s"}</span>}
                    </div>
                  );
                })}
              </div>
            ))}
            {data.hidden_components > 0 && <p className="text-[12px] text-slate-400 sm:col-span-2">{data.hidden_components} less involved component{data.hidden_components === 1 ? "" : "s"} left off.</p>}
          </div>
        )}
      </div>
    </Block>
  );
}
