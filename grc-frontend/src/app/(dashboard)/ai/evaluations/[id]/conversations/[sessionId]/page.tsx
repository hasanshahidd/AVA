'use client';

/** One AI Observability conversation inside a test: where it came from (title, app, PC, person, date, a link to it in
 *  AI Observability), then its prompts in time order, numbered 1, 2, 3, each with its answer, scores and review bar.
 *  Filters: all prompts / failed only. */
import { useState } from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronRight, ExternalLink } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { focusRing, T } from '@/lib/interactive/tokens';
import { api, errText, KEYS, when } from '../../../_api';
import { Box, BTN, EvalHeader, Failed, INPUT, Loading } from '../../../_ui';
import { pcName } from '../../../_real';
import { Item } from '../../../_answer';

const PAGE = 100;

export default function TestConversationPage() {
  const p = useParams<{ id: string; sessionId: string }>();
  const id = Number(p?.id);
  const sid = Number(p?.sessionId);
  const qc = useQueryClient();
  const [filter, setFilter] = useState<'all' | 'failed'>('all');
  const [offset, setOffset] = useState(0);
  const ok = Number.isInteger(id) && Number.isInteger(sid) && sid > 0;
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const exp = useQuery({ queryKey: KEYS.exp(id), queryFn: () => api.exp(id), enabled: ok });
  const res = useQuery({
    queryKey: [...KEYS.results(id), 'conversation', sid, filter, offset],
    queryFn: () => api.results(id, { filter, session_id: sid, offset, limit: PAGE }),
    enabled: ok,
  });

  if (!ok) return <Failed text="This is not a conversation address." />;
  if (exp.isError && !exp.data) return <Failed text={errText(exp.error, 'view this test')} retry={() => exp.refetch()} />;
  if (res.isError && !res.data) return <Failed text={errText(res.error, 'load this conversation')} retry={() => res.refetch()} />;
  if (!exp.data || !res.data) return <Loading what="the conversation" />;
  const e = exp.data;
  const c = res.data.conversation;
  const title = c?.title ?? `Conversation ${sid}`;
  const results = res.data.results;
  const total = res.data.total;
  const where = [c?.app, c?.host && `PC ${pcName(meta.data, c.host)}`, c?.person, c?.started_at && when(c.started_at)].filter(Boolean).join(' · ');

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-test-conversation={sid}>
      <nav aria-label="Breadcrumb" className="flex min-w-0 flex-wrap items-center gap-1 pb-1 text-[12px]" style={{ color: T.muted }}>
        <Link href="/ai/evaluations?results=1" className={`hover:underline ${focusRing}`} style={{ color: T.base }}>Results</Link>
        <ChevronRight size={12} aria-hidden />
        <Link href={`/ai/evaluations/${e.id}`} className={`truncate hover:underline ${focusRing}`} style={{ color: T.base }}>{e.name}</Link>
        <ChevronRight size={12} aria-hidden />
        <span className="truncate" style={{ color: T.text }} aria-current="page">{title}</span>
      </nav>
      <EvalHeader title={title}
        sub={<>{where}{c ? ` · ${c.prompts} prompt${c.prompts === 1 ? '' : 's'} scored` : ''}{c?.failed ? ` · ${c.failed} failed` : ''}</>}
        actions={(
          <Link href={`/ai/observability/sessions/${sid}`} className={BTN} style={{ borderColor: T.base, color: T.base }} data-ai-eval-origin="">
            Open in AI Observability <ExternalLink size={13} aria-hidden />
          </Link>
        )} />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          <Box title={`Prompts (${total})`} sub="In the order they were asked."
            right={(
              <select value={filter} onChange={(ev) => { setFilter(ev.target.value as 'all' | 'failed'); setOffset(0); }} aria-label="Show"
                className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                <option value="all">All prompts</option><option value="failed">Failed only</option>
              </select>
            )}>
            <ol className="m-0 flex list-none flex-col gap-2 p-3">
              {results.map((r) => <Item key={r.id} e={e} r={r} canEdit={!!meta.data?.can_edit} inConversation
                onReviewed={() => qc.invalidateQueries({ queryKey: KEYS.results(id) })} />)}
              {!results.length && (
                <li className="py-6 text-center text-[12.5px]" style={{ color: T.muted }}>
                  {filter === 'failed' ? 'No prompt of this conversation failed.' : 'No prompt of this conversation is part of this test.'}
                </li>
              )}
            </ol>
            {total > PAGE && (
              <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.muted }}>
                {offset + 1}–{Math.min(offset + PAGE, total)} of {total}
                <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Previous</button>
                <button type="button" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Next</button>
              </div>
            )}
          </Box>
        </div>
      </OneWindow>
    </div>
  );
}
