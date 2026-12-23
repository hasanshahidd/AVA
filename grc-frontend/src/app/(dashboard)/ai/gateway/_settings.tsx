'use client';

/** Settings panel: a pointer to Data protection (what CAIVA saves of each call and what it hides there), the
 *  organization's alert and model-health rules, and a card to the guardrails. Model prices are set in each connection's form (Providers). */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import apiClient from '@/lib/api';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box } from '../../admin/ai-guardrails/_box';
import { guardApi } from '@/lib/interactive/aiGuardrails';
import { QK, errText, getSettings, type AlertRules, type Settings } from './_api';
import { Failed, Loading, btn, input, primary } from '@/components/ai/ui';


/** Saving and masking of call text moved to AI Governance > Data protection (one place for all masking). The alert
 *  rules below use their own endpoint, so nothing here sends those settings. */
function MovedNote() {
  return (
    <Box title="What CAIVA saves of each call">
      <p className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-[13px]" style={{ color: T.text }} data-moved-to-data-protection>
        <span>Saving prompts and replies, hiding personal data and how long it is kept are set on Data protection, with the other places CAIVA hides data.</span>
        <Link href="/ai/data-protection" className={btn} style={{ borderColor: T.base, color: T.base }}>Open Data protection →</Link>
      </p>
    </Box>
  );
}

const RULE_FIELDS: { k: Exclude<keyof AlertRules, 'budget_pcts'>; label: string; unit: string; min: number; max: number }[] = [
  { k: 'spike_min_calls', label: 'Error alert: at least', unit: 'calls on one model by one key', min: 1, max: 10000 },
  { k: 'spike_error_pct', label: 'Error alert: when this share fails', unit: '% of them', min: 1, max: 100 },
  { k: 'spike_window_min', label: 'Error alert: within', unit: 'minutes (at most one alert an hour per key)', min: 1, max: 1440 },
  { k: 'health_degraded_pct', label: 'Model shows "slow / failing" at', unit: '% errors (or replies over 2× its usual time)', min: 1, max: 100 },
  { k: 'health_down_pct', label: 'Model shows "down" at', unit: '% errors', min: 1, max: 100 },
];

function Rules({ s }: { s: Settings }) {
  const qc = useQueryClient();
  const [f, setF] = useState<AlertRules>(s.alerts);
  const [pcts, setPcts] = useState(s.alerts.budget_pcts.join(', '));
  useEffect(() => { setF(s.alerts); setPcts(s.alerts.budget_pcts.join(', ')); }, [s]);
  const parsed = pcts.split(',').map((x) => x.trim()).filter(Boolean).map(Number);
  const body: AlertRules = { ...f, budget_pcts: parsed };
  const pctsOk = parsed.length >= 1 && parsed.length <= 5 && parsed.every((n) => Number.isInteger(n) && n >= 1 && n <= 1000);
  const ok = pctsOk && RULE_FIELDS.every((r) => Number.isInteger(f[r.k]) && f[r.k] >= r.min && f[r.k] <= r.max)
    && f.health_degraded_pct < f.health_down_pct;
  const dirty = JSON.stringify(body) !== JSON.stringify(s.alerts);
  const save = useMutation({
    mutationFn: async (b: AlertRules) => (await apiClient.put<Settings>('/ai-gateway/settings/alerts', b)).data,
    onSuccess: (x) => qc.setQueryData(QK.settings, x),
  });
  const ro = !s.can_edit;
  return (
    <Box title="Alerts and model health" sub="Alerts go to the organization's administrators and the key's owner.">
      <form className="flex flex-col gap-3 px-4 py-4" onSubmit={(e) => { e.preventDefault(); if (ok && dirty) save.mutate(body); }}>
        {save.isError && <Failed message={errText(save.error)} />}
        <label className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
          Budget alerts at
          <span className="flex items-center gap-2 font-normal">
            <input value={pcts} disabled={ro} onChange={(e) => setPcts(e.target.value)} className={`${input} ${focusRing} w-[140px]`}
              style={{ borderColor: pctsOk ? T.border : T.danger }} aria-label="Budget alert percentages" />
            <span style={{ color: T.muted }}>% of a key&apos;s monthly budget, comma-separated (e.g. 80, 100). Once each per month.</span>
          </span>
        </label>
        {RULE_FIELDS.map((r) => (
          <label key={r.k} className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
            {r.label}
            <span className="flex items-center gap-2 font-normal">
              <input type="number" min={r.min} max={r.max} step={1} disabled={ro} value={Number.isFinite(f[r.k]) ? f[r.k] : ''}
                onChange={(e) => setF({ ...f, [r.k]: e.target.value === '' ? NaN : Math.round(Number(e.target.value)) })}
                className={`${input} ${focusRing} w-[90px]`}
                style={{ borderColor: f[r.k] >= r.min && f[r.k] <= r.max ? T.border : T.danger }} />
              <span style={{ color: T.muted }}>{r.unit}</span>
            </span>
          </label>
        ))}
        {f.health_degraded_pct >= f.health_down_pct && (
          <p className="text-[12px]" style={{ color: T.danger }}>&quot;Slow / failing&quot; must start below &quot;down&quot;.</p>
        )}
        {!ro && (
          <div className="flex items-center justify-end gap-3">
            {save.isSuccess && !dirty && <span role="status" className="text-[12.5px]" style={{ color: T.success }}>Saved.</span>}
            <button type="button" className={btn} disabled={JSON.stringify(s.alerts) === JSON.stringify(s.alert_defaults) || save.isPending}
              onClick={() => save.mutate(s.alert_defaults)}>Reset to default</button>
            <button type="submit" className={primary} style={{ background: T.base }} disabled={!ok || !dirty || save.isPending}>Save alerts</button>
          </div>
        )}
      </form>
    </Box>
  );
}

/** Guardrails act on the call itself (block, or hide data before the model sees it); they are set on their own page. */
function GuardrailsCard({ feature }: { feature: string }) {
  const g = useQuery({ queryKey: ['admin', 'ai-guardrails', 'settings'], queryFn: guardApi.get, retry: false });
  const on = g.data ? Object.values(g.data.settings.guardrails)
    .filter((r) => r.enabled && (r.features === 'all' || r.features.includes(feature))).length : null;
  return (
    <Box title="Guardrails for gateway calls">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-[13px]" style={{ color: T.text }}>
        <span>
          {on == null ? 'Every call through the gateway is checked by the AI guardrails.' : <><b>{on}</b> guardrail{on === 1 ? '' : 's'} on for every call through the gateway.</>}
          {' '}They can block a call or hide data before the model sees it; Data protection only changes what CAIVA saves afterwards.
        </span>
        <Link href="/admin/ai-guardrails" className={btn} style={{ borderColor: T.base, color: T.base }}>Open AI guardrails →</Link>
      </div>
      <p className="border-t px-4 py-2 text-[12.5px]" style={{ borderColor: T.line, color: T.ink2 }} data-own-rules-link>
        Pakistani data (CNIC, NTN, passport, mobile numbers, names) is hidden here too, and your own words and patterns can hide or stop a call:{' '}
        <Link href="/admin/ai-guardrails#own-rules" className="font-semibold hover:underline" style={{ color: T.base }}>Your own block rules</Link>.
      </p>
    </Box>
  );
}

export function SettingsTab() {
  const q = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the gateway settings" />;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-settings>
      <MovedNote /><Rules s={q.data} /><GuardrailsCard feature={q.data.fixed.guardrail_feature} />
    </div>
  );
}
