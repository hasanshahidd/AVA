'use client';

/** Settings tab: whether CAIVA stores the prompt and reply of its own AI calls, personal-data masking, how long the
 *  text is kept, and the fixed rules (size cap, secret masking, what is never stored, health thresholds). */
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { HealthRules } from '@/components/ai/health';
import { Days, Failed, Loading, Toggle, errText, primary } from '@/components/ai/ui';
import { T } from '@/lib/interactive/tokens';
import { Box } from '../ai-guardrails/_box';
import { QK, getSettings, putSettings, type CaptureBody, type CaptureSettings } from './_api';

const pick = (x: CaptureSettings): CaptureBody => ({
  capture: x.capture, pii_mask: x.pii_mask, payload_retention_days: x.payload_retention_days, retention_days: x.retention_days,
});
const within = (v: number, min: number, max: number) => v >= min && v <= max;

function Form({ s }: { s: CaptureSettings }) {
  const qc = useQueryClient();
  const [f, setF] = useState<CaptureBody>(pick(s));
  useEffect(() => setF(pick(s)), [s]);
  const save = useMutation({ mutationFn: () => putSettings(f), onSuccess: (x) => qc.setQueryData(QK.settings, x) });
  const fx = s.fixed;
  const ok = within(f.payload_retention_days, fx.payload_retention_min_days, fx.payload_retention_max_days)
    && within(f.retention_days, fx.retention_min_days, fx.retention_max_days);
  const dirty = JSON.stringify(f) !== JSON.stringify(pick(s));
  const ro = !s.can_edit;
  return (
    <Box title="Prompts and replies" sub={ro ? 'Only administrators change these settings.' : undefined}>
      <form className="flex flex-col gap-4 px-4 py-4" onSubmit={(e) => { e.preventDefault(); if (ok && dirty) save.mutate(); }} data-capture-form>
        {save.isError && <Failed message={errText(save.error)} />}
        <Toggle title="Store prompts and replies of CAIVA's AI features" checked={f.capture} disabled={ro} onChange={(v) => setF({ ...f, capture: v })}>
          Keeps each call&apos;s messages and reply (up to {fx.payload_cap_kb} KB each) so administrators can inspect it in the call log.
          Storing happens after the feature has its answer, so it never slows a feature down. Secrets such as keys, passwords and tokens are always masked first.
        </Toggle>
        <Toggle title="Also mask personal data" checked={f.pii_mask} disabled={ro || !f.capture} onChange={(v) => setF({ ...f, pii_mask: v })}>
          Names, e-mail addresses, phone and card numbers and national IDs are replaced before storing. On by default for bank tenants.
        </Toggle>
        <Days label="Keep prompts and replies for" value={f.payload_retention_days} min={fx.payload_retention_min_days} max={fx.payload_retention_max_days}
          disabled={ro} onChange={(v) => setF({ ...f, payload_retention_days: v })} hint="Then the text is deleted; the call and its metrics stay." />
        <Days label="Keep the call log for" value={f.retention_days} min={fx.retention_min_days} max={fx.retention_max_days}
          disabled={ro} onChange={(v) => setF({ ...f, retention_days: v })} hint="Then the call, its metrics and any stored text are deleted." />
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

export function SettingsTab() {
  const q = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  const s = q.data;
  if (!s) return <Loading what="the capture settings" />;
  const fx = s.fixed;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-calls-settings>
      <Form s={s} />
      <Box title="Fixed rules" sub="The same for every tenant.">
        <ul className="flex list-disc flex-col gap-1.5 py-3 pl-8 pr-4 text-[12.5px]" style={{ color: T.ink2 }}>
          <li>Each prompt and each reply is stored up to {fx.payload_cap_kb} KB; anything longer is cut and marked as cut.</li>
          <li>Secrets (keys, passwords, tokens, connection strings) are always masked before storing, whatever the setting above.</li>
          <li>Prompt and reply text is shown only to administrators. Every opening and every delete is recorded in the audit log, without the text.</li>
          <li>The text never appears in global search or in report datasets.</li>
          <li>The call log is kept at least {fx.retention_min_days} days, so a month of trends and health is always there.</li>
          <li>Never stored here: {fx.not_captured.join('; ')}.</li>
        </ul>
      </Box>
      <Box title="Health rules" sub={`Judged on the last ${fx.health.window_minutes} minutes of real calls.`}>
        <div className="px-4 py-3"><HealthRules t={fx.health} /></div>
      </Box>
    </div>
  );
}
