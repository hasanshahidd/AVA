'use client';

/** Settings panel: prompt and reply capture, personal-data masking, the two retention periods, the fixed alert
 *  and health rules (read-only). Model prices are set in each connection's form (Providers). */
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import apiClient from '@/lib/api';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { QK, errText, getSettings, type Settings, type SettingsBody } from './_api';
import { Days, Failed, Field, Loading, TD, TH, Toggle, btn, input, pct, primary } from '@/components/ai/ui';


function Form({ s }: { s: Settings }) {
  const qc = useQueryClient();
  const pick = (x: Settings): SettingsBody => ({ capture: x.capture, pii_mask: x.pii_mask, retention_days: x.retention_days, payload_retention_days: x.payload_retention_days });
  const [f, setF] = useState<SettingsBody>(pick(s));
  useEffect(() => setF(pick(s)), [s]);
  const save = useMutation({
    mutationFn: async () => (await apiClient.put<Settings>('/ai-gateway/settings', f)).data,
    onSuccess: (x) => qc.setQueryData(QK.settings, x),
  });
  const fx = s.fixed;
  const ok = f.retention_days >= fx.retention_min_days && f.retention_days <= fx.retention_max_days
    && f.payload_retention_days >= fx.payload_retention_min_days && f.payload_retention_days <= fx.payload_retention_max_days;
  const dirty = JSON.stringify(f) !== JSON.stringify(pick(s));
  const ro = !s.can_edit;
  return (
    <Box title="Prompts, replies and retention" sub={ro ? 'Only administrators change these settings.' : undefined}>
      <form className="flex flex-col gap-4 px-4 py-4" onSubmit={(e) => { e.preventDefault(); if (ok && dirty) save.mutate(); }}>
        {save.isError && <Failed message={errText(save.error)} />}
        <Toggle title="Store prompts and replies" checked={f.capture} disabled={ro} onChange={(v) => setF({ ...f, capture: v })}>
          Keeps each call&apos;s messages and reply (up to {fx.payload_cap_kb} KB each) so administrators can inspect it in the request log.
          Secrets such as keys, passwords and tokens are always masked before anything is stored. A key can opt out on its own.
        </Toggle>
        <Toggle title="Also mask personal data" checked={f.pii_mask} disabled={ro || !f.capture} onChange={(v) => setF({ ...f, pii_mask: v })}>
          Names, e-mail addresses, phone and card numbers and national IDs are replaced before storing. On by default for every organization.
        </Toggle>
        <div className="grid gap-3 lg:grid-cols-2">
          <Days label="Keep prompts and replies for" value={f.payload_retention_days} min={fx.payload_retention_min_days} max={fx.payload_retention_max_days}
            disabled={ro} onChange={(v) => setF({ ...f, payload_retention_days: v })} hint="Then the text is deleted; the call stays in the log." />
          <Days label="Keep the request log for" value={f.retention_days} min={fx.retention_min_days} max={fx.retention_max_days}
            disabled={ro} onChange={(v) => setF({ ...f, retention_days: v })} hint="Times, tokens, cost and status of each call." />
        </div>
        {!ro && (
          <div className="flex items-center justify-end gap-3">
            {save.isSuccess && !dirty && <span role="status" className="text-[12.5px]" style={{ color: T.success }}>Saved.</span>}
            <button type="submit" className={primary} style={{ background: T.base }} disabled={!ok || !dirty || save.isPending}>Save settings</button>
          </div>
        )}
      </form>
    </Box>
  );
}

function Rules({ s }: { s: Settings }) {
  const fx = s.fixed;
  const h = fx.health;
  return (
    <Box title="Alerts and health rules" sub="Fixed for every tenant.">
      <dl className="grid grid-cols-[130px_1fr] gap-x-4 gap-y-2.5 px-4 py-3">
        <Field k="Budget alerts">At {fx.budget_alert_thresholds.map((t) => `${t}%`).join(' and ')} of a key&apos;s budget, once per {fx.budget_period}; sent to tenant administrators and the key&apos;s owner.</Field>
        <Field k="Error-spike alert">When a key has at least {fx.error_spike.min_requests} calls on one route and {pct(fx.error_spike.error_rate, 0)} or more of them fail in {fx.error_spike.window_minutes} minutes; at most once an hour per key.</Field>
        <Field k="Route health">Down when none of the last {h.last_calls} calls succeeded; with {h.min_calls}+ calls counted, down at {pct(h.down_error_rate, 0)}+ errors and degraded at {pct(h.degraded_error_rate, 0)}+ errors or p95 above {h.p95_vs_7d_median}× the {h.baseline_days}-day median; fewer calls show as not enough traffic; over the last {h.window_minutes} minutes.</Field>
        <Field k="Guardrails">Calls are checked by the AI guardrails under the feature &quot;Customer AI gateway&quot;, set in Administration → AI guardrails.</Field>
      </dl>
    </Box>
  );
}

export function SettingsTab() {
  const q = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the gateway settings" />;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-settings>
      <Form s={q.data} /><Rules s={q.data} />
    </div>
  );
}
