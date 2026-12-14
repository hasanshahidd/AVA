'use client';

/** AI tools: every AI tool people use (and AI SDKs in code) across the organization, one row per tool, where it is approved or
 *  rejected. One decision covers the whole organization; a PC can have its own (an exception). Each row carries a suggested
 *  decision with its reasons, worked out by fixed rules from what CAIVA scanned (backend ai_inventory/recommend.py):
 *  where its data goes, open ports, MCP shell tools, a known vendor or not, how many PCs and people, rule hits.
 *  Rejecting needs a reason: it shows on the finding, the Help Desk ticket raised to remove the tool and Risk Posture.
 *  GET /ai-inventory/tools · POST /ai-inventory/approvals (AiApprovalDialog). */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Search } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { ApprovalChip } from '../../assets/_ai/AiAssetPanel';
import { AiApprovalDialog } from '../../assets/_ai/AiApprovalDialog';
import { APPROVAL_LABEL, aiTools, aiToolsKey, type AiApprovalStatus, type AiTool } from '../../assets/_ai/aiApi';
import { Box, DENSE, Empty, Failed, Loading, SourceMark, TD, TH, input } from './_ui';

const SUGGEST_TONE: Record<AiTool['recommendation']['suggested'], { bg: string; ink: string }> = {
  approved: { bg: '#E7F5EE', ink: '#1F7A54' }, approved_with_conditions: { bg: '#E9F1FB', ink: '#2E63A8' }, rejected: { bg: '#FBEAEA', ink: '#B23A3A' },
};
const ACTIONS: { s: AiApprovalStatus; label: string; ink: string; border: string }[] = [
  { s: 'approved', label: 'Approve', ink: '#1F7A54', border: '#9BD3B8' },
  { s: 'approved_with_conditions', label: 'With conditions', ink: '#2E63A8', border: '#A9C4E6' },
  { s: 'rejected', label: 'Reject', ink: '#B23A3A', border: '#E7A3A3' },
];
const FILTERS = [{ v: '', l: 'All' }, { v: 'unreviewed', l: 'To review' }, { v: 'rejected', l: 'Rejected' }, { v: 'approved', l: 'Approved' }] as const;

function ToolRow({ t, canEdit, focused, onDecide }: { t: AiTool; canEdit: boolean; focused: boolean; onDecide: (s: AiApprovalStatus) => void }) {
  const rec = t.recommendation;
  const tone = SUGGEST_TONE[rec.suggested];
  const dec = t.decision;
  return (
    <tr id={`ai-tool-${t.key}`} className="border-t align-top" style={{ borderColor: T.line, background: focused ? '#F1F7FC' : undefined }} data-ai-tool={t.key}>
      <td className={`${TD} min-w-[180px]`}>
        <span className="flex items-center gap-2">
          <SourceMark catalogueKey={t.key} name={t.name} size={22} />
          <span className="min-w-0">
            <span className="block font-semibold" style={{ color: T.text }}>{t.name}</span>
            <span className="block text-[11.5px]" style={{ color: T.muted }}>{[t.provider, t.category_label].filter(Boolean).join(' · ')}</span>
          </span>
        </span>
      </td>
      <td className={`${TD} whitespace-nowrap tabular-nums`}>
        <Link href={`/assets?tab=ai&q=${encodeURIComponent(t.name)}`} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}
          title="Open the PCs that have it in Inventory > AI">{t.hosts} PC{t.hosts === 1 ? '' : 's'}</Link>
        <span className="block text-[11.5px]" style={{ color: T.muted }}>{t.users} {t.users === 1 ? 'person' : 'people'}</span>
      </td>
      <td className={`${TD} min-w-[260px] max-w-[420px]`} data-ai-tool-suggestion={rec.suggested}>
        <span className="inline-flex rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: tone.bg, color: tone.ink }}>
          Suggested: {APPROVAL_LABEL[rec.suggested]}
        </span>
        <ul className="m-0 mt-1 list-disc pl-4 text-[11.5px] leading-snug" style={{ color: T.ink2 }}>
          {rec.reasons.map((x) => <li key={x}>{x}</li>)}
        </ul>
      </td>
      <td className={`${TD} min-w-[200px] max-w-[300px]`} data-ai-tool-decision={dec.status}>
        <ApprovalChip status={dec.status} conditions={dec.conditions} />
        {dec.conditions && <p className="m-0 mt-1 text-[11.5px]" style={{ color: T.ink2 }}><b className="font-semibold">{dec.status === 'rejected' ? 'Reason' : 'Conditions'}:</b> {dec.conditions}</p>}
        {t.exceptions.length > 0 && (
          <p className="m-0 mt-1 text-[11px]" style={{ color: T.muted }} data-ai-tool-exceptions>
            Exceptions: {t.exceptions.map((e) => `${e.host_name} ${APPROVAL_LABEL[e.status].toLowerCase()}${e.conditions ? ` (${e.conditions})` : ''}`).join('; ')}
          </p>
        )}
      </td>
      <td className={`${TD} whitespace-nowrap`}>
        {canEdit ? (
          <span className="flex flex-col items-stretch gap-1">
            {ACTIONS.map((a) => (
              <button key={a.s} type="button" onClick={() => onDecide(a.s)} data-ai-tool-action={a.s}
                className={`rounded-md border bg-white px-2 py-[3px] text-[11.5px] font-semibold hover:brightness-95 ${focusRing}`}
                style={{ color: a.ink, borderColor: a.border, outline: rec.suggested === a.s ? `2px solid ${a.border}` : undefined }}
                aria-label={`${a.label} ${t.name}${rec.suggested === a.s ? ' (suggested)' : ''}`}
                title={rec.suggested === a.s ? 'The suggested decision' : undefined}>{a.label}</button>
            ))}
          </span>
        ) : <span className="text-[11.5px]" style={{ color: T.muted }}>View only</span>}
      </td>
    </tr>
  );
}

export function ToolsTab() {
  const canEdit = usePermissions().hasPermission('assets:asset_inventory:edit');
  const q = useQuery({ queryKey: aiToolsKey, queryFn: aiTools });
  const [focus] = useUrlState<string>('tool', '', undefined, 'replace');
  const [show, setShow] = useState<string>('');
  const [text, setText] = useState('');
  const [open, setOpen] = useState<{ t: AiTool; s: AiApprovalStatus } | null>(null);
  const rows = useMemo(() => (q.data ?? []).filter((t) => {
    const s = t.decision.status;
    const okShow = !show || (show === 'approved' ? s === 'approved' || s === 'approved_with_conditions' : s === show);
    const n = text.trim().toLowerCase();
    return okShow && (!n || `${t.name} ${t.provider ?? ''} ${t.key}`.toLowerCase().includes(n));
  }), [q.data, show, text]);
  // opened from an AI item ("Review in AI Observability"): bring that tool's row into view
  useEffect(() => { if (focus && q.data) document.getElementById(`ai-tool-${focus}`)?.scrollIntoView({ block: 'center' }); }, [focus, q.data]);
  const todo = (q.data ?? []).filter((t) => t.decision.status === 'unreviewed').length;

  return (
    <Box title="AI tools" data-obs-tools=""
      sub={q.data ? `${q.data.length} tools in use across the organization · ${todo} to review. One decision per tool for the whole organization; a PC can have its own exception.` : undefined}
      right={(
        <span className="flex flex-wrap items-center gap-2">
          <span className="inline-flex rounded-md border p-[2px]" style={{ borderColor: T.border }} role="group" aria-label="Show">
            {FILTERS.map((f) => (
              <button key={f.v} type="button" aria-pressed={show === f.v} onClick={() => setShow(f.v)}
                className={`rounded px-2 py-[2px] text-[12px] font-semibold ${focusRing}`}
                style={show === f.v ? { background: T.base, color: '#fff' } : { color: T.ink2 }}>{f.l}</button>
            ))}
          </span>
          <label className="relative">
            <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.muted }} aria-hidden />
            <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Find a tool" aria-label="Find a tool"
              className={`${input} ${focusRing} w-[180px] py-1 pl-7 text-[12.5px]`} style={{ borderColor: T.border }} />
          </label>
        </span>
      )}>
      {q.isLoading ? <Loading what="AI tools" /> : q.isError ? <div className="p-4"><Failed message="AI tools could not be loaded." onRetry={() => q.refetch()} /></div>
        : !rows.length ? (
          <Empty title={q.data?.length ? 'No tool matches' : 'No AI tools found yet'}>
            {q.data?.length ? 'Choose another filter or clear the search.' : 'AI tools show here once the CAIVA agent or an agentless scan finds one on a PC.'}
          </Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className={`w-full ${DENSE}`} data-ai-tools>
              <thead><tr>
                <th className={TH}>Tool</th><th className={TH}>Used on</th>
                <th className={TH} title="Worked out by fixed rules from what CAIVA scanned; you decide">Suggestion and why</th>
                <th className={TH}>Decision</th><th className={TH}><span className="sr-only">Decide</span></th>
              </tr></thead>
              <tbody>
                {rows.map((t) => <ToolRow key={t.key} t={t} canEdit={canEdit} focused={t.key === focus} onDecide={(s) => setOpen({ t, s })} />)}
              </tbody>
            </table>
          </div>
        )}
      {open && (
        <AiApprovalDialog initial={open.s} onClose={() => setOpen(null)}
          target={{ key: open.t.key, name: open.t.name, status: open.t.decision.status, conditions: open.t.decision.conditions,
            hosts: open.t.host_list, suggestedConditions: open.t.recommendation.conditions }} />
      )}
    </Box>
  );
}
