'use client';

/** Agent graph: which AI agents run here, on which PCs, for whom, what they call (models, tools by kind, MCP servers,
 *  sub-agents), how much, how often it fails and where the risk is. Five columns read left to right (PC and people ->
 *  AI app -> sub-agents -> models and tool groups -> MCP servers and single tools) sized to the box's width, so it fits
 *  1280 px without scrolling sideways; every band shows its top N and one "N more" node. Line width = calls; colour =
 *  risk (shell, MCP that can run commands, web, rule hits) or failure rate. A node opens a side panel (what it is,
 *  calls, failures, the sessions that used it). Self-contained: give it the range and filters, place it anywhere. */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Bot, Cpu, FileSearch, Globe, Monitor, MoreHorizontal, Network, Pencil, Plug, Search, ShieldAlert, Terminal,
  Wrench, X, type LucideIcon } from 'lucide-react';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { useUrlState } from '@/lib/interactive/nav';
import { QK, getGraph, type Filters, type Range } from './_api';
import { GROUPS, buildView, failRate, failTier, matches, mcpOf, neighbours, serverLabel, type Group, type MapGraph,
  type Named, type Risk, type VEdge, type View, type VKind, type VNode } from './_graph_model';
import { StillReading, useReadingNote } from './_reading';
import { Box, DENSE, Empty, Failed, ItemLinks, Loading, Segmented, TD, TH, compact, input, pct } from './_ui';

const NODE_H = 42;
const PITCH = 50;
const BAND_HEAD = 22;
const BAND_GAP = 14;
const GAP = 28;
const MIN_COL = 140;

const KIND: Record<VKind, { icon: LucideIcon; c: string; bg: string; word: string }> = {
  host: { icon: Monitor, c: '#0F766E', bg: '#ECFDF5', word: 'PC' },
  app: { icon: Bot, c: '#6D28D9', bg: '#F3EEFF', word: 'AI app' },
  subagent: { icon: Network, c: '#7C3AED', bg: '#F5F3FF', word: 'Sub-agent' },
  model: { icon: Cpu, c: '#005B96', bg: '#EFF5FA', word: 'Model' },
  group: { icon: Wrench, c: '#334155', bg: '#F1F5F9', word: 'Tool group' },
  server: { icon: Plug, c: '#0E7490', bg: '#ECFEFF', word: 'MCP server' },
  tool: { icon: Wrench, c: '#334155', bg: '#F8FAFC', word: 'Tool' },
  more: { icon: MoreHorizontal, c: '#64748B', bg: '#F1F5F9', word: 'More' },
};
const GROUP_ICON: Record<Group, LucideIcon> = { shell: Terminal, edit: Pencil, read: FileSearch, web: Globe, mcp: Plug, agent: Network, other: Wrench };
const TIER: Record<Risk, { c: string; ink: string; bg: string }> = {
  high: { c: '#DC2626', ink: '#B91C1C', bg: '#FEF2F2' }, medium: { c: '#F59E0B', ink: '#92400E', bg: '#FFFBEB' },
  low: { c: '#CBD5E1', ink: T.muted, bg: '#F8FAFC' },
};
type Mode = 'risk' | 'fail';
const MODES = [{ value: 'risk', label: 'Risk' }, { value: 'fail', label: 'Failures' }] as const;
const SHOWS = [{ value: 'graph', label: 'Graph' }, { value: 'table', label: 'Table' }] as const;

const iconOf = (v: VNode) => (v.group && (v.kind === 'group' || v.kind === 'tool') ? GROUP_ICON[v.group] : KIND[v.kind].icon);
const tierOf = (v: VNode, mode: Mode): Risk => (mode === 'risk' ? v.risk : failTier(failRate(v)));
const plural = (n: number, w: string, many = `${w}s`) => `${compact(n)} ${n === 1 ? w : many}`;
/** The node's risk in one or two words, for its badge (the panel says why in full). */
function riskTag(v: VNode): string | null {
  if (v.risk === 'low') return null;
  if (v.ruleHits) return plural(v.ruleHits, 'rule hit');
  if (v.group === 'shell' || v.riskWhy.some((w) => w.includes('run commands'))) return 'runs commands';
  if (v.group === 'web') return 'internet';
  return 'MCP add-on';
}
const sub = (v: VNode) => (v.kind === 'app' ? `${plural(v.calls, 'turn')} · ${plural(v.sessions, 'session')}`
  : v.kind === 'host' ? (v.people?.length ? `${v.people.slice(0, 2).join(', ')}${v.people.length > 2 ? ` +${v.people.length - 2}` : ''}` : plural(v.members.length, 'app'))
    : `${plural(v.calls, 'call')}${v.errors ? ` · ${pct(failRate(v), 0)} failed` : ''}`);

// ─── node ─────────────────────────────────────────────────────────────────────

type NodeData = { v: VNode; w: number; dim: boolean; sel: boolean; mode: Mode; onOpen: (id: string) => void };
const HIDDEN = '!h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent';

function GNode({ data }: NodeProps<Node<NodeData>>) {
  const { v, w, dim, sel, mode, onOpen } = data;
  const k = KIND[v.kind];
  const Icon = iconOf(v);
  const tier = tierOf(v, mode);
  const tag = mode === 'risk' ? riskTag(v) : v.errors ? `${pct(failRate(v), 0)} failed` : null;
  return (
    <div role="button" tabIndex={0} aria-label={`${k.word} ${v.full}: ${sub(v)}${tag ? `, ${tag}` : ''}. Open details`}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen(v.id); } }}
      className={`flex cursor-pointer items-center gap-1.5 rounded-lg border bg-white px-1.5 shadow-sm transition-opacity ${focusRing}`}
      style={{ width: w, height: NODE_H, opacity: dim ? 0.3 : 1, borderColor: sel ? T.base : tier === 'low' ? T.border : TIER[tier].c,
        boxShadow: sel ? `0 0 0 2px ${T.base}33` : undefined, borderStyle: v.kind === 'more' ? 'dashed' : 'solid' }}
      title={v.full} data-graph-node={v.id}>
      <Handle type="target" position={Position.Left} isConnectable={false} className={HIDDEN} />
      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md" style={{ background: k.bg, color: k.c }}><Icon size={13} aria-hidden /></span>
      <div className="min-w-0 flex-1 leading-tight">
        <p className="truncate text-[11.5px] font-bold" style={{ color: T.text }}>{v.kind === 'more' ? `+ ${v.label}` : v.label}</p>
        <p className="flex min-w-0 items-center gap-1 text-[10.5px]" style={{ color: T.muted }}>
          <span className="truncate">{v.kind === 'more' ? `${plural(v.calls, 'call')} · show all` : sub(v)}</span>
        </p>
      </div>
      {tag && tier !== 'low' && v.kind !== 'more' && (
        <span className="flex shrink-0 items-center" style={{ color: TIER[tier].ink }} title={tag}><ShieldAlert size={13} aria-hidden /></span>
      )}
      <Handle type="source" position={Position.Right} isConnectable={false} className={HIDDEN} />
    </div>
  );
}
function BandLabel({ data }: NodeProps<Node<{ text: string; w: number }>>) {
  return <p className="text-[10.5px] font-semibold uppercase tracking-[.05em]" style={{ width: data.w, color: T.faint }}>{data.text}</p>;
}
const NODE_TYPES = { g: GNode, band: BandLabel };

// ─── layout ───────────────────────────────────────────────────────────────────

function place(view: View, width: number) {
  const n = view.columns.length;
  const colW = Math.max(MIN_COL, Math.floor((width - GAP * (n - 1)) / n));
  const heights = view.columns.map((c) => c.bands.reduce((h, b, i) => h + (i ? BAND_GAP : 0) + (c.bands.length > 1 && b.title ? BAND_HEAD : 0) + b.nodes.length * PITCH - (PITCH - NODE_H), 0));
  const H = Math.max(160, ...heights);
  const pos = new Map<string, { x: number; y: number }>();
  const labels: { id: string; x: number; y: number; text: string }[] = [];
  view.columns.forEach((c, ci) => {
    const x = ci * (colW + GAP);
    let y = Math.round((H - heights[ci]) / 2);
    c.bands.forEach((b, bi) => {
      if (bi) y += BAND_GAP;
      if (c.bands.length > 1 && b.title) { labels.push({ id: `band:${b.key}`, x, y, text: b.title }); y += BAND_HEAD; }
      for (const node of b.nodes) { pos.set(node.id, { x, y }); y += PITCH; }
      y -= PITCH - NODE_H;
    });
  });
  return { colW, H, pos, labels };
}

// ─── the graph ────────────────────────────────────────────────────────────────

export function AgentGraph({ range, filters }: { range: Range; filters: Filters }) {
  const q = useQuery({ queryKey: QK.graph(range, filters), queryFn: () => getGraph(range, filters) as Promise<MapGraph> });
  const note = useReadingNote(filters);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [expanded, setExpanded] = useState<Set<Group>>(new Set());
  const [mode, setMode] = useState<Mode>('risk');
  const [show, setShow] = useState<'graph' | 'table'>('graph');
  const [search, setSearch] = useState('');
  const [hover, setHover] = useState<string | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [width, setWidth] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const g = q.data as MapGraph | undefined;
  const view = useMemo(() => (g ? buildView(g, open, expanded) : null), [g, open, expanded]);

  useEffect(() => {
    const el = box.current;
    if (!el) return undefined;
    const measure = () => setWidth(el.clientWidth);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    window.addEventListener('resize', measure);
    return () => { ro.disconnect(); window.removeEventListener('resize', measure); };
  }, [view, show]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setSel(null); };
    window.addEventListener('keydown', esc);
    return () => window.removeEventListener('keydown', esc);
  }, []);
  useEffect(() => { if (sel && view && !view.all.has(sel) && !view.nodes.has(sel)) setSel(null); }, [sel, view]);

  if (q.isLoading) return <Box title="Agent graph"><Loading what="the agent graph" /></Box>;
  if (q.isError || !g || !view) return <Failed message="Could not load the agent graph." onRetry={() => q.refetch()} />;
  if (!g.nodes.length) {
    return (
      <Box title="Agent graph" sub="Which AI agents run here, on which PCs, and what they call.">
        {note ? <StillReading note={note} /> : (
          <Empty title="No AI agent activity in this range">
            The graph is drawn from the steps AI apps record: each model call, tool call and sub-agent. Nothing was recorded
            {filters.host_id || filters.source_id ? ' for this PC or app' : ''} in this range. Pick a longer range, or check that the
            PC&apos;s apps are being read under Sources. Apps that only send metrics or logs show in Insights, not here.
          </Empty>)}
      </Box>
    );
  }

  const openNode = (id: string) => {
    const v = view.nodes.get(id) ?? view.all.get(id);
    if (v?.kind === 'more' && v.band) { setOpen(new Set(Array.from(open).concat(v.band))); return; }
    setSel(id === sel ? null : id);
  };
  const focusId = hover ?? sel;
  const near = focusId && view.nodes.has(focusId) ? neighbours(view, focusId) : null;
  const term = search.trim();
  const hits = term ? new Set(Array.from(view.nodes.values()).filter((v) => matches(v, term)).map((v) => v.id)) : null;
  const selected = sel ? view.nodes.get(sel) ?? view.all.get(sel) ?? null : null;
  const t = view.totals;
  const summary = [plural(t.hosts, 'PC'), t.people ? plural(t.people, 'person', 'people') : null, plural(t.apps, 'AI app'),
    t.subagents ? plural(t.subagents, 'sub-agent') : null, plural(t.models, 'model'), plural(t.tools, 'tool'),
    t.servers ? plural(t.servers, 'MCP server') : null].filter(Boolean).join(' · ');
  const risky = Array.from(view.all.values()).filter((v) => v.risk !== 'low' && (v.kind === 'group' || v.kind === 'server' || v.kind === 'app'))
    .sort((a, b) => (a.risk === b.risk ? b.calls - a.calls : a.risk === 'high' ? -1 : 1)).slice(0, 5);

  return (
    <Box title="Agent graph" sub={`${summary} · ${plural(t.calls, 'call')}${t.errors ? `, ${pct(t.errors / Math.max(1, t.calls), 1)} failed` : ''}`} data-obs-graph="">
      <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2" style={{ borderColor: T.line }}>
        <label className="relative">
          <span className="sr-only">Search the graph</span>
          <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
          <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search apps, tools, models, people"
            className={`${input} w-[260px] pl-7`} style={{ borderColor: T.border }} data-graph-search />
        </label>
        {hits && <span className="text-[12px]" style={{ color: hits.size ? T.muted : T.danger }}>{hits.size ? plural(hits.size, 'match', 'matches') : 'No match'}</span>}
        <span className="ml-auto flex items-center gap-1.5 text-[12px]" style={{ color: T.muted }}>Colour lines by
          <Segmented value={mode} options={MODES} onChange={(m) => setMode(m)} label="Colour lines by" /></span>
        <Segmented value={show} options={SHOWS} onChange={(s) => setShow(s)} label="Show as" />
      </div>
      {risky.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-b px-3 py-2 text-[12px]" style={{ borderColor: T.line }} data-graph-risks>
          <span className="font-semibold" style={{ color: T.ink2 }}>Where the risk is</span>
          {risky.map((v) => {
            const Icon = iconOf(v);
            return (
              <button key={v.id} type="button" onClick={() => setSel(v.id)} className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${focusRing}`}
                style={{ borderColor: TIER[v.risk].c, background: TIER[v.risk].bg, color: TIER[v.risk].ink }} title={v.riskWhy.join('; ')}>
                <Icon size={12} aria-hidden /><span className="font-semibold">{v.kind === 'app' ? v.full : v.label}</span>
                <span>· {v.kind === 'app' ? riskTag(v) : `${plural(v.calls, 'call')}${v.kind === 'server' && v.risk === 'high' ? ', runs commands' : ''}`}</span>
              </button>
            );
          })}
        </div>
      )}
      <div className="relative">
        {show === 'graph' ? (
          <div className="px-3 pb-2 pt-1">
            <div ref={box} className="w-full">
              {width > 0 && <Canvas view={view} width={width} mode={mode} focus={focusId} near={near} hits={hits} sel={sel} open={open}
                onOpen={openNode} onHover={setHover} onFewer={(keys) => setOpen(new Set(Array.from(open).filter((k) => !keys.includes(k))))} />}
            </div>
            <Legend mode={mode} />
          </div>
        ) : <NodeTable view={view} term={term} mode={mode} onOpen={(id) => setSel(id)} />}
        {selected && <Panel v={selected} view={view} g={g} expanded={expanded} onClose={() => setSel(null)} onOpen={openNode}
          onExpand={(grp) => setExpanded(new Set(expanded.has(grp) ? Array.from(expanded).filter((x) => x !== grp) : Array.from(expanded).concat(grp)))} />}
      </div>
    </Box>
  );
}

const handlesOf = (w: number) => [{ type: 'target' as const, position: Position.Left, x: 0, y: NODE_H / 2, width: 1, height: 1 },
  { type: 'source' as const, position: Position.Right, x: w - 1, y: NODE_H / 2, width: 1, height: 1 }];

function Canvas({ view, width, mode, focus, near, hits, sel, open, onOpen, onHover, onFewer }: {
  view: View; width: number; mode: Mode; focus: string | null; near: Set<string> | null; hits: Set<string> | null; sel: string | null; open: Set<string>;
  onOpen: (id: string) => void; onHover: (id: string | null) => void; onFewer: (bands: string[]) => void;
}) {
  const { colW, H, pos, labels } = place(view, width);
  const max = Math.max(1, ...view.edges.map((e) => e.count));
  const nodes: Node[] = [
    // size and handles given: this layout knows them, so React Flow draws nodes and lines without measuring the DOM first
    ...Array.from(view.nodes.values()).map((v) => ({ id: v.id, type: 'g', position: pos.get(v.id) ?? { x: 0, y: 0 }, measured: { width: colW, height: NODE_H },
      width: colW, height: NODE_H, handles: handlesOf(colW), draggable: false, selectable: false,
      data: { v, w: colW, mode, sel: v.id === sel, dim: (near ? !near.has(v.id) : false) || (hits ? !hits.has(v.id) : false), onOpen } satisfies NodeData })),
    ...labels.map((l) => ({ id: l.id, type: 'band', position: { x: l.x, y: l.y }, measured: { width: colW, height: 16 }, draggable: false, selectable: false, focusable: false, data: { text: l.text, w: colW } })),
  ];
  const edges: Edge[] = view.edges.map((e: VEdge) => {
    const tier = mode === 'risk' ? e.risk : failTier(failRate(e));
    const lit = !!near && (e.source === focus || e.target === focus);
    const faded = (near && !lit) || (hits && !(hits.has(e.source) || hits.has(e.target)));
    return {
      id: e.id, source: e.source, target: e.target, type: 'default', focusable: false, selectable: false,
      style: { stroke: TIER[tier].c, strokeWidth: 1.25 + 7 * Math.sqrt(e.count / max), opacity: faded ? 0.08 : lit ? 0.95 : 0.55 },
      label: lit ? `${compact(e.count)}${e.errors ? ` · ${compact(e.errors)} failed` : ''}` : undefined,
      labelStyle: { fontSize: 10.5, fontWeight: 600, fill: e.errors ? T.danger : T.ink2 }, labelBgPadding: [4, 2] as [number, number],
      labelBgBorderRadius: 4, labelBgStyle: { fill: '#fff', fillOpacity: 0.92 },
    };
  });
  const n = view.columns.length;
  return (
    <div>
      <div className="relative mb-1 h-[20px]">
        {view.columns.map((c, i) => {
          const openHere = c.bands.map((b) => b.key).filter((k) => open.has(k));
          return (
            <p key={c.key} className="absolute flex items-baseline gap-2 text-[11.5px] font-bold" style={{ left: i * (colW + GAP), width: colW, color: T.ink2 }}>
              <span className="truncate">{c.title}</span>
              {openHere.length > 0 && <button type="button" onClick={() => onFewer(openHere)} className="text-[10.5px] font-semibold hover:underline" style={{ color: T.base }}>top only</button>}
            </p>
          );
        })}
      </div>
      <div style={{ width: Math.min(width, n * colW + (n - 1) * GAP), height: H + 4 }} onMouseLeave={() => onHover(null)}>
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} defaultViewport={{ x: 0, y: 2, zoom: 1 }} minZoom={1} maxZoom={1}
          panOnDrag={false} zoomOnScroll={false} zoomOnPinch={false} zoomOnDoubleClick={false} panOnScroll={false} preventScrolling={false}
          nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} proOptions={{ hideAttribution: true }}
          onNodeClick={(_, node) => node.type === 'g' && onOpen(node.id)}
          onNodeMouseEnter={(_, node) => node.type === 'g' && onHover(node.id)} onNodeMouseLeave={() => onHover(null)} />
      </div>
    </div>
  );
}

function Legend({ mode }: { mode: Mode }) {
  const items: [Risk, string][] = mode === 'risk'
    ? [['high', 'High: runs commands, or a rule hit'], ['medium', 'Watch: internet, MCP add-ons'], ['low', 'Other calls']]
    : [['high', '10 % or more failed'], ['medium', 'Some failed'], ['low', 'None failed']];
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px]" style={{ color: T.muted }} data-graph-legend>
      <span>Line width = calls</span>
      {items.map(([k, label]) => (
        <span key={k} className="inline-flex items-center gap-1.5"><span className="inline-block h-[3px] w-5 rounded" style={{ background: TIER[k].c }} />{label}</span>
      ))}
      <span>Hover a box to follow its lines; click it for details.</span>
    </div>
  );
}

// ─── table view (the same nodes, for reading and keyboard) ────────────────────

function NodeTable({ view, term, mode, onOpen }: { view: View; term: string; mode: Mode; onOpen: (id: string) => void }) {
  const rank = { high: 0, medium: 1, low: 2 };
  const rows = Array.from(view.all.values()).filter((v) => v.kind !== 'more' && matches(v, term))
    .sort((a, b) => (mode === 'risk' ? rank[a.risk] - rank[b.risk] : failRate(b) - failRate(a)) || b.calls - a.calls).slice(0, 300);
  return (
    <div className="max-h-[620px] overflow-auto" data-graph-table>
      <table className={`w-full ${DENSE}`}>
        <thead className="sticky top-0 bg-white"><tr><th className={TH}>Name</th><th className={TH}>Kind</th><th className={`${TH} text-right`}>Calls</th>
          <th className={`${TH} text-right`}>Failed</th><th className={`${TH} text-right`}>Sessions</th><th className={TH}>Risk</th></tr></thead>
        <tbody>{rows.map((v) => (
          <tr key={v.id} className="border-t" style={{ borderColor: T.line }}>
            <td className={`${TD} max-w-[320px]`}><button type="button" onClick={() => onOpen(v.id)} className={`truncate text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }} title={v.full}>{v.kind === 'app' ? v.full : v.label}</button></td>
            <td className={TD}>{v.kind === 'group' || v.kind === 'tool' ? `${KIND[v.kind].word} · ${GROUPS.find((x) => x.key === v.group)?.label ?? ''}` : KIND[v.kind].word}</td>
            <td className={`${TD} text-right tabular-nums`}>{compact(v.calls)}</td>
            <td className={`${TD} text-right tabular-nums`} style={{ color: v.errors ? T.danger : undefined }}>{v.errors ? `${compact(v.errors)} (${pct(failRate(v), 0)})` : '0'}</td>
            <td className={`${TD} text-right tabular-nums`}>{compact(v.sessions)}</td>
            <td className={TD} style={{ color: TIER[v.risk].ink }}>{v.risk === 'low' ? '—' : v.riskWhy.join('; ')}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

// ─── side panel ───────────────────────────────────────────────────────────────

const WHAT: Record<VKind, string> = {
  host: 'A PC (or the AI gateway) where these AI apps ran, and the people whose sessions they were.',
  app: 'An AI app or agent: a program on the PC that talks to models and runs tools for a person.',
  subagent: 'A sub-agent: a helper the app started to do part of a task, with its own model calls and tools.',
  model: 'A model the apps and sub-agents called.',
  group: '',
  server: 'An MCP server: an add-on that gives the AI extra tools. It runs with the person\'s rights on the PC.',
  tool: 'One tool the AI called.',
  more: 'The smaller items of this column, folded into one box.',
};

function Panel({ v, view, g, expanded, onClose, onOpen, onExpand }: {
  v: VNode; view: View; g: MapGraph; expanded: Set<Group>; onClose: () => void; onOpen: (id: string) => void; onExpand: (g: Group) => void;
}) {
  const [, setSrc] = useUrlState<string>('source', '', undefined, 'replace');
  const [, setHost] = useUrlState<string>('host', '', undefined, 'replace');
  const k = KIND[v.kind];
  const Icon = iconOf(v);
  const what = v.kind === 'group' ? GROUPS.find((x) => x.key === v.group)?.what ?? '' : WHAT[v.kind];
  const incoming = view.edges.filter((e) => e.target === v.id).sort((a, b) => b.count - a.count);
  const outgoing = view.edges.filter((e) => e.source === v.id).sort((a, b) => b.count - a.count);
  const label = (id: string) => {
    const n = view.nodes.get(id);
    return !n ? id : n.kind === 'app' ? n.full : n.label;
  };
  const atLeast = v.members.length > 1 && v.kind !== 'host' ? '≥ ' : '';   // a group's sessions: its busiest tool's (a lower bound)
  const apps = g.nodes.filter((n) => n.kind === 'agent');
  const appIds = v.kind === 'app' ? [v.id] : v.kind === 'host' ? v.members.map((m) => m.id) : apps.map((a) => a.id);
  const fromApps = (key: 'web' | 'commands' | 'mcp'): Named[] => {
    const acc = new Map<string, number>();
    for (const a of apps) if (appIds.includes(a.id)) for (const x of a[key] ?? []) acc.set(x.name, (acc.get(x.name) ?? 0) + x.count);
    return Array.from(acc).map(([name, count]) => ({ name, count })).sort((a, b) => b.count - a.count).slice(0, 10);
  };
  const recent = Array.from(new Set(v.members.flatMap((m) => m.recent_sessions ?? [])))
    .map((id) => ({ id, s: g.sessions?.[String(id)] })).filter((x) => x.s)
    .sort((a, b) => (b.s?.last_at ?? '').localeCompare(a.s?.last_at ?? '')).slice(0, 6);
  const members = v.kind === 'group' || v.kind === 'server' || v.kind === 'host' || v.kind === 'more'
    ? [...v.members].sort((a, b) => b.calls - a.calls).slice(0, 14) : [];
  const memberMax = Math.max(1, ...members.map((m) => m.calls));
  const app = v.kind === 'app' ? v.members[0] : null;

  return (
    <aside className="absolute inset-y-0 right-0 z-10 flex w-[360px] max-w-full flex-col border-l bg-white shadow-xl" style={{ borderColor: T.border }}
      aria-label={`${k.word} ${v.full}`} data-graph-panel>
      <header className="flex items-start gap-2 border-b px-3 py-2.5" style={{ borderColor: T.border, background: T.soft }}>
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md" style={{ background: k.bg, color: k.c }}><Icon size={16} aria-hidden /></span>
        <div className="min-w-0 flex-1">
          <p className="text-[11px] font-semibold uppercase tracking-[.05em]" style={{ color: T.muted }}>{v.kind === 'group' ? 'Tool group' : k.word}</p>
          <h3 className="break-words text-[14px] font-bold" style={{ color: T.text }}>{v.label}</h3>
          {v.full !== v.label && <p className="break-all text-[11px]" style={{ color: T.muted }}>{v.full}</p>}
        </div>
        <button type="button" onClick={onClose} className={`rounded p-1 ${focusRing}`} aria-label="Close details" style={{ color: T.muted }}><X size={16} /></button>
      </header>
      <div className="flex-1 space-y-3 overflow-y-auto px-3 py-3 text-[12.5px]">
        {what && <p style={{ color: T.ink2 }}>{what}</p>}
        {app && <ItemLinks aiItemRef={app.ai_item_ref} hostId={app.host_asset_id} hostName={app.host_name} />}
        <div className="grid grid-cols-4 gap-1.5">
          {[[v.kind === 'app' ? 'Turns' : 'Calls', compact(v.calls)], ['Failed', v.errors ? `${compact(v.errors)} · ${pct(failRate(v), 0)}` : '0'],
            ['Sessions', `${atLeast}${compact(v.sessions)}`], ['Rule hits', compact(v.ruleHits)]].map(([a, b]) => (
            <div key={a} className="rounded-lg border px-2 py-1.5" style={{ borderColor: T.border }}>
              <p className="text-[10px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{a}</p>
              <p className="text-[13.5px] font-bold tabular-nums" style={{ color: a === 'Failed' && v.errors ? T.danger : a === 'Rule hits' && v.ruleHits ? T.danger : T.text }}>{b}</p>
            </div>
          ))}
        </div>
        {v.risk !== 'low' && (
          <div className="flex gap-2 rounded-lg border px-2.5 py-2" style={{ borderColor: TIER[v.risk].c, background: TIER[v.risk].bg, color: TIER[v.risk].ink }}>
            <ShieldAlert size={15} className="mt-0.5 shrink-0" aria-hidden />
            <p><b>{v.risk === 'high' ? 'High risk' : 'Worth watching'}:</b> {v.riskWhy.join('; ')}.</p>
          </div>
        )}
        {v.people && v.people.length > 0 && <Section title="People">{v.people.join(', ')}</Section>}
        {(v.kind === 'app' || v.kind === 'host') && (
          <div className="flex flex-wrap gap-2">
            {v.kind === 'app' && v.sourceId != null && <button type="button" className="text-[12px] font-semibold hover:underline" style={{ color: T.base }}
              onClick={() => { setSrc(String(v.sourceId)); onClose(); }}>Show only this app</button>}
            {v.kind === 'host' && v.hostId != null && <button type="button" className="text-[12px] font-semibold hover:underline" style={{ color: T.base }}
              onClick={() => { setHost(String(v.hostId)); onClose(); }}>Show only this PC</button>}
          </div>
        )}
        {v.kind === 'group' && v.group && (
          <button type="button" onClick={() => onExpand(v.group!)} className={`rounded-md border px-2.5 py-1 text-[12px] font-semibold ${focusRing}`}
            style={{ borderColor: T.border, color: T.base }}>{expanded.has(v.group) ? 'Hide its single tools in the graph' : 'Show each tool in the graph'}</button>
        )}
        {members.length > 0 && (
          <Section title={v.kind === 'host' ? 'AI apps on it' : v.kind === 'more' ? 'Folded here' : 'Tools'}>
            <ul className="space-y-1">{members.map((m) => (
              <li key={m.id} className="text-[12px]">
                <div className="flex justify-between gap-2"><span className="truncate" title={m.label}>{toolWords(m.label)}</span>
                  <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>{compact(m.calls)}{m.errors ? <span style={{ color: T.danger }}> · {compact(m.errors)} failed</span> : null}</span></div>
                <div className="mt-0.5 h-1 rounded-full" style={{ background: T.track }}><div className="h-full rounded-full" style={{ width: `${(m.calls / memberMax) * 100}%`, background: KIND[v.kind === 'host' ? 'app' : 'tool'].c }} /></div>
              </li>))}</ul>
            {v.members.length > members.length && <p className="mt-1 text-[11.5px]" style={{ color: T.muted }}>and {v.members.length - members.length} more</p>}
          </Section>
        )}
        {(v.group === 'shell' || v.kind === 'app' || v.kind === 'host') && <Counts title="Programs run in the shell" rows={fromApps('commands')} />}
        {(v.group === 'web' || v.kind === 'app' || v.kind === 'host') && <Counts title="Web hosts reached" rows={fromApps('web')} />}
        {incoming.length > 0 && v.kind !== 'app' && <EdgeList title="Called by" edges={incoming} end="source" label={label} onOpen={onOpen} />}
        {outgoing.length > 0 && <EdgeList title="Calls" edges={outgoing} end="target" label={label} onOpen={onOpen} />}
        <Section title="Sessions that used it">
          {recent.length ? (
            <ul className="space-y-1">{recent.map(({ id, s }) => (
              <li key={id}><Link href={`/ai/observability/sessions/${id}`} className="block rounded px-1 py-0.5 hover:bg-[#F6F7FB]" data-graph-session>
                <span className="block truncate font-semibold" style={{ color: T.base }}>{s?.title || `Session ${id}`}</span>
                <span className="text-[11px]" style={{ color: T.muted }}>{[s?.user_name, utc(s?.last_at)?.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }), s ? plural(s.turns, 'turn') : null].filter(Boolean).join(' · ')}</span>
              </Link></li>))}</ul>
          ) : <p style={{ color: T.muted }}>No sessions listed for it in this range.</p>}
          {v.kind === 'app' && v.sourceId != null && <Link href={`/ai/observability?tab=sessions&source=${v.sourceId}`} className="mt-1 inline-block text-[12px] font-semibold hover:underline" style={{ color: T.base }}>All sessions of this app</Link>}
          {v.kind === 'host' && v.hostId != null && <Link href={`/ai/observability?tab=sessions&host=${v.hostId}`} className="mt-1 inline-block text-[12px] font-semibold hover:underline" style={{ color: T.base }}>All sessions on this PC</Link>}
        </Section>
      </div>
    </aside>
  );
}

const toolWords = (raw: string) => {
  const m = mcpOf(raw);
  return m ? `${m.tool} (${serverLabel(m.server)})` : raw;
};
function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section><p className="mb-1 text-[11px] font-semibold uppercase tracking-[.05em]" style={{ color: T.muted }}>{title}</p><div style={{ color: T.ink2 }}>{children}</div></section>;
}
function Counts({ title, rows }: { title: string; rows: Named[] }) {
  if (!rows.length) return null;
  return (
    <Section title={title}>
      <ul className="flex flex-wrap gap-1">{rows.map((r) => (
        <li key={r.name} className="rounded border px-1.5 py-0.5 text-[11.5px]" style={{ borderColor: T.border }}>{r.name} <span style={{ color: T.muted }}>{compact(r.count)}</span></li>))}</ul>
    </Section>
  );
}
function EdgeList({ title, edges, end, label, onOpen }: { title: string; edges: VEdge[]; end: 'source' | 'target'; label: (id: string) => string; onOpen: (id: string) => void }) {
  return (
    <Section title={title}>
      <ul className="space-y-0.5">{edges.slice(0, 8).map((e) => (
        <li key={e.id} className="flex justify-between gap-2 text-[12px]">
          <button type="button" onClick={() => onOpen(e[end])} className={`truncate text-left hover:underline ${focusRing}`} style={{ color: T.base }}>{label(e[end])}</button>
          <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>{compact(e.count)}{e.errors ? <span style={{ color: T.danger }}> · {compact(e.errors)} failed</span> : null}</span>
        </li>))}</ul>
      {edges.length > 8 && <p className="text-[11.5px]" style={{ color: T.muted }}>and {edges.length - 8} more</p>}
    </Section>
  );
}
