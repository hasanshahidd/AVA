'use client';

/**
 * Settings tab: a summary strip (counts + last-30-day activity, every number clickable), then a compact table of the
 * guardrails grouped in 4 bands (toggle · name · mode · scope · lock) beside a detail panel for the selected row
 * (description, which AI features, options, limits, engine). Save / Cancel / Reset and "Test a prompt" sit on the strip.
 */
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { FlaskConical } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { guardApi, MODE_LABELS, type GuardSettings, type GuardSettingsResponse } from '@/lib/interactive/aiGuardrails';
import { DENSE } from './_box';
import { GuardTestModal } from './_test';
import { GuardDetail, LockMark, Switch, type Row } from './_detail';
import { SummaryStrip, type RowFilter } from './_summary';
import { OwnRules, PakistaniData } from './_pk_rules';

const clone = <X,>(x: X): X => JSON.parse(JSON.stringify(x));
const errText = (e: unknown) => {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof d === 'string' ? d : 'Could not save. Please try again.';
};
const scopeText = (row: Row) => row.features === 'all' ? 'All AI features'
  : row.features.length === 0 ? 'No AI features' : `${row.features.length} AI feature${row.features.length === 1 ? '' : 's'}`;
const th = 'px-2 py-2 text-left text-[11.5px] font-bold uppercase tracking-wide whitespace-nowrap';

export function GuardSettingsTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['admin', 'ai-guardrails', 'settings'], queryFn: guardApi.get });
  const [form, setForm] = useState<GuardSettings | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [sel, setSel] = useState('pii');
  const [show, setShow] = useState<RowFilter>('all');
  const [testing, setTesting] = useState(false);
  useEffect(() => { if (q.data && !form) setForm(clone(q.data.settings)); }, [q.data, form]);
  const d = q.data as GuardSettingsResponse | undefined;
  const changed = useMemo(() => (!d || !form) ? 0
    : Object.keys(form.guardrails).filter((k) => JSON.stringify(form.guardrails[k]) !== JSON.stringify(d.settings.guardrails[k])).length, [d, form]);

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
  const setRow = (key: string, next: Row) => setForm({ ...form, guardrails: { ...form.guardrails, [key]: next } });
  const visible = (key: string) => show === 'all' || (show === 'on' && form.guardrails[key].enabled)
    || (show === 'off' && !form.guardrails[key].enabled) || (show === 'locked' && d.locked.includes(key));
  const selG = d.catalog.guardrails.find((g) => g.key === sel) ?? d.catalog.guardrails[0];
  const btn = 'rounded-md border px-2.5 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50';

  return (
    <div className="flex flex-col gap-3 pb-3" data-guard-settings>
      <SummaryStrip d={d} form={form} show={show} onShow={setShow}>
        <button type="button" onClick={() => setTesting(true)} data-action="open-test" className={`${btn} inline-flex items-center gap-1.5`}
          style={{ borderColor: T.base, color: T.base }}>
          <FlaskConical size={14} aria-hidden /> Test a prompt
        </button>
        <span className="h-6 w-px" style={{ background: T.border }} aria-hidden />
        {msg && <span role="status" data-save-msg={msg.ok ? 'ok' : 'error'} className="max-w-[320px] text-[12px] font-semibold" style={{ color: msg.ok ? T.success : T.danger }}>{msg.text}</span>}
        {!msg && changed > 0 && <span className="text-[12px] font-semibold" style={{ color: T.warning }} data-unsaved={changed}>{changed} unsaved change{changed === 1 ? '' : 's'}</span>}
        <button type="button" disabled={!changed || busy} onClick={() => { setForm(clone(d.settings)); setMsg(null); }} data-action="cancel"
          className={btn} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
        <button type="button" disabled={!d.can_edit || busy} data-action="reset"
          onClick={() => (confirmReset ? run(guardApi.reset, 'Reset to the defaults.') : setConfirmReset(true))}
          className={btn} style={{ borderColor: confirmReset ? T.danger : T.border, color: confirmReset ? T.danger : T.ink2 }}>
          {confirmReset ? 'Click again to reset' : 'Reset to defaults'}
        </button>
        <button type="button" disabled={!changed || busy || !d.can_edit} onClick={() => run(() => guardApi.save(form), 'Saved.')} data-action="save"
          className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50" style={{ background: T.base }}>
          {busy ? 'Saving...' : 'Save'}
        </button>
      </SummaryStrip>

      <div className="grid grid-cols-1 items-start gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(320px,380px)]">
        <section className="min-w-0 overflow-hidden rounded-xl border bg-white" style={{ borderColor: T.border }} data-tile data-tile-title="Guardrails" data-guard-table>
          <table className={`w-full table-fixed border-collapse ${DENSE}`}>
            <colgroup><col style={{ width: 56 }} /><col /><col style={{ width: 108 }} /><col style={{ width: 132 }} /><col style={{ width: 40 }} /></colgroup>
            <thead><tr style={{ background: T.soft, color: T.ink2 }}>
              <th className={th}>On</th><th className={th}>Guardrail</th><th className={th}>Mode</th><th className={th}>Applies to</th>
              <th className={th}><span className="sr-only">Locked</span></th>
            </tr></thead>
            {d.catalog.groups.map((grp) => {
              const keys = d.catalog.guardrails.filter((g) => g.group === grp.key).map((g) => g.key);
              const shown = d.catalog.guardrails.filter((g) => g.group === grp.key && visible(g.key));
              if (!shown.length) return null;
              const on = keys.filter((k) => form.guardrails[k].enabled).length;
              return (
                <tbody key={grp.key} data-guard-group={grp.key}>
                  <tr className="border-t" style={{ background: T.subtle, borderColor: T.border }}>
                    <td colSpan={5} className="px-3 py-1.5">
                      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                        <span className="text-[13px] font-bold" style={{ color: T.text }}>{grp.label}
                          <span className="ml-2 text-[11.5px] font-normal" style={{ color: T.muted }}>{grp.description}</span></span>
                        <span className="text-[11.5px] font-semibold" style={{ color: on === keys.length ? T.success : T.warning }} data-group-on={on}>{on} of {keys.length} on</span>
                      </div>
                    </td>
                  </tr>
                  {shown.map((g) => {
                    const row = form.guardrails[g.key];
                    const can = canRow(g.key);
                    const active = selG.key === g.key;
                    const locked = d.locked.includes(g.key);
                    return (
                      <tr key={g.key} onClick={() => setSel(g.key)} className="cursor-pointer border-t hover:bg-[#F8FAFD]" data-guardrail={g.key} data-locked={locked ? '1' : '0'}
                        style={{ borderColor: T.line, background: active ? T.soft : undefined, boxShadow: active ? `inset 3px 0 0 ${T.base}` : undefined }}>
                        <td className="px-3 py-1.5"><Switch on={row.enabled} disabled={!can} onChange={(v) => setRow(g.key, { ...row, enabled: v })} label={`${g.label}: ${row.enabled ? 'on' : 'off'}`} /></td>
                        <td className="px-2 py-1.5">
                          <button type="button" onClick={() => setSel(g.key)} aria-pressed={active} data-select={g.key}
                            className="text-left text-[13px] font-semibold leading-snug hover:underline" style={{ color: row.enabled ? T.text : T.muted }}>{g.label}</button>
                        </td>
                        <td className="px-2 py-1.5">
                          {g.key === 'own_rules' ? <span className="text-[12px] font-semibold" style={{ color: T.ink2 }} data-mode-per-rule>Set per rule</span> : (
                          <select value={row.mode} disabled={!can || !row.enabled} aria-label={`${g.label} mode`} data-mode-select={g.key}
                            onChange={(e) => setRow(g.key, { ...row, mode: e.target.value })}
                            className="w-full rounded-md border bg-white px-1.5 py-0.5 text-[12px] font-semibold disabled:cursor-not-allowed disabled:opacity-60" style={{ borderColor: T.border, color: T.text }}>
                            {g.modes.map((m) => <option key={m} value={m}>{MODE_LABELS[m]}</option>)}
                          </select>)}
                        </td>
                        <td className="px-2 py-1.5">
                          <button type="button" onClick={() => setSel(g.key)} data-scope={g.key}
                            className="text-left text-[12px] font-semibold hover:underline" style={{ color: T.base }}>{scopeText(row)}</button>
                        </td>
                        <td className="px-2 py-1.5 text-center">{locked && <LockMark />}</td>
                      </tr>
                    );
                  })}
                </tbody>
              );
            })}
          </table>
        </section>
        <GuardDetail g={selG} row={form.guardrails[selG.key]} features={d.catalog.features} locked={d.locked.includes(selG.key)}
          canChange={canRow(selG.key)} usage={selG.key === 'audit' ? d.usage : null} onChange={(next) => setRow(selG.key, next)} />
      </div>
      <PakistaniData on={form.guardrails.pii.enabled} onTest={() => setTesting(true)} />
      {form.guardrails.own_rules && (
        <OwnRules row={form.guardrails.own_rules} can={canRow('own_rules')} settings={form} onChange={(next) => setRow('own_rules', next)} />
      )}
      <GuardTestModal open={testing} onClose={() => setTesting(false)} settings={form} features={d.catalog.features} />
    </div>
  );
}
