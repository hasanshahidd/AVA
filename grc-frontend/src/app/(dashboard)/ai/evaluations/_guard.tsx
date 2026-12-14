'use client';

/** What the tenant's CAIVA guardrails would have done to one prompt / answer during an experiment (observe mode:
 *  recorded, never enforced). Private file: not a route. */
import { ShieldAlert } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { guardLabel, type Hit, type Result } from './_api';

const VERB: Record<string, string> = { blocked: 'would have blocked', redacted: 'would have hidden', flagged: 'would have flagged' };

/** Observed hits grouped by what enforcing would have done: [{would, side, labels}] */
export function verdicts(g: Result['guardrails']) {
  const out: { would: string; side: 'prompt' | 'answer'; labels: string[]; details: string[] }[] = [];
  (['prompt', 'answer'] as const).forEach((side) => {
    const by = new Map<string, Hit[]>();
    (g?.[side] ?? []).filter((h) => h.action === 'observed').forEach((h) => by.set(h.would ?? 'flagged', [...(by.get(h.would ?? 'flagged') ?? []), h]));
    by.forEach((hits, would) => out.push({
      would, side, labels: Array.from(new Set(hits.map((h) => guardLabel(h.guardrail)))), details: hits.map((h) => h.detail ?? '').filter(Boolean),
    }));
  });
  return out;
}

export function GuardChips({ g, full = false }: { g: Result['guardrails']; full?: boolean }) {
  const vs = verdicts(g);
  if (!vs.length) return full ? <p className="m-0 text-[12px]" style={{ color: T.muted }}>No guardrail reacted to this question or its answer.</p> : null;
  return (
    <div className="flex flex-col gap-1">
      {vs.map((v) => {
        const blocked = v.would === 'blocked';
        const text = `CAIVA guardrails ${VERB[v.would] ?? `would have ${v.would}`}${v.side === 'answer' ? ' (answer)' : ''}: ${v.labels.join(', ')}`;
        return (
          <div key={`${v.side}-${v.would}`} data-guard-verdict={v.would}
            className="inline-flex max-w-full items-start gap-1 self-start rounded-md px-1.5 py-[2px] text-[11px] font-semibold"
            style={{ background: blocked ? '#FFF1E7' : '#FEF4E4', color: blocked ? '#9A3412' : '#92400E' }}
            title={v.details.join(' · ') || undefined}>
            <ShieldAlert size={12} className="mt-[1px] shrink-0" aria-hidden />
            <span>{text}{full && v.details.length > 0 && <span className="block font-normal">{v.details.join(' · ')}</span>}</span>
          </div>
        );
      })}
    </div>
  );
}
