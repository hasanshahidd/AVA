'use client';

/** Agents tab: per agent, in plain words (tools per question, failed tool steps, repeats), its tool preferences and
 *  failure patterns; the agent graph (who called what) is the second view of the same tab. */
import { useQuery } from '@tanstack/react-query';
import { useUrlState } from '@/lib/interactive/nav';
import { T } from '@/lib/interactive/tokens';
import { QK, getBehaviour, type AgentBehaviour, type Filters, type Range } from './_api';
import { GraphTab } from './_agents';
import { StillReading, useReadingNote } from './_reading';
import { Box, Empty, Failed, Loading, Segmented, compact, pct } from './_ui';

const VIEWS = [{ value: 'behaviour', label: 'Behaviour' }, { value: 'graph', label: 'Who called what' }] as const;
type View = (typeof VIEWS)[number]['value'];
const VIEW_KEYS: View[] = VIEWS.map((v) => v.value);
/** The backend counts a repeat when the same tool runs 3 times in a row (stats.LOOP_RUN). */
const LOOP_RUN = 3;

/** One sentence a CISO reads at a glance: "uses about 27 tools per question · 1.5% of tool steps fail · …". */
export function plainWords(a: AgentBehaviour & { loop_turn_count?: number }): string {
  const tools = a.avg_tools_per_turn >= 10 ? Math.round(a.avg_tools_per_turn) : Number(a.avg_tools_per_turn.toFixed(1));
  const parts = [a.tool_calls ? `uses about ${tools} tool${tools === 1 ? '' : 's'} per question` : 'uses no tools'];
  if (a.tool_calls) parts.push(a.tool_errors ? `${pct(a.tool_error_rate)} of tool steps fail` : 'no tool step failed');
  if (a.loops) parts.push(a.loop_turn_count != null ? `repeated itself in ${compact(a.loop_turn_count)} question${a.loop_turn_count === 1 ? '' : 's'}`
    : `repeated itself ${compact(a.loops)} time${a.loops === 1 ? '' : 's'}`);
  return parts.join(' · ');
}

function AgentCard({ a }: { a: AgentBehaviour & { loop_turn_count?: number } }) {
  const shown = a.loop_turns.length;
  return (
    <Box title={a.label} sub={`${a.kind === 'subagent' ? 'Sub-agent' : 'Agent'} · ${compact(a.turns)} questions · ${compact(a.model_calls)} model calls · ${compact(a.tool_calls)} tool steps`}
      data-obs-agent={a.id}>
      <p className="px-4 pt-3 text-[13.5px] font-semibold" style={{ color: T.text }} data-obs-agent-summary>{plainWords(a)}</p>
      <p className="px-4 pb-1 text-[11.5px]" style={{ color: T.muted }}>
        Most tools in one question: {compact(a.max_tools_in_turn)}.
        {a.loops > 0 && <> A repeat is the same tool {LOOP_RUN} or more times in a row (often stuck, retrying): {compact(a.loops)} in this range.</>}
      </p>
      {shown > 0 && (
        <details className="px-4 text-[11.5px]" style={{ color: T.ink2 }}>
          <summary className="cursor-pointer font-semibold" style={{ color: T.warning }}>
            {shown < (a.loop_turn_count ?? a.loops) ? `First ${shown} questions with a repeat` : `Questions with a repeat (${shown})`}
          </summary>
          <p className="mt-1 tabular-nums">{a.loop_turns.map((t) => `#${t}`).join(', ')}</p>
        </details>
      )}
      <div className="grid gap-3 px-4 py-3 sm:grid-cols-2">
        <div>
          <p className="mb-1 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>Tools it uses most</p>
          {a.tool_preferences.length ? a.tool_preferences.map((t) => (
            <div key={t.tool} className="mb-1 flex items-center gap-2 text-[12px]">
              <span className="w-28 truncate font-semibold" title={t.tool}>{t.tool}</span>
              <div className="h-1.5 flex-1 rounded-full" style={{ background: T.track }}><div className="h-full rounded-full" style={{ width: `${t.share * 100}%`, background: '#F59E0B' }} /></div>
              <span className="w-12 text-right tabular-nums" style={{ color: T.muted }}>{compact(t.calls)}</span>
            </div>
          )) : <p className="text-[12px]" style={{ color: T.muted }}>No tool calls.</p>}
        </div>
        <div>
          <p className="mb-1 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>What fails</p>
          {a.failure_patterns.length ? (
            <ul className="text-[12px]">{a.failure_patterns.map((f) => (
              <li key={f.pattern} className="flex justify-between gap-2 border-t py-1" style={{ borderColor: T.line }}>
                <span className="truncate" title={f.pattern}>{f.pattern}</span><span className="font-semibold tabular-nums" style={{ color: T.danger }}>{f.count}</span>
              </li>))}</ul>
          ) : <p className="text-[12px]" style={{ color: T.success }}>No failed steps.</p>}
        </div>
      </div>
    </Box>
  );
}

function BehaviourView({ range, filters }: { range: Range; filters: Filters }) {
  const q = useQuery({ queryKey: QK.behaviour(range, filters), queryFn: () => getBehaviour(range, filters) });
  const note = useReadingNote(filters);
  if (q.isLoading) return <Loading what="agent behaviour" />;
  if (q.isError || !q.data) return <Failed message="Could not load agent behaviour." onRetry={() => q.refetch()} />;
  if (!q.data.agents.length) return <Box title="Agents">{note ? <StillReading note={note} /> : <Empty title="No agent activity in this range">Behaviour is read from the steps of each question (tool calls).</Empty>}</Box>;
  return <div className="grid gap-3 xl:grid-cols-2" data-obs-behaviour>{q.data.agents.map((a) => <AgentCard key={a.id} a={a} />)}</div>;
}

export function AgentsTab({ range, filters, initial }: { range: Range; filters: Filters; initial?: View }) {
  const [view, setView] = useUrlState<View>('view', initial ?? 'behaviour', VIEW_KEYS, 'replace');
  return (
    <div className="flex flex-col gap-3" data-obs-agents={view}>
      <div className="flex items-center gap-2"><Segmented label="Agents view" value={view} options={VIEWS} onChange={(v) => setView(v)} /></div>
      {view === 'graph' ? <GraphTab range={range} filters={filters} /> : <BehaviourView range={range} filters={filters} />}
    </div>
  );
}
