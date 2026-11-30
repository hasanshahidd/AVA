'use client';

/** Settings tab: the 12 guardrails in 4 boxes (On/Off, mode, which AI features), locks, Save/Cancel/Reset, Test a prompt. */
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Lock } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { guardApi, MODE_LABELS, type GuardCatalog, type GuardSettings, type GuardSettingsResponse } from '@/lib/interactive/aiGuardrails';
import { Box } from './_box';
import { GuardTestBox } from './_test';

type Row = GuardSettings['guardrails'][string];
const clone = <X,>(x: X): X => JSON.parse(JSON.stringify(x));
const errText = (e: unknown) => {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof d === 'string' ? d : 'Could not save. Please try again.';
};

function Switch({ on, disabled, onChange, label }: { on: boolean; disabled: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={() => onChange(!on)}
      className="relative inline-flex h-[22px] w-[40px] shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-60"
      style={{ background: on ? T.base : '#CBD5E1' }}>
      <span className="absolute h-[18px] w-[18px] rounded-full bg-white shadow transition-all" style={{ left: on ? 20 : 2 }} />
    </button>
  );
}

function GuardrailRow({ g, row, features, locked, canChange, onChange }: {
  g: GuardCatalog['guardrails'][number]; row: Row; features: GuardCatalog['features']; locked: boolean; canChange: boolean;
  onChange: (next: Row) => void;
}) {
  const [scopeOpen, setScopeOpen] = useState(false);
  const all = row.features === 'all';
  const picked = all ? [] : (row.features as string[]);
  const setFeature = (key: string, v: boolean) => onChange({ ...row, features: v ? [...picked, key] : picked.filter((k) => k !== key) });
  const off = !canChange;
  return (
    <div className="border-b px-4 py-3 last:border-b-0" style={{ borderColor: T.line }} data-guardrail={g.key} data-locked={locked ? '1' : '0'}>
      <div className="flex items-start gap-3">
        <Switch on={row.enabled} disabled={off} onChange={(v) => onChange({ ...row, enabled: v })} label={`${g.label}: ${row.enabled ? 'on' : 'off'}`} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="text-[13.5px] font-bold" style={{ color: T.text }}>{g.label}</span>
            {locked && (
              <span className="inline-flex items-center gap-1 rounded px-1.5 py-[1px] text-[11px] font-semibold" style={{ background: '#FEF4E4', color: '#92400E' }}
                title="Required for banks. Only an Administrator can change it." data-lock>
                <Lock size={11} aria-hidden /> Locked for banks
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[12px] leading-snug" style={{ color: T.ink2 }}>{g.description}</p>
          {locked && !canChange && <p className="mt-0.5 text-[11.5px] font-medium" style={{ color: '#92400E' }}>Only an Administrator can change this.</p>}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-md border p-0.5" style={{ borderColor: T.border }} role="radiogroup" aria-label={`${g.label} mode`}>
              {g.modes.map((m) => (
                <button key={m} type="button" role="radio" aria-checked={row.mode === m} disabled={off || !row.enabled} data-mode={m}
                  onClick={() => onChange({ ...row, mode: m })}
                  className="rounded px-2.5 py-1 text-[12px] font-semibold disabled:cursor-not-allowed disabled:opacity-60"
                  style={row.mode === m ? { background: T.base, color: '#fff' } : { color: T.ink2 }}>
                  {MODE_LABELS[m]}
                </button>
              ))}
            </div>
            <button type="button" onClick={() => setScopeOpen((v) => !v)} aria-expanded={scopeOpen} data-scope-toggle
              className="rounded-md border px-2.5 py-1 text-[12px] font-semibold" style={{ borderColor: T.border, color: T.base }}>
              Applies to: {all ? 'all AI features' : `${picked.length} AI feature${picked.length === 1 ? '' : 's'}`}
            </button>
          </div>
          {scopeOpen && (
            <div className="mt-2 rounded-lg border p-2.5" style={{ borderColor: T.border, background: T.subtle }} data-scope-list>
              <label className="flex items-center gap-2 text-[12px] font-semibold" style={{ color: T.text }}>
                <input type="checkbox" checked={all} disabled={off} onChange={(e) => onChange({ ...row, features: e.target.checked ? 'all' : [] })} /> All AI features
              </label>
              {!all && (
                <div className="mt-1.5 grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-2">
                  {features.map((f) => (
                    <label key={f.key} className="flex items-start gap-2 text-[12px]" style={{ color: T.ink2 }}>
                      <input type="checkbox" className="mt-0.5" checked={picked.includes(f.key)} disabled={off} onChange={(e) => setFeature(f.key, e.target.checked)} />
                      <span>{f.label}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          )}
          <Extras g={g.key} row={row} off={off} onChange={onChange} />
          <p className="mt-1.5 text-[11px]" style={{ color: T.faint }}>Powered by {g.powered_by}</p>
        </div>
      </div>
    </div>
  );
}

function Extras({ g, row, off, onChange }: { g: string; row: Row; off: boolean; onChange: (r: Row) => void }) {
  const check = (field: 'include_network' | 'llm_self_check', label: string, note?: string) => (
    <label className="mt-2 flex items-start gap-2 text-[12px]" style={{ color: T.ink2 }}>
      <input type="checkbox" className="mt-0.5" checked={!!row[field]} disabled={off} data-extra={field} onChange={(e) => onChange({ ...row, [field]: e.target.checked })} />
      <span><b className="font-semibold" style={{ color: T.text }}>{label}</b>{note && <> - {note}</>}</span>
    </label>
  );
  if (g === 'pii') return check('include_network', 'Also hide IP addresses and internal host names', 'off by default because fix advice needs to name the host');
  if (g === 'injection') return check('llm_self_check', 'Also ask the AI to double-check', 'one extra AI call per request, shown in AI usage');
  if (g === 'tool_allowlist') {
    return (
      <label className="mt-2 block text-[12px]" style={{ color: T.ink2 }}>
        <b className="font-semibold" style={{ color: T.text }}>Allowed tools</b> (comma separated)
        <input type="text" disabled={off} value={(row.tools ?? []).join(', ')} data-extra="tools"
          onChange={(e) => onChange({ ...row, tools: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })}
          className="mt-1 w-full rounded-md border px-2 py-1 text-[12px]" style={{ borderColor: T.border }} />
      </label>
    );
  }
  if (g === 'audit') {
    const lim = row.limits ?? { daily_calls: null, monthly_tokens: null, monthly_cost_usd: null };
    const field = (k: keyof typeof lim, label: string) => (
      <label className="block text-[12px]" style={{ color: T.ink2 }}>
        <b className="font-semibold" style={{ color: T.text }}>{label}</b>
        <input type="number" min={0} disabled={off} value={lim[k] ?? ''} placeholder="No limit" data-limit={k}
          onChange={(e) => onChange({ ...row, limits: { ...lim, [k]: e.target.value === '' ? null : Number(e.target.value) } })}
          className="mt-1 w-full rounded-md border px-2 py-1 text-[12px]" style={{ borderColor: T.border }} />
      </label>
    );
    return (
      <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3">
        {field('daily_calls', 'AI calls per day')}{field('monthly_tokens', 'Tokens per month')}{field('monthly_cost_usd', 'Cost per month (USD)')}
      </div>
    );
  }
  return null;
}

export function GuardSettingsTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['admin', 'ai-guardrails', 'settings'], queryFn: guardApi.get });
  const [form, setForm] = useState<GuardSettings | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  useEffect(() => { if (q.data && !form) setForm(clone(q.data.settings)); }, [q.data, form]);
  const d = q.data as GuardSettingsResponse | undefined;
  const dirty = useMemo(() => !!d && !!form && JSON.stringify(form) !== JSON.stringify(d.settings), [d, form]);

  if (q.isError) return <p className="p-4 text-[13px]" style={{ color: T.danger }}>Could not load the AI guardrail settings.</p>;
  if (!d || !form) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading AI guardrail settings...</p>;

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true); setMsg(null);
    try {
      await fn();
      const fresh = await qc.fetchQuery({ queryKey: ['admin', 'ai-guardrails', 'settings'], queryFn: guardApi.get, staleTime: 0 });
      setForm(clone(fresh.settings)); setMsg({ ok: true, text: ok });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(false); setConfirmReset(false); }
  };
  const canRow = (key: string) => d.can_edit && (!d.locked.includes(key) || d.can_unlock);
  const engines = [`NeMo Guardrails: ${d.engines.nemo ?? 'not installed - built-in rules in use'}`,
    `Presidio: ${d.engines.presidio ?? 'not installed - built-in patterns in use'}`, `Policy: ${d.engines.opa}`];

  return (
    <div className="flex flex-col gap-3 pb-4" data-guard-settings>
      <div className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-white px-4 py-2.5" style={{ borderColor: T.border }}>
        <div className="min-w-0 text-[12.5px]" style={{ color: T.ink2 }}>
          <b style={{ color: T.text }}>{d.is_bank ? `Bank defaults: ${d.locked.length} guardrails are locked on.` : 'No guardrails are locked for this organisation.'}</b>{' '}
          {!d.can_edit ? 'You can view these settings but not change them.' : d.can_unlock ? 'You are an Administrator, so you can change locked guardrails too.' : 'Locked guardrails need an Administrator.'}
          <span className="block text-[11px]" style={{ color: T.faint }}>{engines.join(' · ')}</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {msg && <span role="status" data-save-msg={msg.ok ? 'ok' : 'error'} className="text-[12px] font-semibold" style={{ color: msg.ok ? T.success : T.danger }}>{msg.text}</span>}
          <button type="button" disabled={!dirty || busy} onClick={() => { setForm(clone(d.settings)); setMsg(null); }} data-action="cancel"
            className="rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:opacity-50" style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
          <button type="button" disabled={!d.can_edit || busy} data-action="reset"
            onClick={() => (confirmReset ? run(guardApi.reset, 'Reset to the defaults.') : setConfirmReset(true))}
            className="rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:opacity-50" style={{ borderColor: confirmReset ? T.danger : T.border, color: confirmReset ? T.danger : T.ink2 }}>
            {confirmReset ? 'Click again to reset' : 'Reset to defaults'}
          </button>
          <button type="button" disabled={!dirty || busy || !d.can_edit} onClick={() => run(() => guardApi.save(form), 'Saved.')} data-action="save"
            className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:opacity-50" style={{ background: T.base }}>
            {busy ? 'Saving...' : 'Save'}
          </button>
        </div>
      </div>
      <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
        {d.catalog.groups.map((grp) => (
          <Box key={grp.key} title={grp.label} sub={grp.description} data-guard-group={grp.key}>
            {d.catalog.guardrails.filter((g) => g.group === grp.key).map((g) => (
              <GuardrailRow key={g.key} g={g} row={form.guardrails[g.key]} features={d.catalog.features} locked={d.locked.includes(g.key)}
                canChange={canRow(g.key)} onChange={(next) => setForm({ ...form, guardrails: { ...form.guardrails, [g.key]: next } })} />
            ))}
            {grp.key === 'control' && d.usage && (
              <p className="px-4 pb-3 text-[11.5px]" style={{ color: T.muted }} data-usage-now>
                Used so far: {d.usage.calls_today.toLocaleString()} AI calls today · {d.usage.tokens_month.toLocaleString()} tokens and ${d.usage.cost_month.toFixed(2)} this month.
              </p>
            )}
          </Box>
        ))}
      </div>
      <GuardTestBox settings={form} features={d.catalog.features} />
    </div>
  );
}
