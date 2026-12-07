'use client';

/*
 * Inventory -> AI (/assets?tab=ai): every AI tool, runtime and model found on the hosts of the inventory.
 *
 * Data: GET /ai-inventory/items (aiApi.ts), one row per (host, tool) with its users. Search and filters live in the URL
 * (?c.aireg.*), the open item too (?ai.pick=<id>), so Back from a host returns to the same list.
 * The cards and category chips count the rows below and filter them on click, so a number always equals its list.
 * "Track as asset" is the existing TrackSoftware flow; approval is AiApprovalDialog (assets:asset_inventory:edit).
 */
import { useMemo } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { ListBar, ListEmpty, SortBtn, useListSearch, type ListDef, type ListSearch } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { useUrlState } from '@/lib/interactive/nav';
import { AiApprovalButtons, AiAssetPanel, AiTrack, ApprovalChip, ExposureCell } from './AiAssetPanel';
import { AiSettingsCard } from './AiSettings';
import { aiItems, aiItemsKey, APPROVAL_LABEL, categoryLabel, isApproved, usersLabel, type AiItem } from './aiApi';

export const AI_DEF: ListDef<AiItem> = {
  key: 'aireg', scope: 'AI tools found on your assets',
  fields: [
    { key: 'name', label: 'Tool', get: (r) => r.name },
    { key: 'version', label: 'Version', get: (r) => r.version },
    { key: 'host', label: 'Host', get: (r) => r.host_name },
    { key: 'users', label: 'Users', get: (r) => r.users },
    { key: 'models', label: 'Models', get: (r) => r.models?.map((m) => m.name) },
    { key: 'ports', label: 'Listening on', get: (r) => r.listen?.map((l) => `${l.bind}:${l.port}`) },
  ],
  facets: [
    { key: 'category', label: 'Category', type: 'enum', get: (r) => categoryLabel(r.category) },
    { key: 'approval', label: 'Approval', type: 'enum', get: (r) => APPROVAL_LABEL[r.approval?.status ?? 'unreviewed'] },
    { key: 'running', label: 'Running', type: 'bool', trueLabel: 'Running now', falseLabel: 'Not running', get: (r) => r.running },
    { key: 'exposed', label: 'Exposed to the network', type: 'bool', trueLabel: 'Reachable from the network', falseLabel: 'Not exposed', get: (r) => r.exposed },
    { key: 'unapproved', label: 'Not approved', type: 'bool', trueLabel: 'Not approved (rejected or not reviewed)', falseLabel: 'Approved', get: (r) => !isApproved(r) },
    { key: 'has_models', label: 'Has models', type: 'bool', trueLabel: 'Has models on disk', falseLabel: 'No models', get: (r) => (r.models?.length ?? 0) > 0 },
    { key: 'tracked', label: 'Tracked as its own asset', type: 'bool', trueLabel: 'Tracked as an asset', falseLabel: 'Not tracked', get: (r) => !!r.tracked_asset_id },
    { key: 'status', label: 'Still present', type: 'bool', trueLabel: 'Still present', falseLabel: 'No longer seen', get: (r) => r.status !== 'removed' },
    { key: 'model_count', label: 'Number of models', type: 'range', get: (r) => r.models?.length ?? 0 },
  ],
};

const PAGE = 50;
const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';
const PAGER_BTN = 'cursor-pointer rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-white';

/** The item table, shared by the register and a host's AI tab (no Host column there). */
export function AiItemsTable({ rows, list, q = '', showHost = true, canEdit, canTrack, onOpen, onTracked }: {
  rows: AiItem[]; list?: ListSearch<AiItem>; q?: string; showHost?: boolean; canEdit: boolean; canTrack: boolean;
  onOpen: (r: AiItem) => void; onTracked?: () => void;
}) {
  const th = (k: string, label: string, cls = '') => <th className={`ix-thead px-3 py-2 ${cls}`}>{list ? <SortBtn list={list} k={k}>{label}</SortBtn> : label}</th>;
  return (
    <table className="w-full table-fixed border-collapse" data-ai-table>
      <colgroup>
        <col style={{ width: '17%' }} /><col style={{ width: '8%' }} />{showHost && <col style={{ width: '12%' }} />}
        <col style={{ width: '8%' }} /><col style={{ width: '7%' }} /><col style={{ width: '15%' }} /><col style={{ width: '6%' }} />
        <col style={{ width: '15%' }} /><col />
      </colgroup>
      <thead>
        <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
          {th('name', 'Tool')}{th('version', 'Version')}{showHost && th('host', 'Host')}{th('users', 'Users')}
          {th('running', 'Running')}<th className="ix-thead px-3 py-2">Listening on</th>{th('model_count', 'Models', 'text-right')}
          {th('approval', 'Approval')}<th className="ix-thead px-3 py-2">Tracked as asset</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id} className={`cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC] ${r.status === 'removed' ? 'opacity-60' : ''}`} onClick={() => onOpen(r)} data-ai-row={r.id}>
            <td className={TD} style={{ overflowWrap: 'anywhere' }}>
              <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(r); }} className="cursor-pointer border-0 bg-transparent p-0 text-left font-semibold text-[#0F172A] hover:text-[#005B96] hover:underline">
                <Mark text={r.name} q={q} />
              </button>
              <span className="block text-[11px] text-[#64748B]">{categoryLabel(r.category)}{r.status === 'removed' ? ' · no longer seen' : ''}</span>
            </td>
            <td className={`${TD} font-mono text-[11.5px]`} style={{ overflowWrap: 'anywhere' }}>{r.version || <span className="font-sans text-[#94A3B8]">—</span>}</td>
            {showHost && (
              <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                <Link href={`/assets/${r.host_asset_id}`} onClick={(e) => e.stopPropagation()} className="font-semibold text-[#005B96] hover:underline"><Mark text={r.host_name} q={q} /></Link>
              </td>
            )}
            <td className={TD} style={{ overflowWrap: 'anywhere' }} title={r.users?.length > 2 ? r.users.join(', ') : undefined}>{r.users?.length ? <Mark text={usersLabel(r.users)} q={q} /> : <span className="text-[#94A3B8]">all users</span>}</td>
            <td className={TD}>{r.running ? <span className="font-semibold text-[#1F7A54]">Running</span> : <span className="text-[#94A3B8]">No</span>}</td>
            <td className={TD}><ExposureCell r={r} /></td>
            <td className={`${TD} text-right tabular-nums`} title={r.models?.map((m) => m.name).join(', ') || undefined}>{r.models?.length ?? 0}</td>
            {/* the dialog is a portal, but React still bubbles its clicks to the row: stop them here */}
            <td className={TD} onClick={(e) => e.stopPropagation()}>
              <span className="flex flex-wrap items-center gap-1"><ApprovalChip status={r.approval?.status} conditions={r.approval?.conditions} />
                {r.status !== 'removed' && <AiApprovalButtons r={r} canEdit={canEdit} />}</span>
            </td>
            <td className={TD} onClick={(e) => e.stopPropagation()}>
              <AiTrack r={r} canTrack={canTrack} onTracked={onTracked} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Stat({ n, label, on, onClick, tone }: { n: number; label: string; on: boolean; onClick: () => void; tone?: string }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={on} data-ai-card={label}
      className={`flex min-w-0 flex-1 cursor-pointer flex-col items-start rounded-[13px] border bg-white px-3.5 py-2.5 text-left hover:border-[#005B96] ${on ? 'border-[#005B96] ring-1 ring-[#005B96]' : 'border-[#E2E5EC]'}`}>
      <span className="text-[11px] text-[#64748B]">{label}</span>
      <b className="mt-0.5 text-[21px] font-semibold tabular-nums" style={{ color: tone ?? '#0F172A' }}>{n.toLocaleString()}</b>
    </button>
  );
}

export default function AiRegister() {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('assets:asset_inventory:edit');
  const canTrack = hasPermission('assets:asset_inventory:create');
  const canSettings = hasPermission('admin:settings:edit');
  const [removed, setRemoved] = useUrlState<string>('ai.removed', '');  // '1': also list what is no longer seen
  const scope = removed === '1' ? 'all' : 'present';
  const q = useQuery({ queryKey: [...aiItemsKey, scope], queryFn: () => aiItems(scope) });
  const all = useMemo(() => q.data?.rows ?? [], [q.data]);
  const L = useListSearch(AI_DEF, all);
  const [pick, setPick] = useUrlState<string>('ai.pick', '');
  const picked = all.find((r) => r.id === pick) ?? null;
  const [pageStr, setPage] = useUrlState<string>('ai.page', '1');
  const pages = Math.max(1, Math.ceil(L.rows.length / PAGE));
  const page = Math.min(Math.max(1, Number(pageStr) || 1), pages);
  const shown = L.rows.slice((page - 1) * PAGE, page * PAGE);
  const f = L.s.filters;
  const refresh = () => qc.invalidateQueries({ queryKey: ['ai-inventory'] });

  const cards = useMemo(() => ({
    running: all.filter((r) => r.running).length,
    exposed: all.filter((r) => r.exposed).length,
    unapproved: all.filter((r) => !isApproved(r)).length,
    models: all.reduce((n, r) => n + (r.models?.length ?? 0), 0),
  }), [all]);
  const cats = useMemo(() => {
    const m = new Map<string, number>();
    all.forEach((r) => m.set(categoryLabel(r.category), (m.get(categoryLabel(r.category)) ?? 0) + 1));
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1]);
  }, [all]);

  return (
    <div className="flex flex-col gap-2.5 pb-3" data-ai-register>
      <div className="flex flex-wrap gap-2.5">
        <Stat n={all.length} label="Total" on={!L.active} onClick={L.clear} />
        <Stat n={cards.running} label="Running" on={f.running === '1'} onClick={() => L.toggle('running', '1')} />
        <Stat n={cards.exposed} label="Exposed" on={f.exposed === '1'} onClick={() => L.toggle('exposed', '1')} tone={cards.exposed ? '#B23A3A' : undefined} />
        <Stat n={cards.unapproved} label="Unapproved" on={f.unapproved === '1'} onClick={() => L.toggle('unapproved', '1')} tone={cards.unapproved ? '#9A6410' : undefined} />
        <Stat n={cards.models} label="Models" on={f.has_models === '1'} onClick={() => L.toggle('has_models', '1')} />
      </div>
      {cats.length > 0 && (
        <div className="flex flex-wrap gap-1.5" data-ai-categories>
          {cats.map(([c, n]) => (
            <button key={c} type="button" aria-pressed={f.category === c} onClick={() => L.toggle('category', c)}
              className={`cursor-pointer rounded-md border px-2 py-[2px] text-[11.5px] font-semibold ${f.category === c ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#9cc0dd] bg-[#EFF5FA] text-[#014A81] hover:border-[#005B96]'}`}>
              {c} <span className="font-normal tabular-nums opacity-80">{n}</span>
            </button>
          ))}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1"><ListBar def={AI_DEF} list={L} views="inventory.ai" /></div>
        <label className="inline-flex cursor-pointer items-center gap-1.5 whitespace-nowrap text-[11.5px] text-[#475569]" title="Also list AI that was found before but is no longer seen">
          <input type="checkbox" checked={removed === '1'} onChange={(e) => { setRemoved(e.target.checked ? '1' : null); setPage(null); }} className="accent-[#005B96]" />
          Show removed
        </label>
      </div>

      <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white">
        <div className="border-b border-[#EEF1F4] bg-white px-3.5 py-2.5">
          <h2 className="m-0 text-[13px] font-bold text-[#0F172A]">AI on your assets</h2>
          <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">Local model servers, AI apps and coding tools, AI libraries and models found by the agent, agentless scans and the network probe.</p>
        </div>
        {q.isLoading ? (
          <div className="flex items-center gap-2 px-4 py-8 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Reading the AI found on every asset…</div>
        ) : q.isError ? (
          <div className="px-4 py-8 text-[12.5px] text-[#B23A3A]">The AI list could not be loaded. Reload the page to try again.</div>
        ) : (
          <div ref={L.box}>
            <AiItemsTable rows={shown} list={L} q={L.q} canEdit={canEdit} canTrack={canTrack} onOpen={(r) => setPick(r.id)} onTracked={refresh} />
            <ListEmpty def={AI_DEF} list={L} />
            {pages > 1 && (
              <div className="flex items-center justify-end gap-2 border-t border-[#EEF1F4] px-4 py-2 text-[11.5px] text-[#64748B]">
                <span className="tabular-nums">{((page - 1) * PAGE + 1).toLocaleString()}–{Math.min(page * PAGE, L.rows.length).toLocaleString()} of {L.rows.length.toLocaleString()}</span>
                <button type="button" disabled={page <= 1} onClick={() => setPage(String(page - 1))} className={PAGER_BTN}>‹ Previous</button>
                <span className="tabular-nums">Page {page} of {pages}</span>
                <button type="button" disabled={page >= pages} onClick={() => setPage(String(page + 1))} className={PAGER_BTN}>Next ›</button>
              </div>
            )}
          </div>
        )}
      </div>

      {canSettings && <AiSettingsCard />}

      {picked && (
        <RightSlidePanel isOpen onClose={() => setPick(null)} title={picked.name} subtitle={`${categoryLabel(picked.category)} on ${picked.host_name}`} width="w-full max-w-xl">
          <AiAssetPanel r={picked} canEdit={canEdit} canTrack={canTrack} onTracked={refresh} />
        </RightSlidePanel>
      )}
    </div>
  );
}
