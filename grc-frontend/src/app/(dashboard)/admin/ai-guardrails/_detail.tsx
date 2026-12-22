'use client';

/** The right-hand panel for the selected guardrail: what it does, which AI features, its options and limits, its engine. */
import { Lock } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { MODE_LABELS, type GuardCatalog, type GuardSettings, type GuardSettingsResponse } from '@/lib/interactive/aiGuardrails';

export type Row = GuardSettings['guardrails'][string];
export const LOCK_TIP = 'Locked on: only an Administrator can change this';

export function LockMark({ size = 14 }: { size?: number }) {
  return (
    <span title={LOCK_TIP} aria-label={LOCK_TIP} role="img" data-lock className="inline-flex align-middle" style={{ color: '#92400E' }}>
      <Lock size={size} aria-hidden />
    </span>
  );
}

export function Switch({ on, disabled, onChange, label }: { on: boolean; disabled: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={() => onChange(!on)}
      className="relative inline-flex h-[20px] w-[36px] shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-60"
      style={{ background: on ? T.base : '#CBD5E1' }}>
      <span className="absolute h-[16px] w-[16px] rounded-full bg-white shadow transition-all" style={{ left: on ? 18 : 2 }} />
    </button>
  );
}

const H = ({ children }: { children: string }) => <h3 className="mb-1 text-[11.5px] font-bold uppercase tracking-wide" style={{ color: T.muted }}>{children}</h3>;

export function GuardDetail({ g, row, features, locked, canChange, usage, onChange }: {
  g: GuardCatalog['guardrails'][number]; row: Row; features: GuardCatalog['features']; locked: boolean; canChange: boolean;
  usage: GuardSettingsResponse['usage'] | null; onChange: (next: Row) => void;
}) {
  const all = row.features === 'all';
  const picked = all ? [] : (row.features as string[]);
  const setFeature = (key: string, v: boolean) => onChange({ ...row, features: v ? [...picked, key] : picked.filter((k) => k !== key) });
  const off = !canChange;
  return (
    <aside className="flex min-w-0 flex-col overflow-hidden rounded-xl border bg-white" style={{ borderColor: T.border }} data-tile data-tile-title={g.label} data-guard-detail={g.key}>
      <header className="flex items-start justify-between gap-2 border-b px-4 py-2.5" style={{ background: T.soft, borderColor: T.border }}>
        <div className="min-w-0">
          <h2 className="flex items-center gap-1.5 text-[14px] font-bold leading-snug" style={{ color: T.text }}>{g.label}{locked && <LockMark />}</h2>
          <p className="text-[12px]" style={{ color: T.muted }}>{!row.enabled ? 'Off' : g.key === 'own_rules' ? `On · ${(row.rules ?? []).length} rule${(row.rules ?? []).length === 1 ? '' : 's'}` : `On · ${MODE_LABELS[row.mode] ?? row.mode}`}</p>
        </div>
      </header>
      <div className="flex flex-col gap-3 px-4 py-3">
        <p className="text-[12.5px] leading-snug" style={{ color: T.ink2 }} data-detail-description>{g.description}</p>
        {locked && off && <p className="rounded-md px-2 py-1 text-[12px] font-semibold" style={{ background: '#FEF4E4', color: '#92400E' }} data-locked-note>{LOCK_TIP}.</p>}
        <div>
          <H>Applies to</H>
          <label className="flex items-center gap-2 text-[12.5px] font-semibold" style={{ color: T.text }}>
            <input type="checkbox" checked={all} disabled={off} data-scope-all onChange={(e) => onChange({ ...row, features: e.target.checked ? 'all' : [] })} /> All AI features
          </label>
          {!all && (
            <div className="mt-1.5 grid grid-cols-1 gap-x-3 gap-y-1 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2" data-scope-list>
              {features.map((f) => (
                <label key={f.key} className="flex items-start gap-1.5 text-[12px] leading-snug" style={{ color: T.ink2 }}>
                  <input type="checkbox" className="mt-0.5" checked={picked.includes(f.key)} disabled={off} data-scope-feature={f.key} onChange={(e) => setFeature(f.key, e.target.checked)} />
                  <span>{f.label}</span>
                </label>
              ))}
            </div>
          )}
        </div>
        <Options g={g.key} row={row} off={off} onChange={onChange} usage={usage} />
        <p className="border-t pt-2 text-[11.5px]" style={{ color: T.muted, borderColor: T.line }} data-powered-by><b className="font-semibold" style={{ color: T.ink2 }}>Engine:</b> {g.powered_by}</p>
      </div>
    </aside>
  );
}

function Options({ g, row, off, onChange, usage }: { g: string; row: Row; off: boolean; onChange: (r: Row) => void; usage: GuardSettingsResponse['usage'] | null }) {
  const check = (field: 'include_network' | 'llm_self_check', label: string, note: string) => (
    <div><H>Option</H>
      <label className="flex items-start gap-2 text-[12.5px]" style={{ color: T.ink2 }}>
        <input type="checkbox" className="mt-0.5" checked={!!row[field]} disabled={off} data-extra={field} onChange={(e) => onChange({ ...row, [field]: e.target.checked })} />
        <span><b className="font-semibold" style={{ color: T.text }}>{label}</b><span className="block text-[11.5px]" style={{ color: T.muted }}>{note}</span></span>
      </label>
    </div>
  );
  if (g === 'own_rules') {
    return <div><H>Rules</H><a href="#own-rules" className="text-[12.5px] font-semibold hover:underline" style={{ color: T.base }} data-own-rules-link>Add, change and test the rules in &ldquo;Your own block rules&rdquo; below</a></div>;
  }
  if (g === 'pii') return check('include_network', 'Also hide IP addresses and internal host names', 'Off by default: fix advice needs to name the host.');
  if (g === 'injection') return check('llm_self_check', 'Also ask the AI to double-check', 'One extra AI call per request, shown in AI usage.');
  if (g === 'tool_allowlist') {
    return (
      <div><H>Allowed tools</H>
        <input type="text" disabled={off} value={(row.tools ?? []).join(', ')} data-extra="tools" placeholder="Comma separated" aria-label="Allowed tools, comma separated"
          onChange={(e) => onChange({ ...row, tools: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })}
          className="w-full rounded-md border px-2 py-1 text-[12.5px]" style={{ borderColor: T.border }} />
      </div>
    );
  }
  if (g !== 'audit') return null;
  const lim = row.limits ?? { daily_calls: null, monthly_tokens: null, monthly_cost_usd: null };
  const field = (k: keyof typeof lim, label: string) => (
    <label className="flex items-center justify-between gap-2 text-[12.5px] font-semibold" style={{ color: T.text }}>{label}
      <input type="number" min={0} disabled={off} value={lim[k] ?? ''} placeholder="No limit" data-limit={k}
        onChange={(e) => onChange({ ...row, limits: { ...lim, [k]: e.target.value === '' ? null : Number(e.target.value) } })}
        className="w-[130px] shrink-0 rounded-md border px-2 py-1 text-[12.5px] font-normal" style={{ borderColor: T.border }} />
    </label>
  );
  return (
    <div><H>Limits</H>
      <div className="flex flex-col gap-1.5">
        {field('daily_calls', 'AI calls per day')}{field('monthly_tokens', 'Tokens per month')}{field('monthly_cost_usd', 'Cost per month (USD)')}
      </div>
      {usage && (
        <p className="mt-1.5 text-[11.5px]" style={{ color: T.muted }} data-usage-now>
          Used so far: {usage.calls_today.toLocaleString()} AI calls today · {usage.tokens_month.toLocaleString()} tokens and ${usage.cost_month.toFixed(2)} this month.
        </p>
      )}
    </div>
  );
}
