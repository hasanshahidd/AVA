"use client";

/**
 * Governance → Risk matrix: a change's risk level and CAB requirement from its impact × likelihood.
 * Both axes run lowest first (Very low → Very high), like the priority matrix and the new-ticket
 * form; levels are stored as codes (very_high) and always shown as words (Very high).
 * Private file: not a route.
 */
import { useMemo, useState } from "react";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { RefreshBtn, useHd } from "../../_ui";
import { KpiStrip, KpiTile } from "../../_kit";
import { FormError, Section, Select } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { AddLevel, AxisAdders, G, Gate, MatrixGrid, call, toList, useAct } from "./_gov_ui";
import { RISK_LEVELS, axisOf, levelLabel, riskKey } from "./_gov_order";

// Tone per level: badge + soft cell backdrop, so the grid reads like a heat-map at a glance.
const RISK_TONE: Record<string, { chip: string; cell: string }> = {
  very_low: { chip: "bg-emerald-50 text-emerald-700 ring-emerald-200", cell: "bg-emerald-50/50" },
  low: { chip: "bg-sky-50 text-sky-700 ring-sky-200", cell: "bg-sky-50/60" },
  medium: { chip: "bg-amber-50 text-amber-700 ring-amber-200", cell: "bg-amber-50/60" },
  high: { chip: "bg-orange-50 text-orange-700 ring-orange-200", cell: "bg-orange-50/70" },
  very_high: { chip: "bg-red-50 text-red-700 ring-red-200", cell: "bg-red-50/70" },
  critical: { chip: "bg-red-100 text-red-800 ring-red-300", cell: "bg-red-100/60" },
};

export function RiskBadge({ level }: { level?: string | null }) {
  const tone = RISK_TONE[riskKey(level)]?.chip || "bg-slate-100 text-slate-600 ring-slate-200";
  return <span className={`inline-flex rounded-full px-2 py-0.5 text-[11.5px] font-semibold ring-1 ring-inset ${tone}`}>{levelLabel(level)}</span>;
}

// r16: a level is stored lower-case (the server keeps one row per cell whatever the case), so new axis levels match it
const cellKey = (v: string) => v.toLowerCase().replace(/\s+/g, " ").trim();

const scrollToGrid = () => document.getElementById("risk-grid")?.scrollIntoView({ behavior: "smooth" });

export function RiskMatrixTab() {
  const hd = useHd<any>(`${G}/risk-matrix`);
  const ct = useHd<any>(`${G}/change-types`);
  const { err, busy, act } = useAct(hd.reload);
  const [extraImpacts, setExtraImpacts] = useState<string[]>([]);
  const [extraLikelihoods, setExtraLikelihoods] = useState<string[]>([]);
  const cells: any[] = toList(hd.data, "cells");
  const impacts = useMemo(() => axisOf([...cells.map((c) => c.impact), ...extraImpacts], ["low", "medium", "high"]), [cells, extraImpacts]);
  const likelihoods = useMemo(() => axisOf([...cells.map((c) => c.likelihood), ...extraLikelihoods], ["low", "medium", "high"]), [cells, extraLikelihoods]);
  const find = (i: string, l: string) => cells.find((c) => c.impact === i && c.likelihood === l);

  const put = (i: string, l: string, level: string, cab: boolean) =>
    act(`${i}|${l}`, () => call("put", `${G}/risk-matrix`, { impact: i, likelihood: l, risk_level: level, cab_required: cab }));
  const clear = (c: any, i: string, l: string) => act(`${i}|${l}`, () => call("delete", `${G}/risk-matrix/${c.id}`));

  const total = impacts.length * likelihoods.length;
  const set = impacts.reduce((n, i) => n + likelihoods.filter((l) => find(i, l)).length, 0);
  const levels = RISK_LEVELS.filter((k) => cells.some((c) => riskKey(c.risk_level) === k))
    .concat(Array.from(new Set(cells.map((c) => riskKey(c.risk_level)))).filter((k) => !RISK_LEVELS.includes(k)));
  const cab = cells.filter((c) => c.cab_required).length;
  const types: any[] = toList(ct.data, "change_types");
  const autoTypes = types.filter((t) => t.auto_approve && !t.requires_cab);

  return (
    <Section title="Change risk matrix" description="Risk level and CAB requirement for a change, from its impact and likelihood. Changes save immediately."
      action={<div className="flex items-center gap-2">
        <RefreshBtn onClick={hd.reload} loading={hd.loading} />
        <Link href="/helpdesk/settings/approvals?tab=change-types" className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[13px] font-medium text-slate-700 hover:bg-slate-50">Change types <ArrowRight size={14} /></Link>
      </div>}>
      <HowThisWorks id="gov-risk-matrix">
        A change&apos;s risk comes from its impact (rows) and how likely it is to go wrong (columns). A cell marked
        <b> CAB required</b> sends every change with that risk to the Change Advisory Board, even a type that would
        otherwise be approved automatically (such as Standard). Both axes run from the lowest level to the highest, the
        same order as the priority matrix. A cell left as Not set adds no CAB requirement: the change type decides.
      </HowThisWorks>
      {!hd.loading && !hd.error && (
        <KpiStrip>
          <KpiTile label="Combinations set" value={`${set} of ${total}`} tone={set < total ? "warn" : "good"}
            sub={set < total ? `${total - set} not set` : "every combination has a risk"}
            hint="Impact × likelihood cells that have a risk level. The grid is below." onClick={scrollToGrid} />
          <KpiTile label="Risk levels used" value={levels.length} sub={levels.map(levelLabel).join(", ") || "none yet"}
            hint="The distinct risk levels the grid gives. The grid is below." onClick={scrollToGrid} />
          <KpiTile label="Cells needing CAB" value={`${cab} of ${set}`} tone={cab ? "default" : "warn"}
            sub="force a CAB review" hint="Cells whose risk sends a change to the CAB. The grid is below." onClick={scrollToGrid} />
          <KpiTile label="Change types" value={ct.loading ? "…" : types.length}
            sub={ct.loading ? "" : `${autoTypes.length} auto-approve unless a cell needs CAB`}
            hint="Change types whose approval this matrix can override. Opens Change types." href="/helpdesk/settings/approvals?tab=change-types" />
        </KpiStrip>
      )}
      <div id="risk-grid" />
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="risk matrix">
        <MatrixGrid rows={impacts} cols={likelihoods} rowLabel="Impact" colLabel="Likelihood"
          cell={(i, l) => {
            const c = find(i, l);
            const k = `${i}|${l}`;
            const key = c ? riskKey(c.risk_level) : "";
            const opts = c && !RISK_LEVELS.includes(key) ? [...RISK_LEVELS, key] : RISK_LEVELS;
            return (
              <div className={`space-y-1.5 rounded-lg p-2 transition-colors ${c ? RISK_TONE[key]?.cell || "bg-slate-50" : ""}`}>
                <Select value={key} disabled={busy === k}
                  aria-label={`Risk level for ${levelLabel(i)} impact, ${levelLabel(l)} likelihood`}
                  onChange={(e) => { const v = e.target.value; if (!v) { if (c) clear(c, i, l); } else put(i, l, v, c ? !!c.cab_required : true); }}>
                  <option value="">Not set</option>
                  {opts.map((o) => <option key={o} value={o}>{levelLabel(o)}</option>)}
                </Select>
                {c && (
                  <label className="flex items-center gap-2 text-xs text-slate-600">
                    <input type="checkbox" checked={!!c.cab_required} disabled={busy === k}
                      onChange={(e) => put(i, l, key, e.target.checked)} />
                    CAB required
                    <span className="ml-auto"><RiskBadge level={c.risk_level} /></span>
                  </label>
                )}
              </div>
            );
          }} />
        <AxisAdders>
          <AddLevel label="Add impact level" onAdd={(v) => setExtraImpacts((x) => [...x, cellKey(v)])} />
          <AddLevel label="Add likelihood level" onAdd={(v) => setExtraLikelihoods((x) => [...x, cellKey(v)])} />
        </AxisAdders>
      </Gate>
    </Section>
  );
}
