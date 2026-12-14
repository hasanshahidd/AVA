'use client';

/**
 * CAIVA AI governance on PCs, as its own row: its parent bar (cfg.ai_weight) in the header, every AI check with its
 * share (off ones greyed), and Edit (the same popup as a connector: ConnectorDetail). ?ai=1 opens the popup.
 */
import { useEffect, useState } from 'react';
import type { TelConfig, TelType } from '@/lib/interactive/telemetry';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import ConnectorDetail from './ConnectorDetail';
import { ParamCard, ParentBar } from './MainScore';
import { sourceCfg } from './edit';

export const AI_TYPE = 'ai_usage';
export const AI_SRC = 'caiva_ai';

export default function AiGovernanceCard({ cfg, setCfg, types, editable }: { cfg: TelConfig; setCfg: (c: TelConfig) => void; types: TelType[]; editable: boolean }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get('ai') !== '1') return;
    setOpen(true);
    setTimeout(() => document.querySelector('[data-ai-governance-card]')?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 80);
  }, []);
  const ty = types.find((t) => t.key === AI_TYPE);
  const s = ty?.sources.find((x) => x.key === AI_SRC);
  if (!ty || !s) return null;
  const sc = sourceCfg(cfg, ty.key, s.key);
  const items = s.checks.map((c) => ({ key: c.key, label: c.label, pct: sc.items[c.key]?.share ?? 0, off: !sc.items[c.key]?.enabled }));
  const ticked = items.filter((i) => !i.off).length;
  return (
    <>
      <ParamCard data-ai-governance-card="" title="AI governance on PCs" wide
        parent={<ParentBar label="AI governance" value={cfg.ai_weight} disabled={!editable} onChange={(v) => setCfg({ ...cfg, ai_weight: v })} />}
        sub={`CAIVA's own reading of AI use · ${ticked} of ${items.length} checks on${s.connected ? '' : ' · counts once AI is found on a PC'}`}
        items={items} total={items.filter((i) => !i.off).reduce((n, i) => n + i.pct, 0)} onEdit={() => setOpen(true)}
        editLabel={editable ? 'Edit' : 'View'} />
      <AnimatedModal isOpen={open} onClose={() => setOpen(false)} size="3xl" title="AI governance on PCs" subtitle="CAIVA AI governance · counts on every PC it reports"
        footer={
          <div className="flex items-center justify-between gap-3">
            <span className="text-[11.5px] text-slate-500">Changes count once you press <b>Save</b> at the top of the page.</span>
            <button type="button" onClick={() => setOpen(false)} className="rounded-md px-3 py-1.5 text-[12.5px] font-semibold text-white" style={{ background: '#005B96' }}>Done</button>
          </div>
        }>
        <ConnectorDetail ty={ty} s={s} cfg={cfg} setCfg={setCfg} editable={editable} fields={null} />
      </AnimatedModal>
    </>
  );
}
