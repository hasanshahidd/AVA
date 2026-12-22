'use client';

export const dynamic = 'force-dynamic';

/** AI Governance > AI Systems (gap 3): the register of AI the organization runs, entered by hand, next to what CAIVA finds.
 *  Three tabs: Systems (hand-entered AI systems and in-house models, linked to discovered AI tools, gateway routes and the
 *  AI criticality assessment), Use cases (the Help Desk "Register an AI use case" requests), and Risks (the AI risk
 *  register, with suggestions from open AI findings). One Excel export holds all three. AI vendors has its own page (/ai/vendors).
 *  Data: /ai-systems (backend modules/ai_systems); read with assets:ai_governance:view, change with :manage. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ClipboardList, Download } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Failed, Loading, btn, errText } from '@/components/ai/ui';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { QK, downloadRegister, getMeta } from './_api';
import { SystemsTab } from './_systems';
import { UseCasesTab } from './_usecases';
import { RisksTab } from './_risks';

const TABS = [{ key: 'systems', label: 'Systems' }, { key: 'use-cases', label: 'Use cases' }, { key: 'risks', label: 'Risks' }] as const;
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);

export default function AiSystemsPage() {
  const [tab, setTab] = useUrlState<Tab>('tab', 'systems', TAB_KEYS);
  const meta = useQuery({ queryKey: QK.meta, queryFn: getMeta, staleTime: 60_000 });
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState<unknown>(null);
  const download = async () => {
    setExporting(true);
    setExportErr(null);
    try { await downloadRegister(); } catch (e) { setExportErr(e); } finally { setExporting(false); }
  };
  return (
    <div className="flex min-h-0 flex-col" data-ai-systems={tab}>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <ClipboardList size={20} style={{ color: T.base }} aria-hidden /> AI systems
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            The AI your organization runs and builds, how teams use it, and the risks it carries. Scans keep finding AI tools in IT Asset Inventory; this register is what you declare, linked to what was found.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }}
            onClick={download} disabled={exporting} title="Systems, use cases and risks in one Excel file" data-action="export">
            <Download size={14} aria-hidden /> {exporting ? 'Preparing…' : 'Export (Excel)'}
          </button>
          <nav className="flex flex-wrap gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="AI systems sections">
            {TABS.map((t) => (
              <button key={t.key} type="button" onClick={() => setTab(t.key)} aria-current={tab === t.key ? 'page' : undefined} data-systems-tab={t.key}
                className={`rounded-md px-3.5 py-1.5 text-[13px] font-semibold ${focusRing}`}
                style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
                {t.label}
              </button>
            ))}
          </nav>
        </div>
      </div>
      {exportErr != null && <div className="pb-2"><Failed message={errText(exportErr, 'export')} /></div>}
      <OneWindow className="pr-1">
        {meta.isError ? <Failed message={errText(meta.error, 'view')} onRetry={() => meta.refetch()} />
            : !meta.data ? <Loading what="the AI systems register" />
              : tab === 'systems' ? <SystemsTab meta={meta.data} />
                : tab === 'use-cases' ? <UseCasesTab meta={meta.data} />
                  : <RisksTab meta={meta.data} />}
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
