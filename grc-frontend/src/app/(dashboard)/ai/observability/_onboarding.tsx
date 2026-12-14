'use client';

/** AI Observability settings: whether the text of AI prompts and replies is kept, and for how long. Nothing else:
 *  the CAIVA agent needs no set-up, and an app of the organization's own goes through the AI gateway with its key. */
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, errText, getSettings, putSettings } from './_api';
import { Box, Failed, Loading, input, label, primary } from './_ui';

function Capture() {
  const qc = useQueryClient();
  const s = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  const [f, setF] = useState({ capture_text: false, pii_mask: true, retention_days: 90, payload_retention_days: 30 });
  useEffect(() => { if (s.data) setF({ capture_text: s.data.capture_text, pii_mask: s.data.pii_mask, retention_days: s.data.retention_days, payload_retention_days: s.data.payload_retention_days }); }, [s.data]);
  const save = useMutation({ mutationFn: () => putSettings({ ...f, rules: s.data!.rules }), onSuccess: (d) => qc.setQueryData(QK.settings, d) });
  if (s.isLoading) return <Loading what="the settings" />;
  if (s.isError || !s.data) return <Failed message="Could not load the settings." onRetry={() => s.refetch()} />;
  const ro = !s.data.can_edit;
  const x = s.data.fixed;
  const field = `${input} ${focusRing} w-24`;
  return (
    <form className="flex flex-col gap-3 p-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }} data-obs-capture>
      {save.isError && <Failed message={errText(save.error)} />}
      <label className="flex items-start gap-2 text-[12.5px]"><input type="checkbox" className={`${focusRing} mt-0.5`} disabled={ro} checked={f.capture_text} onChange={(e) => setF({ ...f, capture_text: e.target.checked })} />
        <span><b>Keep prompt, reply and tool text</b><span className="block" style={{ color: T.muted }}>Off by default. Secrets are always masked before anything is kept; only administrators read it, and every read is audited. Each text is cut at {x.text_cap_kb} KB.</span></span></label>
      <label className="flex items-start gap-2 text-[12.5px]"><input type="checkbox" className={`${focusRing} mt-0.5`} disabled={ro} checked={f.pii_mask} onChange={(e) => setF({ ...f, pii_mask: e.target.checked })} />
        <span><b>Mask personal data in kept text</b><span className="block" style={{ color: T.muted }}>E-mail addresses, card and account numbers, national ids. User e-mails and account ids are only ever stored as a salted hash.</span></span></label>
      <div className="flex flex-wrap gap-4">
        <label className={label}>Keep telemetry (days)<input type="number" className={field} style={{ borderColor: T.border }} disabled={ro} min={x.retention_min_days} max={x.retention_max_days}
          value={f.retention_days} onChange={(e) => setF({ ...f, retention_days: Number(e.target.value) })} /></label>
        <label className={label}>Keep text (days)<input type="number" className={field} style={{ borderColor: T.border }} disabled={ro} min={x.payload_retention_min_days} max={x.payload_retention_max_days}
          value={f.payload_retention_days} onChange={(e) => setF({ ...f, payload_retention_days: Number(e.target.value) })} /></label>
      </div>
      {!ro && <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={save.isPending}>{save.isSuccess ? 'Saved' : 'Save'}</button>}
    </form>
  );
}

export function OnboardingTab() {
  return (
    <div className="flex flex-col gap-3" data-obs-onboarding>
      <Box title="Text capture and keep-time" sub="Applies to all AI usage CAIVA keeps: what the CAIVA agent reads on PCs and the calls through the AI gateway. Deleting text or sessions is in each session's page (administrators)."><Capture /></Box>
    </div>
  );
}
