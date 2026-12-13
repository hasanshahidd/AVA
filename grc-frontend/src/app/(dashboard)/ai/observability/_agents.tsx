'use client';

/** Agent graph (drawn by _graph.tsx) and agent behaviour: per agent, its tool preferences, loops (the same tool three
 *  times in a row) and its failure patterns. */
import { useQuery } from '@tanstack/react-query';
import { T } from '@/lib/interactive/tokens';
import { QK, getBehaviour, type Filters, type Range } from './_api';
import { AgentGraph } from './_graph';
import { StillReading, useReadingNote } from './_reading';
import { Box, Empty, Failed, Loading, compact, pct } from './_ui';

const KIND_WORD = { agent: 'Agent', subagent: 'Sub-agent' } as const;

/** The agent graph (_graph.tsx): kept under this name for the pages that place it. */
export function GraphTab({ range, filters }: { range: Range; filters: Filters }) {
  return <AgentGraph range={range} filters={filters} />;
}

export function BehaviourTab({ range, filters }: { range: Range; filters: Filters }) {
  const q = useQuery({ queryKey: QK.behaviour(range, filters), queryFn: () => getBehaviour(range, filters) });
  const note = useReadingNote(filters);
  if (q.isLoading) return <Loading what="agent behaviour" />;
  if (q.isError || !q.data) return <Failed message="Could not load agent behaviour." onRetry={() => q.refetch()} />;
  if (!q.data.agents.length) return <Box title="Agent behaviour">{note ? <StillReading note={note} /> : <Empty title="No agent activity in this range">Behaviour is read from traces with tool calls.</Empty>}</Box>;
  return (
    <div className="grid gap-3 xl:grid-cols-2" data-obs-behaviour>
      {q.data.agents.map((a) => (
        <Box key={a.id} title={a.label} sub={`${KIND_WORD[a.kind]} · ${compact(a.turns)} turns · ${compact(a.model_calls)} model calls · ${compact(a.tool_calls)} tool calls`}>
          <div className="grid grid-cols-4 gap-2 px-4 py-3">
            {[['Tools per turn', a.avg_tools_per_turn.toFixed(1)], ['Most in one turn', String(a.max_tools_in_turn)],
              ['Tool failure rate', pct(a.tool_error_rate)], ['Loops', String(a.loops)]].map(([k, v]) => (
              <div key={k} className="rounded-lg border px-2.5 py-1.5" style={{ borderColor: T.border }}>
                <p className="text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{k}</p>
                <p className="text-[16px] font-bold tabular-nums" style={{ color: k === 'Loops' && a.loops ? T.warning : T.text }}>{v}</p>
              </div>
            ))}
          </div>
          <div className="grid gap-3 px-4 pb-3 sm:grid-cols-2">
            <div>
              <p className="mb-1 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>Tool preferences</p>
              {a.tool_preferences.length ? a.tool_preferences.map((t) => (
                <div key={t.tool} className="mb-1 flex items-center gap-2 text-[12px]">
                  <span className="w-28 truncate font-semibold" title={t.tool}>{t.tool}</span>
                  <div className="h-1.5 flex-1 rounded-full" style={{ background: T.track }}><div className="h-full rounded-full" style={{ width: `${t.share * 100}%`, background: '#F59E0B' }} /></div>
                  <span className="w-12 text-right tabular-nums" style={{ color: T.muted }}>{compact(t.calls)}</span>
                </div>
              )) : <p className="text-[12px]" style={{ color: T.muted }}>No tool calls.</p>}
            </div>
            <div>
              <p className="mb-1 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>Failure patterns</p>
              {a.failure_patterns.length ? (
                <ul className="text-[12px]">{a.failure_patterns.map((f) => (
                  <li key={f.pattern} className="flex justify-between gap-2 border-t py-1" style={{ borderColor: T.line }}>
                    <span className="truncate" title={f.pattern}>{f.pattern}</span><span className="font-semibold tabular-nums" style={{ color: T.danger }}>{f.count}</span>
                  </li>))}</ul>
              ) : <p className="text-[12px]" style={{ color: T.success }}>No failed steps.</p>}
              {a.loop_turns.length > 0 && <p className="mt-2 text-[11.5px]" style={{ color: T.warning }}>Loops in {a.loop_turns.length} turn(s): the same tool three or more times in a row.</p>}
            </div>
          </div>
        </Box>
      ))}
    </div>
  );
}
