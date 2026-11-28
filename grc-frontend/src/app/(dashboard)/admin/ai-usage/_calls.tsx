'use client';

/**
 * The AI calls behind one mark of the token-usage page (a time bar, a module, a feature, a person).
 * The heading says in words which calls these are; the token total printed is the sum of the rows
 * listed, so it can be compared with the figure that was clicked.
 */
import { useQuery } from '@tanstack/react-query';
import { adminApi } from '@/lib/api';
import { ListBar, ListEmpty, SortBtn, useListSearch } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { AI_CALLS } from '@/lib/interactive/pageLists';

/* eslint-disable @typescript-eslint/no-explicit-any */

export type CallsDrill = { title: string; module?: string; feature?: string; user?: string; from: string; to?: string };

const LIMIT = 500;   // the events endpoint's own maximum
const TH = 'border-b border-[#E3E2D9] bg-[#FAF9F4] px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.4px] text-[#77807A]';
const TD = 'border-b border-[#F2F1E9] px-3 py-1.5 text-[12.5px] text-[#39423C]';

/** Pure view over already-loaded calls (the fixture page renders this with fixture rows). */
export function AiCallsList({ title, rows, total, loading = false, onClose }: { title: string; rows: any[]; total: number; loading?: boolean; onClose?: () => void }) {
  const L = useListSearch(AI_CALLS, rows);
  const tokens = L.rows.reduce((s: number, e: any) => s + (e.total_tokens || 0), 0);
  return (
    <section data-ai-calls className="mt-[14px] overflow-hidden rounded-[12px] border border-[#E3E2D9] bg-white">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#F2F1E9] px-5 py-3">
        <div>
          <div className="text-[14.5px] font-semibold text-[#1C221F]" data-ai-calls-title>{title}</div>
          <div className="mt-0.5 text-[12px] text-[#77807A]" data-ai-calls-total={total} data-ai-calls-tokens={tokens}>
            {loading ? 'Loading…' : <>{total.toLocaleString()} AI call{total === 1 ? '' : 's'}{total > rows.length ? ` (the newest ${rows.length.toLocaleString()} are listed)` : ''} · {tokens.toLocaleString()} tokens in the rows listed</>}
          </div>
        </div>
        {onClose && <button type="button" onClick={onClose} className="cursor-pointer rounded-[8px] border border-[#DDDDD4] bg-white px-3 py-1.5 text-[12px] font-semibold text-[#39423C] hover:bg-[#FAF9F4]">Close</button>}
      </div>
      <div className="px-4 py-2.5">
        {rows.length > 0 && <ListBar def={AI_CALLS} list={L} />}
        {!loading && <ListEmpty def={AI_CALLS} list={L} />}
      </div>
      {L.rows.length > 0 && (
        <div className="max-h-[420px] overflow-auto" ref={L.box}>
          <table className="w-full border-separate border-spacing-0">
            <thead className="sticky top-0">
              <tr>
                <th className={TH}><SortBtn list={L} k="occurred_at">When</SortBtn></th>
                <th className={TH}><SortBtn list={L} k="username">User</SortBtn></th>
                <th className={TH}><SortBtn list={L} k="module_key">Module</SortBtn></th>
                <th className={TH}><SortBtn list={L} k="feature_key">Feature</SortBtn></th>
                <th className={TH}><SortBtn list={L} k="model">Model</SortBtn></th>
                <th className={TH + ' text-right'}><SortBtn list={L} k="total_tokens">Tokens</SortBtn></th>
                <th className={TH}><SortBtn list={L} k="status">Status</SortBtn></th>
              </tr>
            </thead>
            <tbody>
              {L.rows.map((e: any) => (
                <tr key={e.id} data-ai-call>
                  <td className={TD + ' whitespace-nowrap'}>{e.occurred_at ? new Date(e.occurred_at).toLocaleString() : '—'}</td>
                  <td className={TD}><Mark text={e.username ?? 'System'} q={L.q} /></td>
                  <td className={TD}><Mark text={e.module_key} q={L.q} /></td>
                  <td className={TD}><Mark text={e.feature_key} q={L.q} /></td>
                  <td className={TD}><Mark text={e.model ?? '—'} q={L.q} /></td>
                  <td className={TD + ' text-right tabular-nums'}>{(e.total_tokens ?? 0).toLocaleString()}</td>
                  <td className={TD}><Mark text={e.status} q={L.q} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function AiCalls({ drill, onClose }: { drill: CallsDrill; onClose: () => void }) {
  const q = useQuery({
    queryKey: ['admin', 'ai-usage', 'events', drill.module, drill.feature, drill.user, drill.from, drill.to],
    queryFn: async () => (await adminApi.getAIUsageEvents({
      date_from: drill.from, date_to: drill.to, module_key: drill.module, feature_key: drill.feature, username: drill.user, limit: LIMIT,
    })).data,
  });
  if (q.isError) return <p className="mt-3 text-[12.5px] text-[#A33B1F]" data-ai-calls-error>Could not load the AI calls behind this figure. <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold underline" onClick={() => q.refetch()}>Try again</button></p>;
  return <AiCallsList title={drill.title} rows={(q.data?.items ?? []) as any[]} total={q.data?.total ?? 0} loading={q.isLoading} onClose={onClose} />;
}
