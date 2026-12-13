'use client';

/** Agent graph: agents (and the gateway's keys) on the left, the sub-agents they invoke, then the models and tools
 *  they call, with call counts and failures on the edges. Agent behaviour: per agent, its tool preferences, loops
 *  (the same tool three times in a row) and its failure patterns. */
import { useMemo } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Bot, Cpu, Network, Wrench, type LucideIcon } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { QK, getBehaviour, getGraph, type Filters, type Graph, type GraphNode, type Range } from './_api';
import { StillReading, useReadingNote } from './_reading';
import { Box, DENSE, Empty, Failed, ItemLinks, Loading, TD, TH, compact, pct } from './_ui';

const COLUMN = { agent: 0, subagent: 1, model: 2, tool: 2 } as const;
const STYLE: Record<GraphNode['kind'], { icon: LucideIcon; c: string; bg: string; label: string }> = {
  agent: { icon: Bot, c: '#6D28D9', bg: '#F3EEFF', label: 'Agent' }, subagent: { icon: Network, c: '#7C3AED', bg: '#F5F3FF', label: 'Sub-agent' },
  model: { icon: Cpu, c: '#005B96', bg: '#EFF5FA', label: 'Model' }, tool: { icon: Wrench, c: '#B45309', bg: '#FFFBEB', label: 'Tool' },
};
const HIDDEN = '!h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent';

type NodeData = { n: GraphNode };
function GNode({ data }: NodeProps<Node<NodeData>>) {
  const n = data.n;
  const s = STYLE[n.kind];
  const Icon = s.icon;
  return (
    <div className="flex w-[210px] items-center gap-2 rounded-lg border bg-white px-2.5 py-1.5 shadow-sm" style={{ borderColor: n.errors ? '#FECACA' : T.border }}>
      <Handle type="target" position={Position.Left} isConnectable={false} className={HIDDEN} />
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md" style={{ background: s.bg, color: s.c }}><Icon size={15} aria-hidden /></span>
      <div className="min-w-0">
        <p className="truncate text-[12px] font-bold" style={{ color: T.text }} title={n.label}>{n.label}</p>
        <p className="text-[10.5px]" style={{ color: n.errors ? T.danger : T.muted }}>{s.label} · {compact(n.calls)} {n.kind === 'agent' ? 'turns' : 'calls'}{n.errors ? ` · ${n.errors} failed` : ''}</p>
      </div>
      <Handle type="source" position={Position.Right} isConnectable={false} className={HIDDEN} />
    </div>
  );
}
const NODE_TYPES = { g: GNode };

function layout(g: Graph): { nodes: Node<NodeData>[]; edges: Edge[] } {
  const rows = [0, 0, 0];
  const nodes = [...g.nodes].sort((a, b) => (a.kind === 'tool' ? 1 : 0) - (b.kind === 'tool' ? 1 : 0) || b.calls - a.calls).map((n) => {
    const col = COLUMN[n.kind];
    const y = rows[col]++ * 64;
    return { id: n.id, type: 'g', position: { x: col * 300, y }, data: { n }, draggable: true } as Node<NodeData>;
  });
  const max = Math.max(1, ...g.edges.map((e) => e.count));
  const edges = g.edges.map((e) => ({
    id: `${e.source}->${e.target}`, source: e.source, target: e.target, type: 'smoothstep', label: `${compact(e.count)}${e.errors ? ` · ${e.errors} failed` : ''}`,
    labelStyle: { fontSize: 10.5, fill: e.errors ? T.danger : T.ink2 }, markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
    style: { stroke: e.errors ? T.danger : '#94A3B8', strokeWidth: 1 + (e.count / max) * 3 },
  }));
  return { nodes, edges };
}

export function GraphTab({ range, filters }: { range: Range; filters: Filters }) {
  const q = useQuery({ queryKey: QK.graph(range, filters), queryFn: () => getGraph(range, filters) });
  const note = useReadingNote(filters);
  const flow = useMemo(() => (q.data ? layout(q.data) : null), [q.data]);
  if (q.isLoading) return <Loading what="the agent graph" />;
  if (q.isError || !q.data || !flow) return <Failed message="Could not load the agent graph." onRetry={() => q.refetch()} />;
  const agents = q.data.nodes.filter((n) => n.kind === 'agent' && !n.gateway);
  return (
    <div className="flex flex-col gap-3">
      <Box title="Agent graph" sub="Who called what: agents, sub-agents, models and tools. Edge width = calls; red = failures.">
        {flow.nodes.length ? (
          <div className="h-[560px]" data-obs-graph>
            <ReactFlow nodes={flow.nodes} edges={flow.edges} nodeTypes={NODE_TYPES} fitView fitViewOptions={{ padding: 0.1, maxZoom: 1.1 }}
              nodesConnectable={false} proOptions={{ hideAttribution: true }} minZoom={0.2}>
              <Background variant={BackgroundVariant.Dots} gap={20} size={1.25} />
              <Controls showInteractive={false} position="bottom-right" />
            </ReactFlow>
          </div>
        ) : note ? <StillReading note={note} /> : <Empty title="No agent activity in this range">The graph is built from traces: sources that only send metrics or logs appear in Insights.</Empty>}
      </Box>
      {agents.length > 0 && (
        <Box title="Agents in the graph">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>Agent</th><th className={TH}>AI item and host</th><th className={`${TH} text-right`}>Turns</th><th className={`${TH} text-right`}>Failed steps</th></tr></thead>
            <tbody>{agents.map((n) => (
              <tr key={n.id} className="border-t" style={{ borderColor: T.line }}>
                <td className={`${TD} font-semibold`}>{n.source_id ? <Link href={`/ai/observability?tab=sessions&source=${n.source_id}`} className="hover:underline">{n.label}</Link> : n.label}</td>
                <td className={TD}><ItemLinks aiItemRef={n.ai_item_ref} hostId={n.host_asset_id} hostName={n.host_name} /></td>
                <td className={`${TD} text-right tabular-nums`}>{compact(n.calls)}</td>
                <td className={`${TD} text-right tabular-nums`} style={{ color: n.errors ? T.danger : undefined }}>{compact(n.errors)}</td>
              </tr>))}</tbody>
          </table>
        </Box>
      )}
    </div>
  );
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
        <Box key={a.id} title={a.label} sub={`${STYLE[a.kind].label} · ${compact(a.turns)} turns · ${compact(a.model_calls)} model calls · ${compact(a.tool_calls)} tool calls`}>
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
