"use client";

/** The fault map (from Avacom fault-map ui/fault-panel.tsx and ui/fault-map.tsx): what failed, why the RCA thinks
 *  so, the cause, the first fix steps, and the system drawn as a graph of its modules and components. */
import { useHd } from "../../_ui";
import type { FaultMap } from "./_rca_types";
import { Block, CARD, CONFIDENCE_TONE, Pill, RISK_TONE, TONE, rcaBase } from "./_rca_parts";
import { FaultGraph } from "./_rca_faultgraph";

/** `empty`: what to show when there is no map yet (the Fault map sub-tab says why; elsewhere nothing). */
export function FaultMapBrief({ name, empty = null }: { name: string; empty?: React.ReactNode }) {
  const { data } = useHd<FaultMap>(`${rcaBase(name)}/fault-map`);
  if (!data) return null;
  if (data.outcome === "not_analyzed" || (!data.brief && !data.modules?.length)) return <>{empty}</>;
  const b = data.brief;
  return (
    <Block title={`Fault map · ${data.system?.name || "this ticket"}`}
      intro="The system this ticket hit, from the CMDB and the RCA: red marks the way from the system to the root cause. Drag to pan, use the controls to zoom.">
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
          <div className="flex flex-col gap-2 border-t border-slate-100 pt-3">
            <FaultGraph map={data} />
            {data.hidden_components > 0 && <p className="text-[12px] text-slate-400">{data.hidden_components} less involved component{data.hidden_components === 1 ? "" : "s"} left off.</p>}
            {!data.topology && <p className="text-[12px] text-slate-400">The CMDB has no relationships for these components, so the parts come from the tickets and the RCA alone.</p>}
          </div>
        )}
      </div>
    </Block>
  );
}
