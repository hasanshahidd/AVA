'use client';

/** An AI Observability test's conversations, one row each (title, app, PC, person, started, prompts scored, passed /
 *  failed, each scorer's average): failures first, then newest. A row opens that conversation inside the test.
 *  Private file: not a route. */
import { useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { focusRing, T } from '@/lib/interactive/tokens';
import { api, errText, KEYS, score, when, type ExperimentFull, type Meta } from './_api';
import { DENSE, Failed, Loading, TD, Th, TH } from './_ui';
import { pcName } from './_real';

export function conversationHref(testId: number, sessionId: number | null): string | null {
  return sessionId ? `/ai/evaluations/${testId}/conversations/${sessionId}` : null;
}

export function ConversationTable({ e, meta, filter, scorer, active }: {
  e: ExperimentFull; meta?: Meta; filter: 'all' | 'failed'; scorer?: string; active: boolean;
}) {
  const router = useRouter();
  const q = useQuery({
    queryKey: [...KEYS.results(e.id), 'conversations', filter, scorer ?? ''],
    queryFn: () => api.testConversations(e.id, { filter, scorer }),
    refetchInterval: active ? 3000 : false,
  });
  if (q.isError && !q.data) return <Failed text={errText(q.error, 'load the conversations')} retry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the conversations" />;
  const rows = q.data.conversations;
  return (
    <div className="overflow-x-auto">
      <table className={`w-full min-w-[980px] table-fixed border-collapse ${DENSE}`} data-ai-eval-conversations="">
        <colgroup>
          <col /><col style={{ width: 120 }} /><col style={{ width: 140 }} /><col style={{ width: 110 }} /><col style={{ width: 130 }} />
          <col style={{ width: 70 }} /><col style={{ width: 110 }} /><col style={{ width: 230 }} />
        </colgroup>
        <thead><tr className="text-left">
          <Th className={TH}>Conversation</Th><Th className={TH}>App</Th><Th className={TH}>PC</Th><Th className={TH}>Person</Th>
          <Th className={TH}>Started</Th><Th className={`${TH} text-right`}>Prompts</Th><Th className={TH}>Passed / failed</Th><Th className={TH}>Average score</Th>
        </tr></thead>
        <tbody>
          {rows.map((c) => {
            const href = conversationHref(e.id, c.session_id);
            return (
              <tr key={c.session_id ?? 'none'} className={`border-b border-[#EEF1F4] ${href ? 'cursor-pointer' : ''}`} data-ai-eval-conversation={c.session_id ?? ''}
                onClick={() => href && router.push(href)}>
                <td className={TD}>
                  {href ? (
                    <a href={href} onClick={(ev) => { ev.preventDefault(); ev.stopPropagation(); router.push(href); }}
                      className={`font-semibold text-[#0F172A] hover:underline ${focusRing}`} style={{ overflowWrap: 'anywhere' }}>{c.title}</a>
                  ) : <span className="font-semibold">{c.title}</span>}
                </td>
                <td className={TD} style={{ overflowWrap: 'anywhere' }}>{c.app ?? '—'}</td>
                <td className={TD} style={{ overflowWrap: 'anywhere' }}>{pcName(meta, c.host) ?? '—'}</td>
                <td className={TD} style={{ overflowWrap: 'anywhere' }}>{c.person ?? '—'}</td>
                <td className={`${TD} text-[11.5px]`}>{when(c.started_at)}</td>
                <td className={`${TD} text-right tabular-nums`}>{c.prompts}</td>
                <td className={`${TD} tabular-nums`}>
                  <span style={{ color: T.success }}>{c.passed}</span> / <span style={{ color: c.failed ? T.danger : T.muted, fontWeight: c.failed ? 700 : undefined }}>{c.failed}</span>
                </td>
                <td className={TD}>
                  <div className="flex flex-wrap gap-1">
                    {e.scorers.map((s) => {
                      const v = c.scores[s.key];
                      const pass = v == null ? null : s.direction === 'higher' ? v >= s.threshold : v <= s.threshold;
                      return (
                        <span key={s.key} title={`${s.name}: average ${score(v)} (pass mark ${s.direction === 'higher' ? 'at least' : 'at most'} ${s.threshold})`}
                          className="inline-flex items-start gap-1 rounded px-1.5 py-[1px] text-[10.5px] font-semibold leading-snug"
                          style={{ background: pass == null ? T.subtle : pass ? '#ECFDF5' : '#FDECEC', color: pass == null ? T.muted : pass ? T.success : T.danger }}>
                          <span>{s.name}</span> <span className="shrink-0 tabular-nums">{score(v)}</span>
                        </span>
                      );
                    })}
                  </div>
                </td>
              </tr>
            );
          })}
          {!rows.length && (
            <tr><td colSpan={8} className={`${TD} py-6 text-center`} style={{ color: T.muted }}>
              {active ? 'Conversations appear here as their prompts are scored.' : 'No conversation matches these filters.'}
            </td></tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
