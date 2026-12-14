'use client';

/** The organization's cost limit per test, shown and changed in place (Tests list and New test). */
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Pencil } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { api, errText, KEYS, usd, type Meta } from './_api';
import { BTN, INPUT, PRIMARY } from './_ui';

export function CostLimit({ meta }: { meta?: Meta }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!meta) return null;
  const limit = meta.settings?.max_experiment_usd ?? 25;
  const save = async () => {
    const v = Number(draft);
    if (!Number.isFinite(v) || v <= 0 || v > 100000) { setErr('Enter an amount above 0 and at most 100,000.'); return; }
    setBusy(true); setErr(null);
    try {
      await api.saveSettings({ max_experiment_usd: v });
      await qc.invalidateQueries({ queryKey: KEYS.meta });
      setDraft(null);
    } catch (e) { setErr(errText(e, 'change the cost limit')); } finally { setBusy(false); }
  };
  if (draft == null) {
    return (
      <button type="button" disabled={!meta.can_edit} onClick={() => { setDraft(String(limit)); setErr(null); }} className={`${BTN} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }}
        title={meta.can_edit ? 'Change the cost limit per test' : 'The cost limit per test (changing it needs admin:settings:edit)'} data-action="cost-limit">
        <Pencil size={13} aria-hidden /> Cost limit {usd(limit)} per test{meta.can_edit ? ' · Change' : ''}
      </button>
    );
  }
  return (
    <form onSubmit={(e) => { e.preventDefault(); save(); }} className="flex flex-wrap items-center gap-1.5" data-ai-eval-cost-limit="">
      <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>Cost limit (USD)
        <input type="number" min={0.01} max={100000} step="0.01" value={draft} onChange={(e) => setDraft(e.target.value)} autoFocus className={`${INPUT} w-[110px]`} style={{ borderColor: T.border }} />
      </label>
      <button type="submit" disabled={busy} className={PRIMARY} style={{ background: T.base }}>{busy ? 'Saving…' : 'Save'}</button>
      <button type="button" onClick={() => { setDraft(null); setErr(null); }} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
      {err && <span role="alert" className="text-[12px]" style={{ color: T.danger }}>{err}</span>}
    </form>
  );
}
