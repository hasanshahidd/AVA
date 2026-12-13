'use client';

/** The "Bad when" rule editor for a connector field with no built-in rule (backend risk_posture/custom_fields.py). */
import type { TelField, TelRule } from '@/lib/interactive/telemetry';
import { clamp, num } from './edit';

const RULE_OPTS: Record<string, [string, string][]> = {
  bool: [['yes', 'risky if Yes'], ['no', 'risky if No']],
  enum: [['in', 'risky if one of…'], ['not_in', 'risky unless one of…'], ['empty', 'risky if empty']],
  number: [['above', 'risky above…'], ['below', 'risky below…']],
  date: [['older', 'risky if older than … days'], ['past', 'risky if the date has passed']],
  list: [['empty', 'risky if empty']],
};
const ruleKind = (r: TelRule | null): string => !r ? '' : 'when' in r ? (r.when ? 'yes' : 'no') : 'values' in r ? r.mode : 'empty' in r ? 'empty'
  : 'above' in r ? 'above' : 'below' in r ? 'below' : 'older_than_days' in r ? 'older' : 'past';
function makeRule(kind: string, prev: TelRule | null): TelRule | null {
  const values = prev && 'values' in prev ? prev.values : [];
  switch (kind) {
    case 'yes': return { when: true };
    case 'no': return { when: false };
    case 'in': case 'not_in': return { values, mode: kind };
    case 'empty': return { empty: true };
    case 'above': return { above: 0 };
    case 'below': return { below: 0 };
    case 'older': return { older_than_days: 30 };
    case 'past': return { past: true };
    default: return null;
  }
}

/** One-click rule for a plain field: a select by type, then its one parameter inline. */
export default function RuleControl({ f, rule, disabled, onChange }: { f: TelField; rule: TelRule | null; disabled: boolean; onChange: (r: TelRule | null) => void }) {
  const kind = ruleKind(rule);
  const opts = RULE_OPTS[f.type] ?? RULE_OPTS.enum;
  // w-auto + min-w-max + shrink-0: the select is as wide as its longest option, never squeezed by the table cell
  const sel = 'h-auto w-auto min-w-max shrink-0 rounded border py-0.5 pl-1 pr-6 text-[11px] leading-[1.3] disabled:bg-slate-50 ' + (kind ? 'border-slate-300 text-slate-700' : 'border-amber-300 bg-amber-50 text-amber-800');
  const values = rule && 'values' in rule ? rule.values : [];
  const extra = values.filter((v) => !f.seen_values.includes(v));
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-1">
      <select value={kind} disabled={disabled} onChange={(e) => onChange(makeRule(e.target.value, rule))} className={sel} aria-label={`${f.label} rule`}>
        <option value="">set a rule…</option>
        {opts.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
      </select>
      {rule && 'values' in rule ? (
        <>
          {f.seen_values.map((v) => (
            <label key={v} className="flex items-center gap-0.5 rounded border border-slate-200 bg-white px-1 text-[10px] text-slate-600">
              <input type="checkbox" disabled={disabled} checked={values.includes(v)} aria-label={`${f.label} value ${v}`}
                onChange={(e) => onChange({ ...rule, values: e.target.checked ? [...values, v] : values.filter((x) => x !== v) })} />{v}
            </label>
          ))}
          <input key={extra.join('|')} defaultValue={extra.join(', ')} disabled={disabled} placeholder={f.seen_values.length ? 'other values, comma-separated' : 'values, comma-separated'}
            onBlur={(e) => onChange({ ...rule, values: [...values.filter((v) => f.seen_values.includes(v)), ...e.target.value.split(',').map((s) => s.trim()).filter(Boolean)] })}
            className="w-[150px] rounded border border-slate-300 px-1 py-0.5 text-[10.5px]" aria-label={`${f.label} values`} />
        </>
      ) : null}
      {rule && ('above' in rule || 'below' in rule) ? (
        <input type="number" disabled={disabled} value={'above' in rule ? rule.above : rule.below} className={num} aria-label={`${f.label} threshold`}
          onChange={(e) => onChange('above' in rule ? { above: Number(e.target.value) || 0 } : { below: Number(e.target.value) || 0 })} />
      ) : null}
      {rule && 'older_than_days' in rule ? (
        <input type="number" min={1} max={3650} disabled={disabled} value={rule.older_than_days} className={num} aria-label={`${f.label} days`}
          onChange={(e) => onChange({ older_than_days: clamp(e.target.value, 1, 3650) })} />
      ) : null}
    </span>
  );
}
