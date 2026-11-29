'use client';

/*
 * Rule search for the CIS library: every enabled, approved rule (20,000+), searched on the server.
 * State lives in the URL (?f.q= &f.match= &f.severity= ...) so a link reopens the same result.
 * The severity counts are computed under the current search with the severity filter lifted, so a
 * count always equals the result total you get by clicking it.
 */
import { useEffect, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Loader2 } from 'lucide-react';
import { SmartSearch, useUrlSmartSearch, EMPTY_SEARCH } from '@/components/interactive/SmartSearch';
import { SavedViews } from '@/components/interactive/SavedViews';
import { Mark } from '@/lib/interactive/mark';
import { without } from '@/lib/interactive/filters';
import { SEV, sevOf } from '@/lib/interactive/tokens';
import { exportRows } from '@/lib/interactive/cardSearch';
import { prettyBenchmark, searchRules, type CisRuleRow } from '@/lib/interactive/entities/cisRules';

const PAGE = 50;
const SEVS = ['critical', 'high', 'medium', 'low', 'info'];
const COLS: { key: string; label: string; w?: string }[] = [
  { key: 'rule_id', label: 'Rule', w: 'w-[92px]' }, { key: 'title', label: 'Title' }, { key: 'benchmark', label: 'Benchmark', w: 'w-[230px]' },
  { key: 'severity', label: 'Severity', w: 'w-[84px]' }, { key: 'level', label: 'Level', w: 'w-[64px]' }, { key: 'runner_type', label: 'Check', w: 'w-[110px]' },
];
export const SCOPE = 'CIS rules in the library';

export default function RuleSearch({ onOpenRule }: { onOpenRule: (id: number) => void }) {
  const [s, setS] = useUrlSmartSearch('f');
  const [sort, setSort] = useState('benchmark');
  const [page, setPage] = useState(0);
  const key = JSON.stringify(s);
  useEffect(() => { setPage(0); }, [key, sort]);
  const active = !!s.q.trim() || Object.keys(s.filters).length > 0;
  const opts = { q: s.q.trim(), matchOn: s.matchOn };

  const res = useQuery({
    queryKey: ['cis-rule-search', key, sort, page],
    queryFn: () => searchRules(s.filters, { ...opts, sort, skip: page * PAGE, limit: PAGE }),
    enabled: active, placeholderData: keepPreviousData,
  });
  const sev = useQuery({
    queryKey: ['cis-rule-search', 'severity', JSON.stringify({ ...s, filters: without(s.filters, ['severity']) })],
    queryFn: () => searchRules(without(s.filters, ['severity']), { ...opts, limit: 1 }, 'severity'),
    placeholderData: keepPreviousData, staleTime: 30_000,
  });
  const sevCount = (k: string) => sev.data?.groups?.find((g) => g.key === k)?.count ?? 0;
  const total = res.data?.total ?? 0;
  const rows: CisRuleRow[] = res.data?.rows ?? [];
  const toggleSev = (k: string) => setS({ ...s, filters: s.filters.severity === k ? without(s.filters, ['severity']) : { ...s.filters, severity: k } });
  // every matching rule, 200 a request (the endpoint's page limit), in the order on screen
  const [exporting, setExporting] = useState(false);
  const exportCsv = async () => {
    setExporting(true);
    try {
      const all: CisRuleRow[] = [];
      for (let skip = 0; skip < 50000; skip += 200) {
        const page = await searchRules(s.filters, { ...opts, sort, skip, limit: 200 });
        all.push(...page.rows);
        if (!page.rows.length || all.length >= page.total) break;
      }
      exportRows('cis_rules', COLS.map((c) => c.label), all.map((r) => COLS.map((c) => String((r as Record<string, unknown>)[c.key] ?? ''))));
    } finally { setExporting(false); }
  };

  return (
    <div className={active ? 'flex min-h-0 flex-1 flex-col gap-3' : 'flex flex-col gap-3'} data-list="cis-rules" data-list-scope={SCOPE} role="search" aria-label={`Search ${SCOPE}`}>
      <div className="rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
        <SmartSearch entity="cisRules" value={s} onChange={setS} placeholder={`Search ${SCOPE}: rule id, title, section, benchmark…`}>
          {active && (
            <span className="shrink-0 whitespace-nowrap text-[11.5px] tabular-nums text-[#64748B]" aria-live="polite" data-list-count={rows.length} data-list-total={total} data-loading={res.isFetching || undefined}>
              <b className="font-semibold text-[#0F172A]" data-rule-total={total}>{total.toLocaleString()}</b> rule{total === 1 ? '' : 's'} match
            </span>
          )}
          <SavedViews scope="cis.library" current={s as unknown as Record<string, unknown>}
            onApply={(p) => setS({ q: String(p.q ?? ''), matchOn: Array.isArray(p.matchOn) ? (p.matchOn as string[]) : [], filters: (p.filters ?? {}) as Record<string, string> })} />
        </SmartSearch>
        <div className="mt-2 flex flex-wrap items-center gap-1.5" aria-label="Rules by severity">
          <span className="text-[11px] text-[#64748B]">{active ? 'Matching rules by severity' : 'Rules by severity'}</span>
          {SEVS.map((k) => {
            const n = sevCount(k), on = s.filters.severity === k;
            return (
              <button key={k} type="button" aria-pressed={on} data-sev={k} data-count={n} onClick={() => toggleSev(k)}
                title={`${n.toLocaleString()} ${SEV[sevOf(k)].label.toLowerCase()} rules${active ? ' match the search' : ''} — click to ${on ? 'clear this filter' : 'list them'}`}
                className={`inline-flex cursor-pointer items-center gap-1.5 rounded-full border px-2 py-[2px] text-[11.5px] font-medium hover:border-[#005B96] ${on ? 'border-[#005B96] bg-[#EFF5FA] text-[#014A81]' : 'border-[#E2E5EC] bg-white text-[#334155]'}`}>
                <i aria-hidden className="inline-block h-[8px] w-[8px] rounded-[2px]" style={{ background: SEV[sevOf(k)].c }} />
                {SEV[sevOf(k)].label} <b className="tabular-nums">{sev.isLoading ? '…' : n.toLocaleString()}</b>
              </button>
            );
          })}
        </div>
      </div>

      {active && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-gray-200 bg-white shadow-sm" aria-busy={res.isFetching}>
          {res.isError ? (
            <div className="flex items-center justify-center gap-2 p-6 text-sm text-red-700">Could not search the rule library. <button type="button" className="font-semibold underline" onClick={() => res.refetch()}>Retry</button></div>
          ) : res.isLoading ? (
            <div className="flex items-center gap-2 p-6 text-sm text-gray-500"><Loader2 className="h-4 w-4 animate-spin" /> Searching rules…</div>
          ) : !rows.length ? (
            <div className="flex items-center justify-center gap-2 p-6 text-sm text-gray-600">No {SCOPE} match. <button type="button" className="font-semibold text-[#005B96] hover:underline" onClick={() => setS(EMPTY_SEARCH)}>Clear filters</button></div>
          ) : (
            <>
              <div className="min-h-0 flex-1 overflow-auto">
                <table className="w-full table-fixed border-collapse text-left text-xs">
                  <thead className="sticky top-0 z-10 bg-gray-50 text-[10.5px] uppercase tracking-wide text-gray-500">
                    <tr>{COLS.map((c) => {
                      const on = sort.replace(/^-/, '') === c.key;
                      return (
                        <th key={c.key} className={`border-b border-gray-200 px-3 py-2 font-semibold ${c.w ?? ''}`} aria-sort={on ? (sort.startsWith('-') ? 'descending' : 'ascending') : undefined}>
                          <button type="button" onClick={() => setSort(sort === c.key ? `-${c.key}` : c.key)} className="inline-flex cursor-pointer items-center gap-1 uppercase hover:text-[#005B96]">
                            {c.label}{on && (sort.startsWith('-') ? <ArrowDown size={11} /> : <ArrowUp size={11} />)}
                          </button>
                        </th>
                      );
                    })}</tr>
                  </thead>
                  <tbody className={res.isFetching ? 'opacity-60' : ''}>
                    {rows.map((r) => (
                      <tr key={r.id} data-rule-row={r.id} tabIndex={0} role="button" onClick={() => onOpenRule(r.id)} onKeyDown={(e) => { if (e.key === 'Enter') onOpenRule(r.id); }}
                        title="Open the rule: which assets it applies to" className="cursor-pointer border-b border-gray-100 hover:bg-[#F2F6FA] focus-visible:bg-[#EAF2F8] outline-none">
                        <td className="px-3 py-1.5 font-mono text-[11px] text-gray-700"><Mark text={r.rule_id} q={s.q} /></td>
                        <td className="truncate px-3 py-1.5 font-medium text-gray-900" title={r.title}><Mark text={r.title} q={s.q} /></td>
                        <td className="truncate px-3 py-1.5 text-gray-600" title={r.benchmark}><Mark text={prettyBenchmark(r.benchmark)} q={s.q} /></td>
                        <td className="px-3 py-1.5 font-semibold capitalize" style={{ color: r.severity ? SEV[sevOf(r.severity)].ink : '#94A3B8' }}>{r.severity || '—'}</td>
                        <td className="px-3 py-1.5 text-gray-700">{r.level || '—'}</td>
                        <td className="px-3 py-1.5 text-gray-700">{r.runner_type === 'manual' ? 'Manual' : String(r.runner_type ?? '—').replace(/_/g, ' ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex items-center justify-between gap-2 border-t border-gray-100 px-3 py-2 text-[11.5px] text-gray-600">
                <span>Showing <b className="tabular-nums text-gray-900">{(page * PAGE + 1).toLocaleString()}–{(page * PAGE + rows.length).toLocaleString()}</b> of <b className="tabular-nums text-gray-900" data-register-total={total}>{total.toLocaleString()}</b> rules</span>
                <span className="flex items-center gap-1.5">
                  <button type="button" onClick={exportCsv} className="rounded-md border border-gray-300 bg-white px-2 py-1 hover:bg-gray-50" disabled={exporting} title={`Export all ${total.toLocaleString()} matching rules in this order`}>{exporting ? 'Exporting…' : 'Export CSV'}</button>
                  <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="rounded-md border border-gray-300 bg-white px-2 py-1 hover:bg-gray-50 disabled:opacity-40">Previous</button>
                  <button type="button" disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)} className="rounded-md border border-gray-300 bg-white px-2 py-1 hover:bg-gray-50 disabled:opacity-40">Next</button>
                </span>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
