'use client';

/** The asset's newest result per applicable rule, behind the same one-button Filters drawer as the estate dashboard. */
import { useMemo, useState } from 'react';
import { FilterBar, useUrlFilters, type FilterGroup, type FilterValue } from '@/components/interactive';
import { compliancePluginsApi } from '@/lib/api';
import { Card, Empty, Loading, Pill, nfmt } from '../../../../dashboard/_components/kit';
import { METHOD, sectionLabel, sevTone, Source, STATUS, useAssetCis, when } from '../../../_cis/dash/lib';

const KEYS = ['q', 'status', 'severity', 'section', 'changed'] as const;
const PAGE = 25;

export function AssetCisRules({ assetId, sections }: { assetId: number; sections: string[] }) {
  const url = useUrlFilters('c.cis');
  const [page, setPage] = useState(0);
  const value = useMemo(() => Object.fromEntries(KEYS.filter((k) => url.filters[k]).map((k) => [k, url.filters[k]])) as FilterValue, [url.filters]);
  const params = (v: FilterValue) => ({ ...v, changed: v.changed === '1' ? 'true' : undefined });
  const q = useAssetCis<{ total: number; rules: any[] }>(assetId, 'rules', { ...params(value), skip: page * PAGE, limit: PAGE });
  const groups: FilterGroup[] = useMemo(() => [
    { title: 'Search', fields: [{ key: 'q', label: 'Rule id or title', kind: 'text', placeholder: 'e.g. 1.1.1 or password' }] },
    { title: 'Results', fields: [
      { key: 'status', label: 'Result', kind: 'multi', options: ['failed', 'passed', 'error', 'skipped', 'pending'].map((s) => ({ value: s, label: STATUS[s].label })) },
      { key: 'severity', label: 'Severity', kind: 'multi', options: ['critical', 'high', 'medium', 'low'].map((s) => ({ value: s, label: sevTone(s).label })) },
      { key: 'changed', label: 'Changed in the latest scan', kind: 'toggle' },
    ] },
    { title: 'What is checked', fields: [{ key: 'section', label: 'Section', kind: 'multi', options: sections.map((s) => ({ value: s, label: sectionLabel(s) })) }] },
  ], [sections]);
  const count = async (v: FilterValue) => (await compliancePluginsApi.cisAsset(assetId, 'rules', { ...params(v), limit: 1 })).data.total as number;
  const rows = q.data?.rules ?? [];
  const total = q.data?.total ?? 0;

  return (
    <Card title="Rules on this asset" busy={q.isFetching} sub="Newest result per applicable rule: failing and most severe first">
      <div className="mt-2"><FilterBar groups={groups} value={value} unit="rules" count={count} onChange={(v) => { url.replaceAll(v); setPage(0); }} /></div>
      {q.isLoading ? <Loading rows={6} /> : !rows.length ? <Empty compact title={Object.keys(value).length ? 'No rule matches these filters' : 'No rule result yet'} /> : <>
        <ul className="m-0 mt-2 list-none p-0">
          {rows.map((r) => (
            <li key={r.plugin_id} className="grid grid-cols-[70px_1fr_110px_150px] items-start gap-3 border-b border-[#EEF1F5] py-2 text-[12px]">
              <Pill tone={sevTone(r.severity)} />
              <div className="min-w-0"><p className="m-0 truncate font-semibold" data-tip={r.title}>{r.title}</p>
                <p className="m-0 truncate text-[11px] text-[#64748B]"><code className="text-[10.5px]">{r.rule_id}</code> · {sectionLabel(r.section)}{r.found ? <> · <span data-tip={r.found}>{r.found}</span></> : null}</p></div>
              <Pill tone={r.runner_type === 'manual' && r.status === 'pending' ? STATUS.manual : STATUS[r.status] ?? STATUS.pending} />
              <p className="m-0 text-right text-[11px] text-[#64748B]">{when(r.started_at, true)} · {METHOD[r.method]?.label ?? r.method ?? '—'}
                {r.prev_status && r.prev_status !== r.status && <><br /><span>was {STATUS[r.prev_status]?.label ?? r.prev_status}</span></>}</p>
            </li>
          ))}
        </ul>
        <div className="mt-2 flex items-center justify-end gap-2 text-[11.5px] text-[#64748B]">
          <span className="tabular-nums">{page * PAGE + 1}–{Math.min(total, (page + 1) * PAGE)} of {nfmt(total)}</span>
          <button type="button" disabled={!page} onClick={() => setPage(page - 1)} className="rounded-[8px] border border-[#E2E5EC] bg-white px-2 py-1 disabled:opacity-40">Previous</button>
          <button type="button" disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)} className="rounded-[8px] border border-[#E2E5EC] bg-white px-2 py-1 disabled:opacity-40">Next</button>
        </div>
      </>}
      <Source>compliance-plugins/asset/{assetId}/rules · grc_cis_latest_result</Source>
    </Card>
  );
}
