'use client';

// Workflow builder: canvas (React Flow) + inspector. The graph is saved as
// {nodes, edges}; an edge's label is the output it leaves from (true/false,
// approved/rejected, each/done, error, a switch case, or '' for the normal path).
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Background, Controls, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, addEdge, useEdgesState, useNodesState, useNodesInitialized, useReactFlow, useUpdateNodeInternals,
  type Connection, type Edge, type Node, type NodeProps,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  ArrowDown, ArrowLeft, ArrowRight, BookmarkPlus, CheckCircle2, Clock, Copy, Flag, FlaskConical, GitBranch, GitFork, History, KeyRound, LayoutGrid,
  CalendarClock, Download, Hourglass, Layers, Loader2, Lock, Play, Redo2, Repeat, Save, ScrollText, StickyNote, Undo2, Variable,
  Workflow as WorkflowIcon,
  ShieldCheck, Split, Trash2, UserCheck, X, Zap,
  type LucideIcon,
} from 'lucide-react';
import { useToast } from '@/components/ui';
import {
  downloadJson, workflowsApi, wfError, type ActionDef, type BusinessHours, type Catalog, type FlowDirection, type NodeType, type ParamDef, type Rule, type RuleSet, type TriggerType, type WfIssue,
  type WfGraph, type WfNode, type WfUser, type Workflow,
} from '@/lib/workflowsApi';
import { NEXT, autoLayout, outputsOf } from '@/lib/workflowLayout';
import { ACCENT, btnGhost, btnPrimary, btnRow, fieldLabel, inputCls } from '../../reports/shared';
import RunDetail from '../_components/RunDetail';
import { RunsTable } from '../_components/RunsTable';
import { BuilderGuide } from '../_components/HowItWorks';
import VersionHistory from '../_components/VersionHistory';
import { RowActionsMenu } from '../../assets/_workspace/RowActionsMenu';
import ActivityLog from '../_components/ActivityLog';


// ── node look & outputs ────────────────────────────────────────────────────

const META: Record<NodeType, { icon: LucideIcon; color: string; title: string; hint: string }> = {
  trigger: { icon: Zap, color: '#7c3aed', title: 'Trigger', hint: 'What starts the workflow' },
  action: { icon: Play, color: '#2563eb', title: 'Action', hint: 'Do something in CAIVA' },
  condition: { icon: GitBranch, color: '#d97706', title: 'Condition', hint: 'If / else' },
  switch: { icon: Split, color: '#d97706', title: 'Switch', hint: 'Branch on a value' },
  wait: { icon: Clock, color: '#0891b2', title: 'Wait', hint: 'Pause for a while' },
  approval: { icon: UserCheck, color: '#db2777', title: 'Approval', hint: 'Ask a person to decide' },
  for_each: { icon: Repeat, color: '#059669', title: 'For each', hint: 'Repeat for every item in a list' },
  end: { icon: Flag, color: '#64748b', title: 'End', hint: 'Finish the run' },
  parallel: { icon: Layers, color: '#0d9488', title: 'Parallel', hint: 'Do several things at the same time, then continue' },
  wait_until: { icon: Hourglass, color: '#0891b2', title: 'Wait until', hint: 'Wait until something becomes true (e.g. ticket closed)' },
  subflow: { icon: WorkflowIcon, color: '#4f46e5', title: 'Run workflow', hint: 'Run another workflow and use its results' },
  set_vars: { icon: Variable, color: '#9333ea', title: 'Set variables', hint: 'Compute values: dates, counts, text' },
  business_hours: { icon: CalendarClock, color: '#0891b2', title: 'Business hours', hint: 'Pause until business hours if outside them' },
  note: { icon: StickyNote, color: '#ca8a04', title: 'Note', hint: 'A comment on the canvas for your team (never runs)' },
};
const ADDABLE: NodeType[] = ['action', 'condition', 'switch', 'wait', 'wait_until', 'business_hours', 'approval', 'parallel',
  'for_each', 'subflow', 'set_vars', 'end', 'note'];
// lookups 'Wait until' may poll (read-only, mirrors engine.CHECK_ACTIONS)
const CHECK_ACTIONS = ['helpdesk.lookup_ticket', 'helpdesk.find_open_ticket', 'vulnerability.lookup', 'vulnerability.linked_ticket',
  'vulnerability.search', 'asset.lookup', 'asset.find', 'asset.search'];
const TIMEZONES: string[] = (() => {
  try { return (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf('timeZone'); } catch { return []; }
})();
const DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

type StepData = { node: WfNode; summary: string; invalid: boolean; dir: FlowDirection; issues?: string[] };

function StepNode({ data, selected }: NodeProps<Node<StepData>>) {
  const n = data.node;
  const m = META[n.type];
  const outs = outputsOf(n);
  const lr = data.dir === 'LR';
  if (n.type === 'note') {
    return (
      <div className="w-[220px] rounded-md p-2.5 text-[12px] leading-snug shadow-sm"
        style={{ background: '#fef9c3', border: `${selected ? 2 : 1}px solid ${selected ? ACCENT : '#eab308'}`, color: '#422006' }}>
        <div className="mb-1 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide opacity-70"><StickyNote size={11} /> Note</div>
        <div className="whitespace-pre-wrap break-words">{String(n.config.text || 'Empty note: write it in the panel on the right.')}</div>
      </div>
    );
  }
  return (
    <div className="relative min-w-[190px] max-w-[240px] rounded-lg border bg-[var(--color-surface)] shadow-sm"
      title={data.issues?.length ? `Needs fixing: ${data.issues.join(' · ')}` : undefined}
      style={{ borderColor: selected ? ACCENT : data.invalid ? 'var(--color-danger)' : 'var(--color-border)', borderWidth: selected || data.invalid ? 2 : 1 }}>
      {data.invalid && (
        <span className="absolute -right-2 -top-2 z-10 flex h-4 w-4 items-center justify-center rounded-full text-[10px] font-bold text-white"
          style={{ background: 'var(--color-danger)' }} aria-label="This step needs fixing">!</span>
      )}
      {n.type !== 'trigger' && <Handle type="target" position={lr ? Position.Left : Position.Top} style={{ background: m.color }} />}
      <div className="flex items-center gap-2 rounded-t-lg px-2.5 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-white" style={{ background: m.color }}>
        <m.icon size={12} /> {m.title}
      </div>
      <div className="px-2.5 py-2">
        <div className="text-[13px] font-medium text-[var(--color-text)]">{n.label || m.title}</div>
        {data.summary && <div className="mt-0.5 line-clamp-2 text-[11px] text-[var(--color-muted)]">{data.summary}</div>}
      </div>
      {outs.length > 0 && lr && (
        // left to right: outputs stacked on the right edge, each label just inside the card
        <div className="absolute -right-[5px] top-0 flex h-full flex-col justify-center gap-2.5">
          {outs.map((o) => (
            <div key={o} className="relative flex items-center justify-end">
              <span className="absolute right-3 whitespace-nowrap text-[10px] text-[var(--color-muted)]" style={o === 'error' ? { color: 'var(--color-danger)' } : undefined}>
                {o === NEXT ? '' : o}
              </span>
              <Handle id={o} type="source" position={Position.Right}
                style={{ position: 'relative', top: 'auto', transform: 'none', background: o === 'error' ? 'var(--color-danger)' : m.color }} />
            </div>
          ))}
        </div>
      )}
      {outs.length > 0 && !lr && (
        <div className="flex justify-around border-t border-[var(--color-border)] px-1 pb-1.5 pt-1">
          {outs.map((o) => (
            <div key={o} className="relative flex flex-col items-center px-1">
              <span className="text-[10px] text-[var(--color-muted)]" style={o === 'error' ? { color: 'var(--color-danger)' } : undefined}>
                {o === NEXT ? '' : o}
              </span>
              <Handle id={o} type="source" position={Position.Bottom}
                style={{ position: 'relative', left: 'auto', transform: 'none', marginTop: 2, background: o === 'error' ? 'var(--color-danger)' : m.color }} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
const nodeTypes = { step: StepNode };
const MIN_ZOOM = 0.15; // long flows (10+ steps across) must still fit on screen

// ── graph <-> React Flow ───────────────────────────────────────────────────

function edgeId(s: string, h: string, t: string) { return `${s}__${h}__${t}`; }

function toFlowEdges(g: WfGraph): Edge[] {
  return (g.edges ?? []).map((e) => {
    const h = e.label ? e.label : NEXT;
    return { id: edgeId(e.source, h, e.target), source: e.source, target: e.target, sourceHandle: h,
      label: e.label || undefined, markerEnd: { type: MarkerType.ArrowClosed },
      style: e.label === 'error' ? { stroke: 'var(--color-danger)' } : undefined };
  });
}

function fromFlow(nodes: Node<StepData>[], edges: Edge[], direction: FlowDirection): WfGraph {
  return {
    direction,
    nodes: nodes.map((n) => ({ ...n.data.node, position: { x: Math.round(n.position.x), y: Math.round(n.position.y) } })),
    edges: edges.map((e) => ({ source: e.source, target: e.target, label: !e.sourceHandle || e.sourceHandle === NEXT ? '' : e.sourceHandle })),
  };
}

function summarize(n: WfNode, catalog?: Catalog, wf?: Pick<Workflow, 'trigger_type' | 'trigger_event' | 'schedule_cron'>): string {
  const c = n.config;
  switch (n.type) {
    case 'trigger':
      if (!wf) return '';
      if (wf.trigger_type === 'event') return catalog?.triggers.find((t) => t.event === wf.trigger_event)?.label ?? 'Pick an event';
      if (wf.trigger_type === 'schedule') return `Cron ${wf.schedule_cron ?? '—'} (UTC)`;
      return wf.trigger_type === 'webhook' ? 'Incoming webhook' : 'Manual run';
    case 'action': return catalog?.actions.find((a) => a.key === c.action)?.label ?? 'Pick an action';
    case 'condition': return ((c.rules as Rule[]) ?? []).map((r) => `${r.field} ${r.op} ${r.value ?? ''}`).join(c.match === 'any' ? ' OR ' : ' AND ');
    case 'switch': return `on ${c.value ?? '?'}`;
    case 'wait': return c.amount ? `${c.amount} ${c.unit ?? 'minutes'}` : '';
    case 'approval': return (c.title as string) ?? '';
    case 'for_each': return `items: ${c.items ?? '?'}`;
    case 'parallel': return `${Number(c.branches) || 2} branches at once`;
    case 'wait_until': return `${catalog?.actions.find((a) => a.key === (c.check as { action?: string })?.action)?.label ?? 'Pick a check'}`
      + ` · every ${c.every_minutes ?? 15} min, up to ${c.timeout_hours ?? 72} h`;
    case 'subflow': return c.workflow_id ? `workflow #${c.workflow_id}${c.wait === false ? ' (don’t wait)' : ''}` : 'Pick a workflow';
    case 'set_vars': return ((c.assignments as { name: string }[]) ?? []).map((a) => a.name).filter(Boolean).join(', ');
    case 'business_hours': return wf ? 'Continue only in business hours' : '';
    default: return '';
  }
}

// ── small form pieces ──────────────────────────────────────────────────────

function Field({ label, children, help }: { label: string; children: React.ReactNode; help?: string }) {
  return (
    <label className="mb-3 block">
      <span className={fieldLabel}>{label}</span>
      {children}
      {help && <span className="mt-1 block text-[11px] text-[var(--color-muted)]">{help}</span>}
    </label>
  );
}

function UsersPicker({ users, value, onChange, single, plain }: {
  users: WfUser[]; value: unknown; onChange: (v: unknown) => void; single?: boolean; plain?: boolean;  // plain: real users only, no {{field}}
}) {
  const isTemplate = typeof value === 'string' && value.includes('{{');
  const ids = Array.isArray(value) ? (value as number[]) : typeof value === 'number' ? [value] : [];
  if (isTemplate) {
    return (
      <div>
        <input className={inputCls} value={value as string} onChange={(e) => onChange(e.target.value)} />
        <button type="button" className="mt-1 text-[11px] underline text-[var(--color-muted)]" onClick={() => onChange(single ? '' : [])}>Pick users instead</button>
      </div>
    );
  }
  return (
    <div>
      {single ? (
        <select className={inputCls} value={ids[0] ?? ''} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : '')}>
          <option value="">Choose…</option>
          {users.map((u) => <option key={u.id} value={u.id}>{u.name} ({u.email})</option>)}
        </select>
      ) : (
        <div className="max-h-36 overflow-y-auto rounded-lg border border-[var(--color-border)] p-1.5">
          {users.map((u) => (
            <label key={u.id} className="flex items-center gap-2 px-1 py-0.5 text-xs">
              <input type="checkbox" checked={ids.includes(u.id)}
                onChange={(e) => onChange(e.target.checked ? [...ids, u.id] : ids.filter((x) => x !== u.id))} />
              {u.name} <span className="text-[var(--color-muted)]">{u.email}</span>
            </label>
          ))}
        </div>
      )}
      {!plain && <button type="button" className="mt-1 text-[11px] underline text-[var(--color-muted)]" onClick={() => onChange('{{payload.}}')}>Use a field from the data instead</button>}
    </div>
  );
}

function ParamInput({ p, value, onChange, users }: { p: ParamDef; value: unknown; onChange: (v: unknown) => void; users: WfUser[] }) {
  const v = value ?? p.default ?? '';
  if (p.key === 'connection_id') return <ConnectionPicker label={p.label} value={v} onChange={onChange} />;
  switch (p.type) {
    case 'text': return <textarea className={`${inputCls} min-h-[70px]`} value={String(v)} onChange={(e) => onChange(e.target.value)} />;
    case 'select': return (
      <select className={inputCls} value={String(v)} onChange={(e) => onChange(e.target.value)}>
        {!p.required && <option value="">—</option>}
        {(p.options ?? []).filter(Boolean).map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    );
    case 'bool': return (
      <input type="checkbox" checked={v === true || v === 'true'} onChange={(e) => onChange(e.target.checked)} />
    );
    case 'user': return <UsersPicker users={users} value={value} onChange={onChange} single />;
    case 'users': return <UsersPicker users={users} value={value} onChange={onChange} />;
    default: return <input className={inputCls} value={String(v)} onChange={(e) => onChange(e.target.value)} />;
  }
}

/** Pick a chat / ticketing connection by name (the step stores its ID). Which kind follows the param label. */
function ConnectionPicker({ label, value, onChange }: { label: string; value: unknown; onChange: (v: unknown) => void }) {
  const { data } = useQuery({ queryKey: ['wf-settings'], queryFn: workflowsApi.settings, staleTime: 60000 });
  const want = (c: { provider: string; category: string }) =>
    /slack/i.test(label) ? c.provider === 'slack' : /teams/i.test(label) ? c.provider === 'msteams' : c.category === 'ticketing';
  const list = (data?.connections ?? []).filter(want);
  const cur = String(value ?? '');
  return (
    <select className={inputCls} value={cur} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : '')}>
      <option value="">{list.length ? 'Pick a connection' : 'No matching connection yet (Administration → Integrations)'}</option>
      {list.map((c) => <option key={c.id} value={String(c.id)}>{c.name} · {c.provider_label}</option>)}
      {cur && !list.some((c) => String(c.id) === cur) && <option value={cur}>Connection #{cur}</option>}
    </select>
  );
}

function RulesEditor({ value, onChange, fields, ops }: { value: RuleSet; onChange: (v: RuleSet) => void; fields: string[]; ops: string[] }) {
  const rules = value.rules ?? [];
  const set = (i: number, patch: Partial<Rule>) => onChange({ ...value, rules: rules.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  return (
    <div>
      <datalist id="wf-fields">{fields.map((f) => <option key={f} value={f} />)}</datalist>
      {rules.length > 1 && (
        <select className={`${inputCls} mb-2`} value={value.match ?? 'all'} onChange={(e) => onChange({ ...value, match: e.target.value as 'all' | 'any' })}>
          <option value="all">All rules must match</option><option value="any">Any rule may match</option>
        </select>
      )}
      {rules.map((r, i) => (
        <div key={i} className="mb-2 rounded-lg border border-[var(--color-border)] p-2">
          <input list="wf-fields" className={`${inputCls} mb-1`} placeholder="field e.g. payload.severity" value={r.field}
            onChange={(e) => set(i, { field: e.target.value })} />
          <div className="flex gap-1">
            <select className={inputCls} value={r.op} onChange={(e) => set(i, { op: e.target.value as Rule['op'] })}>
              {ops.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
            {!['exists', 'not_exists'].includes(r.op) && (
              <input className={inputCls} placeholder="value" value={String(r.value ?? '')} onChange={(e) => set(i, { value: e.target.value })} />
            )}
            <button type="button" className={btnRow} onClick={() => onChange({ ...value, rules: rules.filter((_, j) => j !== i) })} aria-label="Remove rule"><Trash2 size={12} /></button>
          </div>
        </div>
      ))}
      <button type="button" className={btnRow} onClick={() => onChange({ ...value, rules: [...rules, { field: '', op: 'eq', value: '' }] })}>+ Add rule</button>
    </div>
  );
}

function BusinessHoursEditor({ value, onChange, isSchedule }: {
  value: BusinessHours | null; onChange: (v: BusinessHours | null) => void; isSchedule: boolean;
}) {
  const on = !!value;
  const v: BusinessHours = value ?? { days: [1, 2, 3, 4, 5], start: '09:00', end: '17:00', holidays: [] };
  const set = (patch: Partial<BusinessHours>) => onChange({ ...v, ...patch });
  return (
    <div className="mb-3 rounded-lg border border-[var(--color-border)] p-2">
      <label className="flex items-center gap-2 text-sm font-medium text-[var(--color-text)]">
        <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked ? v : null)} /> Business hours
      </label>
      {!on ? (
        <p className="mt-1 text-[11px] text-[var(--color-muted)]">Off: &lsquo;Business hours&rsquo; steps use Mon–Fri 09:00–17:00.</p>
      ) : (
        <div className="mt-2 space-y-2">
          <div className="flex flex-wrap gap-1">
            {DAY_NAMES.map((d, i) => {
              const day = i + 1;
              const active = v.days.includes(day);
              return (
                <button key={d} type="button" aria-pressed={active}
                  onClick={() => set({ days: active ? v.days.filter((x) => x !== day) : [...v.days, day].sort() })}
                  className="rounded-md border px-2 py-0.5 text-xs"
                  style={active ? { background: ACCENT, borderColor: ACCENT, color: '#fff' } : { borderColor: 'var(--color-border)' }}>{d}</button>
              );
            })}
          </div>
          <div className="flex items-center gap-2 text-xs">
            <input type="time" className={inputCls} value={v.start} onChange={(e) => set({ start: e.target.value })} aria-label="Start" />
            <span>to</span>
            <input type="time" className={inputCls} value={v.end} onChange={(e) => set({ end: e.target.value })} aria-label="End" />
          </div>
          <input className={inputCls} placeholder="Holidays, e.g. 2026-12-25, 2027-01-01" value={(v.holidays ?? []).join(', ')}
            onChange={(e) => set({ holidays: e.target.value.split(',').map((x) => x.trim()).filter(Boolean) })} aria-label="Holidays" />
          {isSchedule && (
            <label className="flex items-center gap-2 text-xs">
              <input type="checkbox" checked={!!v.schedule_only} onChange={(e) => set({ schedule_only: e.target.checked })} />
              Only run the schedule during business hours
            </label>
          )}
        </div>
      )}
    </div>
  );
}

// ── the page ───────────────────────────────────────────────────────────────

type WfMeta = Pick<Workflow, 'name' | 'description' | 'trigger_type' | 'trigger_event' | 'schedule_cron' | 'max_concurrent_runs'
  | 'timezone' | 'business_hours'> & { trigger_filter: RuleSet };

function Builder({ wf, catalog, users, onReload }: { wf: Workflow; catalog: Catalog; users: WfUser[]; onReload: () => void }) {
  const qc = useQueryClient();
  const router = useRouter();
  const { fitView } = useReactFlow();
  const updateNodeInternals = useUpdateNodeInternals();
  const { toast } = useToast();
  const readOnly = wf.system || wf.can_edit === false;
  const canRun = wf.can_run !== false;
  const [meta, setMeta] = useState<WfMeta>({
    name: wf.name, description: wf.description, trigger_type: wf.trigger_type, trigger_event: wf.trigger_event,
    schedule_cron: wf.schedule_cron, max_concurrent_runs: wf.max_concurrent_runs ?? null,
    timezone: wf.timezone ?? 'UTC', business_hours: wf.business_hours ?? null,
    trigger_filter: { match: (wf.trigger_filter as RuleSet)?.match ?? 'all', rules: (wf.trigger_filter as RuleSet)?.rules ?? [] },
  });
  const graph = wf.graph ?? { nodes: [], edges: [] };
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<StepData>>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(toFlowEdges(graph));
  const [selected, setSelected] = useState<string>(graph.nodes.find((n) => n.type === 'trigger')?.id ?? '');
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [issues, setIssues] = useState<WfIssue[]>([]);
  const [runId, setRunId] = useState<number | null>(null);
  const [sample, setSample] = useState('');
  const sampleRef = useRef<HTMLTextAreaElement>(null);
  const [askData, setAskData] = useState(false); // came from the list's Run button (?test=1)
  const [secret, setSecret] = useState<string | null>(null);
  const [dir, setDir] = useState<FlowDirection>(graph.direction === 'LR' ? 'LR' : 'TB');
  const [tplOpen, setTplOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [panel, setPanel] = useState<'access' | 'activity' | null>(null);
  const [fitPending, setFitPending] = useState(false);
  // undo / redo: snapshots of the canvas + settings; typing within 800 ms counts as one step
  type Snap = { nodes: Node<StepData>[]; edges: Edge[]; meta: WfMeta };
  const past = useRef<Snap[]>([]);
  const future = useRef<Snap[]>([]);
  const lastRecord = useRef(0);
  const current = useRef<Snap | null>(null);
  const [, setHistTick] = useState(0);

  const triggerDef = catalog.triggers.find((t) => t.event === meta.trigger_event);
  const { data: allWorkflows } = useQuery({ queryKey: ['wf-list'], queryFn: workflowsApi.list, staleTime: 60000 });

  // build RF nodes once from the saved graph
  useEffect(() => {
    setNodes(graph.nodes.map((n, i) => ({
      id: n.id, type: 'step', position: n.position ?? { x: 0, y: i * 140 }, deletable: n.type !== 'trigger',
      data: { node: { ...n, config: n.config ?? {} }, summary: '', invalid: false, dir },
    })));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wf.id]);

  // what needs fixing, per step (red mark + tooltip); checked when the builder opens and after every save
  useEffect(() => {
    if (wf.system) return;
    workflowsApi.validate(wf.id).then((v) => { setErrors(v.errors); setIssues(v.issues ?? []); }).catch(() => undefined);
  }, [wf.id, wf.system]);
  useEffect(() => {
    const per = new Map<string, string[]>();
    issues.forEach((i) => i.node_ids.forEach((id) => per.set(id, [...(per.get(id) ?? []), i.message.replace(/^'[^']*': /, '')])));
    setNodes((ns) => ns.map((n) => {
      const list = per.get(n.id);
      return (n.data.invalid === !!list && (n.data.issues ?? []).join() === (list ?? []).join()) ? n
        : { ...n, data: { ...n.data, invalid: !!list, issues: list } };
    }));
  }, [issues, setNodes]);

  // keep node summaries current
  useEffect(() => {
    setNodes((ns) => ns.map((n) => ({ ...n, data: { ...n.data, summary: summarize(n.data.node, catalog, meta) } })));
  }, [catalog, meta, setNodes]);

  const selNode = nodes.find((n) => n.id === selected)?.data.node;

  current.current = { nodes, edges, meta };
  const record = (coalesce = false) => {
    const now = Date.now();
    if (coalesce && now - lastRecord.current < 800) return;
    lastRecord.current = now;
    if (current.current) past.current = [...past.current.slice(-49), current.current];
    future.current = [];
    setHistTick((t) => t + 1);
  };
  const travel = (from: React.MutableRefObject<Snap[]>, to: React.MutableRefObject<Snap[]>) => {
    const snap = from.current[from.current.length - 1];
    if (!snap || !current.current) return;
    from.current = from.current.slice(0, -1);
    to.current = [...to.current, current.current];
    setNodes(snap.nodes);
    setEdges(snap.edges);
    setMeta(snap.meta);
    setDirty(true);
    lastRecord.current = 0;
    setHistTick((t) => t + 1);
  };
  const undo = () => travel(past, future);
  const redo = () => travel(future, past);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || el.isContentEditable)) return;  // let fields undo text
      if (!(e.ctrlKey || e.metaKey) || readOnly) return;
      const k = e.key.toLowerCase();
      if (k === 'z' && !e.shiftKey) { e.preventDefault(); undo(); }
      else if ((k === 'z' && e.shiftKey) || k === 'y') { e.preventDefault(); redo(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  const updateNode = (id: string, patch: Partial<WfNode>) => {
    record(true);
    setNodes((ns) => ns.map((n) => (n.id === id
      ? { ...n, data: { ...n.data, node: { ...n.data.node, ...patch, config: { ...n.data.node.config, ...(patch.config ?? {}) } } } }
      : n)));
    setDirty(true);
  };
  const setConfig = (id: string, config: Record<string, unknown>) => {
    record(true);
    setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, node: { ...n.data.node, config } } } : n)));
    setDirty(true);
  };

  const addNode = (type: NodeType) => {
    record();
    const id = `${type}_${Date.now().toString(36)}`;
    const base = nodes.find((n) => n.id === selected) ?? nodes[nodes.length - 1];
    const defaults: Record<string, Record<string, unknown>> = {
      condition: { match: 'all', rules: [{ field: 'payload.severity', op: 'eq', value: 'critical' }] },
      switch: { value: '{{payload.severity}}', cases: ['critical', 'high'] },
      wait: { amount: 1, unit: 'hours' }, approval: { approver_user_ids: [], title: 'Approval needed', on_timeout: 'reject' },
      for_each: { items: '{{payload.ids}}' }, action: {}, end: {},
      parallel: { branches: 2 }, business_hours: {},
      wait_until: { check: { action: 'helpdesk.lookup_ticket', params: { ticket_id: '{{payload.ticket_id}}' } },
        rules: [{ field: '', op: 'eq', value: 'Closed' }], every_minutes: 15, timeout_hours: 72 },
      subflow: { workflow_id: null, payload: {}, wait: true },
      set_vars: { assignments: [{ name: 'due_date', formula: 'add_days(now(), 7)' }] },
      note: { text: '' },
    };
    const node: WfNode = { id, type, label: META[type].title, config: defaults[type] ?? {} };
    const bx = base?.position.x ?? 0;
    const by = base?.position.y ?? 0;
    setNodes((ns) => [...ns, { id, type: 'step', position: dir === 'LR' ? { x: bx + 320, y: by + 40 } : { x: bx + 40, y: by + 170 },
      data: { node, summary: '', invalid: false, dir } }]);
    if (type !== 'note' && base && outputsOf(base.data.node).includes(NEXT) && !edges.some((e) => e.source === base.id && e.sourceHandle === NEXT)) {
      setEdges((es) => [...es, { id: edgeId(base.id, NEXT, id), source: base.id, target: id, sourceHandle: NEXT, markerEnd: { type: MarkerType.ArrowClosed } }]);
    }
    setSelected(id);
    setDirty(true);
  };

  const onConnect = useCallback((c: Connection) => {
    record();
    const h = c.sourceHandle ?? NEXT;
    setEdges((es) => addEdge({ ...c, id: edgeId(c.source!, h, c.target!), label: h === NEXT ? undefined : h,
      markerEnd: { type: MarkerType.ArrowClosed }, style: h === 'error' ? { stroke: 'var(--color-danger)' } : undefined },
    // one edge per output handle: replace an existing one
    es.filter((e) => !(e.source === c.source && (e.sourceHandle ?? NEXT) === h))));
    setDirty(true);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setEdges]);

  const body = (): Partial<Workflow> => ({ ...meta, graph: fromFlow(nodes, edges, dir) });

  // lay the whole flow out in a direction (also the "Auto-arrange" button)
  const arrange = (d: FlowDirection) => {
    record();
    setDir(d);
    setNodes((ns) => autoLayout(ns, edges, d));
    setDirty(true);
    setFitPending(true);
  };

  // after a re-layout: once every step is measured, re-measure the moved handles
  // (bottom <-> right) so arrows redraw, then zoom to show the whole flow
  const nodesReady = useNodesInitialized();
  useEffect(() => {
    if (!fitPending || !nodesReady) return;
    const raf = requestAnimationFrame(() => {
      updateNodeInternals(nodes.map((n) => n.id));
      fitView({ maxZoom: 1, minZoom: MIN_ZOOM, padding: 0.2, duration: 300 });
      setFitPending(false);
    });
    return () => cancelAnimationFrame(raf);
  }, [fitPending, nodesReady, nodes, fitView, updateNodeInternals]);

  const duplicate = async () => {
    if (dirty && !(await save())) return;
    setBusy('dup');
    try {
      const copy = await workflowsApi.duplicate(wf.id);
      qc.invalidateQueries({ queryKey: ['wf-list'] });
      toast({ title: 'Copy created', message: `${copy.name} (switched off)`, type: 'success' });
      router.push(`/workflows/${copy.id}`);
    } catch (e) {
      toast({ title: 'Could not duplicate', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };

  const save = async (): Promise<boolean> => {
    setBusy('save');
    try {
      await workflowsApi.update(wf.id, body());
      const v = await workflowsApi.validate(wf.id);
      setErrors(v.errors);
      setIssues(v.issues ?? []);
      setDirty(false);
      qc.invalidateQueries({ queryKey: ['wf', wf.id] });
      qc.invalidateQueries({ queryKey: ['wf-list'] });
      toast({ title: 'Saved', message: v.errors.length ? `${v.errors.length} thing(s) to fix before it can be enabled` : 'Ready to enable', type: v.errors.length ? 'warning' : 'success' });
      return true;
    } catch (e) {
      toast({ title: 'Could not save', message: wfError(e), type: 'error', duration: 10000 });
      return false;
    } finally {
      setBusy(null);
    }
  };

  const toggleEnabled = async () => {
    if (dirty && !(await save())) return;
    setBusy('enable');
    try {
      await workflowsApi.update(wf.id, { enabled: !wf.enabled });
      qc.invalidateQueries({ queryKey: ['wf', wf.id] });
      qc.invalidateQueries({ queryKey: ['wf-list'] });
    } catch (e) {
      toast({ title: 'Cannot enable yet', message: wfError(e), type: 'error', duration: 12000 });
    } finally {
      setBusy(null);
    }
  };

  const testRun = async (dryRun = false) => {
    if (dirty && !readOnly && !(await save())) return;
    let payload: Record<string, unknown> = {};
    try {
      payload = sample.trim() ? JSON.parse(sample) : {};
    } catch {
      toast({ title: 'Sample data is not valid JSON', type: 'error' });
      return;
    }
    setBusy(dryRun ? 'sim' : 'run');
    try {
      const r = await workflowsApi.run(wf.id, payload, dryRun);
      setRunId(r.id);
    } catch (e) {
      toast({ title: 'Could not run', message: wfError(e), type: 'error', duration: 10000 });
    } finally {
      setBusy(null);
    }
  };

  const rotate = async () => {
    try {
      const r = await workflowsApi.rotateSecret(wf.id);
      setSecret(r.secret);
      qc.invalidateQueries({ queryKey: ['wf', wf.id] });
    } catch (e) {
      toast({ title: 'Could not create a secret', message: wfError(e), type: 'error' });
    }
  };

  // fields offered for templates / conditions: trigger payload + outputs of action steps
  const fields = useMemo(() => {
    const f = (triggerDef?.fields ?? []).map((x) => `payload.${x}`);
    if (meta.trigger_type === 'schedule') f.push('payload.fired_at');
    for (const n of nodes) {
      const node = n.data.node;
      if (node.type === 'action') {
        const a = catalog.actions.find((x) => x.key === node.config.action);
        (a?.outputs ?? []).forEach((o) => f.push(`vars.${node.id}.${o}`));
      }
      if (node.type === 'approval') f.push(`vars.${node.id}.decision`, `vars.${node.id}.decided_by_id`, `vars.${node.id}.comment`);
      if (node.type === 'for_each') f.push('item');
      if (node.type === 'set_vars') ((node.config.assignments as { name: string }[]) ?? []).forEach((a) => a.name && f.push(`vars.var.${a.name}`));
      if (node.type === 'subflow') f.push(`vars.${node.id}.status`, `vars.${node.id}.outputs`);
      if (node.type === 'wait_until') {
        const ca = catalog.actions.find((x) => x.key === (node.config.check as { action?: string })?.action);
        (ca?.outputs ?? []).forEach((o) => f.push(`vars.${node.id}.${o}`));
      }
    }
    return f;
  }, [triggerDef, meta.trigger_type, nodes, catalog.actions]);

  const actionsByModule = useMemo(() => {
    const m: Record<string, ActionDef[]> = {};
    catalog.actions.forEach((a) => { (m[a.module] ??= []).push(a); });
    return m;
  }, [catalog.actions]);
  const triggersByModule = useMemo(() => {
    const m: Record<string, typeof catalog.triggers> = {};
    catalog.triggers.forEach((t) => { (m[t.module] ??= []).push(t); });
    return m;
  }, [catalog]);

  useEffect(() => {
    if (!sample && triggerDef) setSample(JSON.stringify(Object.fromEntries(triggerDef.fields.map((f) => [f, null])), null, 2));
  }, [triggerDef, sample]);

  useEffect(() => {
    if (new URLSearchParams(window.location.search).get('test') !== '1') return;
    setAskData(true);
    // wait for the canvas to lay out, otherwise the box moves after we scroll to it
    const t = setTimeout(() => {
      sampleRef.current?.focus({ preventScroll: true });
      sampleRef.current?.scrollIntoView({ block: 'center' });
    }, 600);
    return () => clearTimeout(t);
  }, []);

  const setMetaD = (patch: Partial<WfMeta>) => { record(true); setMeta((m) => ({ ...m, ...patch })); setDirty(true); };

  return (
    <div className="space-y-3">
      {/* header */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
        <Link href="/workflows" className={btnRow}><ArrowLeft size={13} /> Workflows</Link>
        <input className="min-w-[240px] flex-1 rounded-lg border border-transparent bg-transparent px-2 py-1 text-base font-semibold text-[var(--color-text)] hover:border-[var(--color-border)] focus:border-[var(--color-base)] focus:outline-none"
          value={meta.name} disabled={readOnly} onChange={(e) => setMetaD({ name: e.target.value })} aria-label="Workflow name" />
        {dirty && <span className="text-xs text-[var(--color-warning)]">Unsaved changes</span>}
        <button role="switch" aria-checked={wf.enabled} onClick={toggleEnabled} disabled={busy !== null}
          className={btnGhost} style={{ color: wf.enabled ? 'var(--color-success)' : undefined }}>
          {busy === 'enable' ? <Loader2 size={14} className="animate-spin" /> : <ShieldCheck size={14} />} {wf.enabled ? 'Enabled' : 'Disabled'}
        </button>
        <button className={btnGhost} onClick={() => setHistoryOpen(true)} title="Earlier versions of this workflow; restore one">
          <History size={14} /> History
        </button>
        <RowActionsMenu label="More" title="More actions for this workflow" actions={[
          { key: 'access', label: 'Access (who can edit / run)', icon: Lock, onClick: () => setPanel('access') },
          { key: 'activity', label: 'Activity', icon: ScrollText, onClick: () => setPanel('activity') },
          { key: 'dup', label: 'Duplicate', icon: Copy, onClick: duplicate },
          { key: 'tpl', label: 'Save as template', icon: BookmarkPlus,
            onClick: async () => { if (readOnly || !dirty || (await save())) setTplOpen(true); } },
          { key: 'exp', label: 'Export (.json)', icon: Download, onClick: async () => {
            try { downloadJson(await workflowsApi.exportWorkflow(wf.id), meta.name); } catch (e) {
              toast({ title: 'Could not export', message: wfError(e), type: 'error' }); } } },
        ]} />
        {!readOnly && (
          <button className={btnPrimary} style={{ background: ACCENT }} onClick={save} disabled={busy !== null}>
            {busy === 'save' ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />} Save
          </button>
        )}
      </div>
      <BuilderGuide />
      {readOnly && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-subtle)] p-3 text-sm text-[var(--color-muted)]">
          {wf.system ? <>Built-in workflow used by CAIVA (CTEM &ldquo;Assign fix&rdquo;). You can view it and turn it off, but not edit it.</>
            : <>You can view this workflow, but only its editors can change it. Ask the owner to add you under Access.</>}
        </div>
      )}
      {errors.length > 0 && (
        <div className="rounded-lg border border-[var(--color-warning)] bg-[var(--color-warning-soft-light)] p-3 text-sm">
          <b>Before it can be enabled:</b>
          <ul className="ml-5 list-disc">{errors.map((e) => <li key={e}>{e}</li>)}</ul>
        </div>
      )}

      <div className="grid gap-3 lg:grid-cols-[180px_1fr_340px]">
        {/* palette */}
        <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
          <div className={fieldLabel}>Add a step</div>
          {ADDABLE.map((t) => {
            const m = META[t];
            return (
              <button key={t} disabled={readOnly} onClick={() => addNode(t)} title={m.hint}
                className="mb-1.5 flex w-full items-center gap-2 rounded-lg border border-[var(--color-border)] px-2 py-1.5 text-left text-sm hover:bg-[var(--color-subtle)] disabled:opacity-50">
                <span className="flex h-6 w-6 items-center justify-center rounded text-white" style={{ background: m.color }}><m.icon size={13} /></span>
                {m.title}
              </button>
            );
          })}
          <p className="mt-2 text-[11px] leading-relaxed text-[var(--color-muted)]">
            Drag from a step&rsquo;s bottom dot to another step to connect it. Select a step or arrow and press Delete to remove it.
          </p>
        </div>

        {/* canvas */}
        <div className="relative h-[68vh] overflow-hidden rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)]">
          <div className="absolute right-2 top-2 z-10 flex items-center gap-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-1 shadow-sm">
            <button type="button" disabled={readOnly || !past.current.length} onClick={undo} title="Undo (Ctrl+Z)" aria-label="Undo"
              className="rounded-md p-1 text-[var(--color-text)] hover:bg-[var(--color-subtle)] disabled:opacity-40"><Undo2 size={14} /></button>
            <button type="button" disabled={readOnly || !future.current.length} onClick={redo} title="Redo (Ctrl+Y)" aria-label="Redo"
              className="rounded-md p-1 text-[var(--color-text)] hover:bg-[var(--color-subtle)] disabled:opacity-40"><Redo2 size={14} /></button>
            <span className="mx-0.5 h-4 w-px bg-[var(--color-border)]" />
            <span className="px-1 text-[11px] text-[var(--color-muted)]">Layout</span>
            {([['TB', 'Vertical', ArrowDown], ['LR', 'Horizontal', ArrowRight]] as const).map(([d, label, Icon]) => (
              <button key={d} type="button" disabled={readOnly} onClick={() => arrange(d)} aria-pressed={dir === d}
                title={d === 'TB' ? 'Top to bottom' : 'Left to right'}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs disabled:opacity-50"
                style={dir === d ? { background: ACCENT, color: '#fff' } : { color: 'var(--color-text)' }}>
                <Icon size={12} /> {label}
              </button>
            ))}
            <button type="button" disabled={readOnly} onClick={() => arrange(dir)} title="Tidy up: line the steps up neatly"
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-[var(--color-text)] hover:bg-[var(--color-subtle)] disabled:opacity-50">
              <LayoutGrid size={12} /> Auto-arrange
            </button>
          </div>
          <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView minZoom={MIN_ZOOM} fitViewOptions={{ maxZoom: 1, minZoom: MIN_ZOOM, padding: 0.2 }}
            onNodesChange={readOnly ? undefined : (c) => {
              if (c.some((x) => x.type === 'remove')) record();
              onNodesChange(c); if (c.some((x) => x.type !== 'select' && x.type !== 'dimensions')) setDirty(true); }}
            onEdgesChange={readOnly ? undefined : (c) => { if (c.some((x) => x.type === 'remove')) record(); onEdgesChange(c); if (c.some((x) => x.type === 'remove')) setDirty(true); }}
            onNodeDragStart={readOnly ? undefined : () => record()}
            onConnect={readOnly ? undefined : onConnect}
            onNodeClick={(_, n) => setSelected(n.id)}
            nodesDraggable={!readOnly} nodesConnectable={!readOnly} deleteKeyCode={readOnly ? null : ['Backspace', 'Delete']}
            proOptions={{ hideAttribution: true }}>
            <Background gap={18} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>

        {/* inspector */}
        <div className="max-h-[68vh] overflow-y-auto rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
          {!selNode ? (
            <p className="text-sm text-[var(--color-muted)]">Select a step to edit it.</p>
          ) : (
            <fieldset disabled={readOnly}>
              <div className="mb-3 flex items-center gap-2">
                {React.createElement(META[selNode.type].icon, { size: 16, style: { color: META[selNode.type].color } })}
                <span className="text-sm font-semibold text-[var(--color-text)]">{META[selNode.type].title}</span>
                <span className="ml-auto font-mono text-[10px] text-[var(--color-muted)]">{selNode.id}</span>
              </div>
              {(() => {
                const mine = issues.filter((i) => i.node_ids.includes(selNode.id));
                return mine.length ? (
                  <div className="mb-3 rounded-lg border p-2 text-xs" style={{ borderColor: 'var(--color-danger)', color: 'var(--color-danger)' }}>
                    <b>Fix before enabling:</b>
                    <ul className="ml-4 list-disc">{mine.map((i) => <li key={i.message}>{i.message.replace(/^'[^']*': /, '')}</li>)}</ul>
                  </div>
                ) : null;
              })()}
              {selNode.type === 'note' && (
                <Field label="Note" help="Shown on the canvas for your team. Notes are never run and can't be connected.">
                  <textarea className={`${inputCls} min-h-[120px]`} maxLength={2000} value={String(selNode.config.text ?? '')}
                    onChange={(e) => setConfig(selNode.id, { ...selNode.config, text: e.target.value })} />
                </Field>
              )}
              {selNode.type !== 'trigger' && selNode.type !== 'note' && (
                <Field label="Step name">
                  <input className={inputCls} value={selNode.label ?? ''} onChange={(e) => updateNode(selNode.id, { label: e.target.value })} />
                </Field>
              )}

              {selNode.type === 'trigger' && (
                <>
                  <Field label="Starts">
                    <select className={inputCls} value={meta.trigger_type} onChange={(e) => setMetaD({ trigger_type: e.target.value as TriggerType })}>
                      <option value="event">When something happens in CAIVA</option>
                      <option value="schedule">On a schedule</option>
                      <option value="webhook">From an external system (webhook)</option>
                      <option value="manual">Only when run by hand</option>
                    </select>
                  </Field>
                  {meta.trigger_type === 'event' && (
                    <>
                      <Field label="Event">
                        <select className={inputCls} value={meta.trigger_event ?? ''} onChange={(e) => setMetaD({ trigger_event: e.target.value })}>
                          <option value="">Choose…</option>
                          {Object.entries(triggersByModule).map(([mod, ts]) => (
                            <optgroup key={mod} label={mod}>{ts.map((t) => <option key={t.event} value={t.event}>{t.label}</option>)}</optgroup>
                          ))}
                        </select>
                      </Field>
                      <Field label="Only when (optional)" help="Leave empty to run for every event of this kind.">
                        <RulesEditor value={meta.trigger_filter} onChange={(v) => setMetaD({ trigger_filter: v })} fields={fields.filter((f) => f.startsWith('payload.'))} ops={catalog.operators} />
                      </Field>
                    </>
                  )}
                  {meta.trigger_type === 'schedule' && (
                    <Field label={`Cron (${meta.timezone || 'UTC'})`} help="minute hour day month weekday — e.g. 0 8 * * 1 = Mondays 08:00 in the time zone below">
                      <input className={inputCls} value={meta.schedule_cron ?? ''} onChange={(e) => setMetaD({ schedule_cron: e.target.value })} placeholder="0 8 * * 1" />
                    </Field>
                  )}
                  {meta.trigger_type === 'webhook' && (
                    <div className="mb-3 rounded-lg border border-[var(--color-border)] p-2 text-xs">
                      <p className="mb-1">POST JSON to <code className="break-all">/api/workflows/hooks/&lt;workspace&gt;/{wf.id}</code></p>
                      <p className="mb-2 text-[var(--color-muted)]">Sign each request: header <code>X-Caiva-Timestamp</code> (unix seconds) and <code>X-Caiva-Signature: sha256=HMAC_SHA256(secret, timestamp + &quot;.&quot; + body)</code>.</p>
                      {secret ? (
                        <div className="rounded bg-[var(--color-subtle)] p-2">
                          <div className="font-semibold">Copy this secret now — it is shown once:</div>
                          <code className="break-all">{secret}</code>
                        </div>
                      ) : (
                        <button type="button" className={btnRow} onClick={rotate}><KeyRound size={12} /> {wf.has_webhook_secret ? 'Rotate secret' : 'Create secret'}</button>
                      )}
                    </div>
                  )}
                  <Field label="Description">
                    <textarea className={`${inputCls} min-h-[60px]`} value={meta.description ?? ''} onChange={(e) => setMetaD({ description: e.target.value })} />
                  </Field>
                  <Field label="Time zone" help="Schedules and business hours use this zone (daylight saving handled).">
                    <input className={inputCls} list="wf-tz" value={meta.timezone ?? 'UTC'} onChange={(e) => setMetaD({ timezone: e.target.value })} />
                    <datalist id="wf-tz"><option value="UTC" />{TIMEZONES.map((z) => <option key={z} value={z} />)}</datalist>
                  </Field>
                  <BusinessHoursEditor value={meta.business_hours ?? null} onChange={(v) => setMetaD({ business_hours: v })}
                    isSchedule={meta.trigger_type === 'schedule'} />
                  <Field label="Max runs at the same time" help="Leave empty for no limit. Extra runs wait in the queue and start when one finishes.">
                    <input type="number" min={1} max={1000} className={inputCls} placeholder="No limit" value={meta.max_concurrent_runs ?? ''}
                      onChange={(e) => setMetaD({ max_concurrent_runs: e.target.value ? Math.max(1, Math.min(1000, Number(e.target.value))) : null })} />
                  </Field>
                </>
              )}

              {selNode.type === 'action' && (() => {
                const a = catalog.actions.find((x) => x.key === selNode.config.action);
                const params = (selNode.config.params as Record<string, unknown>) ?? {};
                return (
                  <>
                    <Field label="Action">
                      <select className={inputCls} value={(selNode.config.action as string) ?? ''}
                        onChange={(e) => setConfig(selNode.id, { action: e.target.value, params: {} })}>
                        <option value="">Choose…</option>
                        {Object.entries(actionsByModule).map(([mod, as]) => (
                          <optgroup key={mod} label={mod}>{as.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}</optgroup>
                        ))}
                      </select>
                    </Field>
                    {a && <p className="mb-3 text-xs text-[var(--color-muted)]">{a.description}</p>}
                    {a?.params.map((p) => (
                      <Field key={p.key} label={`${p.label}${p.required ? ' *' : ''}`} help={p.help}>
                        <ParamInput p={p} value={params[p.key]} users={users}
                          onChange={(v) => setConfig(selNode.id, { ...selNode.config, params: { ...params, [p.key]: v } })} />
                      </Field>
                    ))}
                    {a && a.outputs.length > 0 && (
                      <p className="text-[11px] text-[var(--color-muted)]">Later steps can use: {a.outputs.map((o) => <code key={o} className="mr-1">{`{{vars.${selNode.id}.${o}}}`}</code>)}</p>
                    )}
                    {a && (() => {
                      const retry = (selNode.config.retry as { attempts?: number; delays_minutes?: number[] }) ?? {};
                      const attempts = retry.attempts ?? 1;
                      const setRetry = (patch: Partial<typeof retry>) => {
                        const next = { ...retry, ...patch };
                        const cfg = { ...selNode.config };
                        if ((next.attempts ?? 1) <= 1) delete cfg.retry; else cfg.retry = next;
                        setConfig(selNode.id, cfg);
                      };
                      return (
                        <div className="mt-3 rounded-lg border border-[var(--color-border)] p-2">
                          <Field label="If this step fails" help="Useful when a network call or a scan fails for a moment.">
                            <select className={inputCls} value={attempts} onChange={(e) => setRetry({ attempts: Number(e.target.value) })}>
                              <option value={1}>Don&rsquo;t retry</option>
                              {[2, 3, 5].map((n) => <option key={n} value={n}>Try up to {n} times</option>)}
                            </select>
                          </Field>
                          {attempts > 1 && (
                            <Field label="Wait between tries (minutes)" help="Comma separated, e.g. 5, 15, 30. The last value repeats.">
                              <input className={inputCls} value={(retry.delays_minutes ?? [5, 15, 30]).join(', ')}
                                onChange={(e) => setRetry({ delays_minutes: e.target.value.split(',').map((x) => Number(x.trim())).filter((x) => Number.isFinite(x) && x >= 0) })} />
                            </Field>
                          )}
                        </div>
                      );
                    })()}
                  </>
                );
              })()}

              {selNode.type === 'condition' && (
                <RulesEditor value={{ match: (selNode.config.match as 'all' | 'any') ?? 'all', rules: (selNode.config.rules as Rule[]) ?? [] }}
                  onChange={(v) => setConfig(selNode.id, { ...v })} fields={fields} ops={catalog.operators} />
              )}

              {selNode.type === 'switch' && (
                <>
                  <Field label="Value to check" help="A template, e.g. {{payload.severity}}">
                    <input className={inputCls} value={(selNode.config.value as string) ?? ''} onChange={(e) => setConfig(selNode.id, { ...selNode.config, value: e.target.value })} />
                  </Field>
                  <Field label="Cases (comma separated)" help="Each case becomes an output; anything else goes to 'default'.">
                    <input className={inputCls} value={((selNode.config.cases as string[]) ?? []).join(', ')}
                      onChange={(e) => setConfig(selNode.id, { ...selNode.config, cases: e.target.value.split(',').map((s) => s.trim()) })} />
                  </Field>
                </>
              )}

              {selNode.type === 'wait' && (
                <div className="flex gap-2">
                  <Field label="Amount"><input type="number" min={0} step="any" className={inputCls} value={String(selNode.config.amount ?? '')}
                    onChange={(e) => setConfig(selNode.id, { ...selNode.config, amount: Number(e.target.value) })} /></Field>
                  <Field label="Unit">
                    <select className={inputCls} value={(selNode.config.unit as string) ?? 'minutes'} onChange={(e) => setConfig(selNode.id, { ...selNode.config, unit: e.target.value })}>
                      <option value="minutes">minutes</option><option value="hours">hours</option><option value="days">days</option>
                    </select>
                  </Field>
                </div>
              )}

              {selNode.type === 'approval' && (
                <>
                  <Field label="Approvers *"><UsersPicker users={users} value={selNode.config.approver_user_ids} onChange={(v) => setConfig(selNode.id, { ...selNode.config, approver_user_ids: v })} /></Field>
                  <Field label="Title *"><input className={inputCls} value={(selNode.config.title as string) ?? ''} onChange={(e) => setConfig(selNode.id, { ...selNode.config, title: e.target.value })} /></Field>
                  <Field label="Message"><textarea className={`${inputCls} min-h-[60px]`} value={(selNode.config.message as string) ?? ''} onChange={(e) => setConfig(selNode.id, { ...selNode.config, message: e.target.value })} /></Field>
                  <div className="flex gap-2">
                    <Field label="Timeout (hours)"><input type="number" min={0} className={inputCls} value={String(selNode.config.timeout_hours ?? '')}
                      onChange={(e) => setConfig(selNode.id, { ...selNode.config, timeout_hours: e.target.value ? Number(e.target.value) : undefined })} /></Field>
                    <Field label="If nobody decides">
                      <select className={inputCls} value={(selNode.config.on_timeout as string) ?? 'reject'} onChange={(e) => setConfig(selNode.id, { ...selNode.config, on_timeout: e.target.value })}>
                        <option value="reject">Reject</option><option value="approve">Approve</option>
                      </select>
                    </Field>
                  </div>
                </>
              )}

              {selNode.type === 'for_each' && (
                <Field label="List to loop over" help="A template that gives a list, e.g. {{payload.asset_ids}}; inside the loop use {{item}}.">
                  <input className={inputCls} value={(selNode.config.items as string) ?? ''} onChange={(e) => setConfig(selNode.id, { ...selNode.config, items: e.target.value })} />
                </Field>
              )}

              {selNode.type === 'parallel' && (
                <Field label="How many things at once" help="Connect each branch output to its first step. When every branch has finished, the flow continues from 'done' (or 'error' if one failed). Branches must not join back.">
                  <select className={inputCls} value={Number(selNode.config.branches) || 2}
                    onChange={(e) => setConfig(selNode.id, { ...selNode.config, branches: Number(e.target.value) })}>
                    {[2, 3, 4, 5].map((n) => <option key={n} value={n}>{n} branches</option>)}
                  </select>
                </Field>
              )}

              {selNode.type === 'wait_until' && (() => {
                const chk = (selNode.config.check as { action?: string; params?: Record<string, unknown> }) ?? {};
                const ca = catalog.actions.find((x) => x.key === chk.action);
                const setChk = (patch: Partial<typeof chk>) => setConfig(selNode.id, { ...selNode.config, check: { ...chk, ...patch } });
                return (
                  <>
                    <Field label="What to check">
                      <select className={inputCls} value={chk.action ?? ''} onChange={(e) => setChk({ action: e.target.value, params: {} })}>
                        <option value="">Choose…</option>
                        {catalog.actions.filter((a) => CHECK_ACTIONS.includes(a.key)).map((a) => <option key={a.key} value={a.key}>{a.label}</option>)}
                      </select>
                    </Field>
                    {ca?.params.map((p) => (
                      <Field key={p.key} label={`${p.label}${p.required ? ' *' : ''}`} help={p.help}>
                        <ParamInput p={p} value={(chk.params ?? {})[p.key]} users={users}
                          onChange={(v) => setChk({ params: { ...(chk.params ?? {}), [p.key]: v } })} />
                      </Field>
                    ))}
                    <Field label="Continue when" help={`Use the check's results, e.g. vars.${selNode.id}.${ca?.outputs[0] ?? 'status'}`}>
                      <RulesEditor value={{ match: (selNode.config.match as 'all' | 'any') ?? 'all', rules: (selNode.config.rules as Rule[]) ?? [] }}
                        onChange={(v) => setConfig(selNode.id, { ...selNode.config, ...v })}
                        fields={(ca?.outputs ?? []).map((o) => `vars.${selNode.id}.${o}`).concat(fields)} ops={catalog.operators} />
                    </Field>
                    <div className="flex gap-2">
                      <Field label="Check every (min)">
                        <input type="number" min={1} max={1440} className={inputCls} value={String(selNode.config.every_minutes ?? 15)}
                          onChange={(e) => setConfig(selNode.id, { ...selNode.config, every_minutes: Number(e.target.value) })} />
                      </Field>
                      <Field label="Give up after (h)">
                        <input type="number" min={1} max={720} className={inputCls} value={String(selNode.config.timeout_hours ?? 72)}
                          onChange={(e) => setConfig(selNode.id, { ...selNode.config, timeout_hours: Number(e.target.value) })} />
                      </Field>
                    </div>
                    <p className="text-[11px] text-[var(--color-muted)]">&lsquo;met&rsquo; continues when it becomes true; &lsquo;timeout&rsquo; when time runs out.</p>
                  </>
                );
              })()}

              {selNode.type === 'subflow' && (() => {
                const pl = (selNode.config.payload as Record<string, string>) ?? {};
                const rows = Object.entries(pl);
                const setPl = (next: Record<string, string>) => setConfig(selNode.id, { ...selNode.config, payload: next });
                return (
                  <>
                    <Field label="Workflow to run *">
                      <select className={inputCls} value={String(selNode.config.workflow_id ?? '')}
                        onChange={(e) => setConfig(selNode.id, { ...selNode.config, workflow_id: e.target.value ? Number(e.target.value) : null })}>
                        <option value="">Choose…</option>
                        {(allWorkflows ?? []).filter((w) => w.id !== wf.id).map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
                      </select>
                    </Field>
                    <Field label="Data to pass" help="Available in that workflow as {{payload.name}}.">
                      {rows.map(([k, v], i) => (
                        <div key={i} className="mb-1 flex gap-1">
                          <input className={inputCls} placeholder="name" value={k}
                            onChange={(e) => setPl(Object.fromEntries(rows.map(([kk, vv], j) => (j === i ? [e.target.value, vv] : [kk, vv]))))} />
                          <input className={inputCls} placeholder="{{payload.x}}" value={v}
                            onChange={(e) => setPl({ ...pl, [k]: e.target.value })} />
                          <button type="button" className={btnRow} aria-label="Remove" onClick={() => setPl(Object.fromEntries(rows.filter((_, j) => j !== i)))}><Trash2 size={12} /></button>
                        </div>
                      ))}
                      <button type="button" className={btnRow} onClick={() => setPl({ ...pl, [`field${rows.length + 1}`]: '' })}>+ Add value</button>
                    </Field>
                    <label className="mb-3 flex items-center gap-2 text-sm">
                      <input type="checkbox" checked={selNode.config.wait !== false}
                        onChange={(e) => setConfig(selNode.id, { ...selNode.config, wait: e.target.checked })} />
                      Wait for it to finish and use its results
                    </label>
                  </>
                );
              })()}

              {selNode.type === 'set_vars' && (() => {
                const rows = (selNode.config.assignments as { name: string; formula: string }[]) ?? [];
                const setRows = (next: typeof rows) => setConfig(selNode.id, { ...selNode.config, assignments: next });
                return (
                  <Field label="Variables" help="Use later as {{vars.var.name}}. Functions: now, today, add_days, add_hours, days_between, date_only, concat, upper, lower, trim, len, join, contains, round, min, max, int, coalesce. Example: add_days({{payload.due_date}}, 7)">
                    {rows.map((r, i) => (
                      <div key={i} className="mb-2 rounded-lg border border-[var(--color-border)] p-1.5">
                        <div className="mb-1 flex gap-1">
                          <input className={inputCls} placeholder="name" value={r.name}
                            onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))} />
                          <button type="button" className={btnRow} aria-label="Remove variable" onClick={() => setRows(rows.filter((_, j) => j !== i))}><Trash2 size={12} /></button>
                        </div>
                        <input className={`${inputCls} font-mono text-xs`} placeholder="formula" value={r.formula}
                          onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, formula: e.target.value } : x)))} />
                      </div>
                    ))}
                    <button type="button" className={btnRow} onClick={() => setRows([...rows, { name: '', formula: '' }])}>+ Add variable</button>
                  </Field>
                );
              })()}

              {selNode.type === 'business_hours' && (
                <p className="mb-3 text-xs text-[var(--color-muted)]">
                  Outside business hours the run pauses here and continues when they next start. Set the hours and time zone on the Trigger step.
                </p>
              )}

              {selNode.type !== 'trigger' && (
                <button type="button" className={`${btnRow} mt-2`} style={{ color: 'var(--color-danger)' }}
                  onClick={() => { record(); setNodes((ns) => ns.filter((n) => n.id !== selNode.id)); setEdges((es) => es.filter((e) => e.source !== selNode.id && e.target !== selNode.id)); setSelected(''); setDirty(true); }}>
                  <Trash2 size={12} /> Remove step
                </button>
              )}

              {fields.length > 0 && selNode.type !== 'trigger' && (
                <details className="mt-4 text-[11px] text-[var(--color-muted)]">
                  <summary className="cursor-pointer">Data you can use in text fields</summary>
                  <div className="mt-1 flex flex-wrap gap-1">{fields.map((f) => <code key={f} className="rounded bg-[var(--color-subtle)] px-1">{`{{${f}}}`}</code>)}</div>
                </details>
              )}
            </fieldset>
          )}
        </div>
      </div>

      {/* test + history */}
      <div className="grid gap-3 lg:grid-cols-[380px_1fr]">
        <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
          <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]"><GitFork size={15} /> Test run</div>
          <p className="mb-2 text-xs text-[var(--color-muted)]">Runs the steps now with this sample trigger data (real actions are performed).</p>
          {askData && (
            <p className="mb-2 rounded-lg border px-2 py-1.5 text-xs" style={{ borderColor: 'var(--color-warning)', color: 'var(--color-text)' }}>
              This workflow is started by an event, so its steps need trigger data. Fill in real values below
              (for example an existing <code>ticket_id</code>), then click <b>Run now</b>.
            </p>
          )}
          {meta.trigger_type === 'event' && (
            <RealEventPicker wfId={wf.id} event={meta.trigger_event} onPick={(p) => { setSample(JSON.stringify(p, null, 2)); setAskData(false); }} />
          )}
          <textarea ref={sampleRef} className={`${inputCls} min-h-[140px] font-mono text-xs`} value={sample}
            onChange={(e) => { setSample(e.target.value); setAskData(false); }} />
          <div className="mt-2 flex flex-wrap gap-2">
            <button className={btnPrimary} style={{ background: ACCENT }} onClick={() => testRun(false)} disabled={busy !== null || !canRun || wf.system}>
              {busy === 'run' ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />} Run now
            </button>
            <button className={btnGhost} onClick={() => testRun(true)} disabled={busy !== null || !canRun || wf.system}
              title="Show what every step would do, without doing it: nothing is changed and nobody is notified">
              {busy === 'sim' ? <Loader2 size={14} className="animate-spin" /> : <FlaskConical size={14} />} Simulate
            </button>
          </div>
        </div>
        <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]"><CheckCircle2 size={15} /> Runs of this workflow</div>
          <RunsTable workflowId={wf.id} onOpenRun={setRunId} />
        </div>
      </div>
      {runId != null && <RunDetail runId={runId} onClose={() => setRunId(null)} />}
      {panel === 'access' && <AccessDialog wf={wf} users={users} canEdit={!readOnly} onClose={() => setPanel(null)} />}
      {panel === 'activity' && (
        <div className="fixed inset-0 z-50 flex justify-end bg-[var(--color-overlay)]" onClick={() => setPanel(null)}>
          <aside role="dialog" aria-label="Activity" className="h-full w-full max-w-md overflow-y-auto bg-[var(--color-surface)] p-5 shadow-xl"
            onClick={(e) => e.stopPropagation()}>
            <div className="mb-3 flex items-center gap-2">
              <ScrollText size={17} style={{ color: ACCENT }} />
              <h2 className="text-base font-semibold text-[var(--color-text)]">Activity</h2>
              <button className={`${btnRow} ml-auto`} onClick={() => setPanel(null)} aria-label="Close"><X size={14} /></button>
            </div>
            <ActivityLog workflowId={wf.id} compact />
          </aside>
        </div>
      )}
      {historyOpen && (
        <VersionHistory wf={wf} dirty={dirty} onClose={() => setHistoryOpen(false)}
          onRestored={async () => { setHistoryOpen(false); await qc.refetchQueries({ queryKey: ['wf', wf.id] }); onReload(); }} />
      )}
      {tplOpen && <SaveTemplateDialog wf={wf} name={meta.name} description={meta.description ?? ''} onClose={() => setTplOpen(false)} />}
    </div>
  );
}

function RealEventPicker({ wfId, event, onPick }: { wfId: number; event: string | null; onPick: (p: Record<string, unknown>) => void }) {
  const { data } = useQuery({ queryKey: ['wf-sample-events', wfId, event], queryFn: () => workflowsApi.sampleEvents(wfId), enabled: !!event });
  if (!data?.length) {
    return <p className="mb-2 text-[11px] text-[var(--color-muted)]">No real &lsquo;{event ?? 'event'}&rsquo; has happened yet; fill the data by hand.</p>;
  }
  return (
    <select className={`${inputCls} mb-2`} defaultValue="" aria-label="Use a recent real event"
      onChange={(e) => { const ev = data.find((d) => String(d.id) === e.target.value); if (ev) onPick(ev.payload); }}>
      <option value="" disabled>Use a recent real event…</option>
      {data.map((d) => {
        const p = d.payload;
        const hint = String(p.subject ?? p.title ?? p.name ?? p.cve_id ?? p.ticket_id ?? p.asset_id ?? '').slice(0, 60);
        return <option key={d.id} value={d.id}>{d.created_at ? new Date(`${d.created_at}Z`).toLocaleString() : `#${d.id}`}{hint ? ` · ${hint}` : ''}</option>;
      })}
    </select>
  );
}

function AccessDialog({ wf, users, canEdit, onClose }: { wf: Workflow; users: WfUser[]; canEdit: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [editors, setEditors] = useState<number[]>(wf.access?.editors ?? []);
  const [runners, setRunners] = useState<number[]>(wf.access?.runners ?? []);
  const [busy, setBusy] = useState(false);
  const creator = users.find((u) => u.id === wf.created_by_id);
  const save = async () => {
    setBusy(true);
    try {
      await workflowsApi.update(wf.id, { access: { editors, runners } });
      qc.invalidateQueries({ queryKey: ['wf', wf.id] });
      qc.invalidateQueries({ queryKey: ['wf-list'] });
      toast({ title: 'Access saved', type: 'success' });
      onClose();
    } catch (e) {
      toast({ title: 'Could not save access', message: wfError(e), type: 'error' });
      setBusy(false);
    }
  };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label="Access" onClick={(e) => e.stopPropagation()}
        className="w-full max-w-lg rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4 shadow-xl">
        <div className="mb-2 flex items-center gap-2">
          <Lock size={16} style={{ color: ACCENT }} />
          <span className="font-semibold text-[var(--color-text)]">Who can change or run this workflow</span>
          <button type="button" className="ml-auto" onClick={onClose} aria-label="Close"><X size={16} /></button>
        </div>
        <p className="mb-3 text-xs text-[var(--color-muted)]">
          Leave both lists empty and everyone with Workflows permission can change and run it.
          Once you pick people, only they, {creator ? `${creator.name} (creator)` : 'the creator'} and administrators can.
          Anyone with Workflows access can still view it.
        </p>
        <fieldset disabled={!canEdit}>
          <Field label="Editors (change, turn on/off, delete, run)"><UsersPicker plain users={users} value={editors} onChange={(v) => setEditors(v as number[])} /></Field>
          <Field label="Runners (run and retry only)"><UsersPicker plain users={users} value={runners} onChange={(v) => setRunners(v as number[])} /></Field>
        </fieldset>
        <div className="flex justify-end gap-2">
          <button type="button" className={btnGhost} onClick={onClose}>{canEdit ? 'Cancel' : 'Close'}</button>
          {canEdit && (
            <button className={btnPrimary} style={{ background: ACCENT }} onClick={save} disabled={busy}>
              {busy ? <Loader2 size={14} className="animate-spin" /> : <Lock size={14} />} Save access
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function SaveTemplateDialog({ wf, name, description, onClose }: { wf: Workflow; name: string; description: string; onClose: () => void }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const { data: templates } = useQuery({ queryKey: ['wf-templates'], queryFn: workflowsApi.templates, staleTime: 300000 });
  const categories = useMemo(() => Array.from(new Set(['My templates', ...(templates ?? []).map((t) => t.module)])).sort(), [templates]);
  const [form, setForm] = useState({ name, description, category: 'My templates' });
  const [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const t = await workflowsApi.saveAsTemplate(wf.id, form);
      qc.invalidateQueries({ queryKey: ['wf-templates'] });
      toast({ title: 'Saved as template', message: `"${t.name}" is in Templates under ${t.category}`, type: 'success' });
      onClose();
    } catch (err) {
      toast({ title: 'Could not save the template', message: wfError(err), type: 'error' });
      setBusy(false);
    }
  };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <form role="dialog" aria-modal="true" aria-label="Save as template" onSubmit={submit} onClick={(e) => e.stopPropagation()}
        className="w-full max-w-md rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4 shadow-xl">
        <div className="mb-3 flex items-center gap-2">
          <BookmarkPlus size={16} style={{ color: ACCENT }} />
          <span className="font-semibold text-[var(--color-text)]">Save as template</span>
          <button type="button" className="ml-auto" onClick={onClose} aria-label="Close"><X size={16} /></button>
        </div>
        <p className="mb-3 text-xs text-[var(--color-muted)]">
          Saves the trigger and every step as they are now. Anyone in this workspace can start a new workflow from it in the Templates tab.
        </p>
        <Field label="Template name *">
          <input className={inputCls} required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </Field>
        <Field label="Category" help="Pick one or type a new name.">
          <input className={inputCls} list="wf-tpl-cats" value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })} />
          <datalist id="wf-tpl-cats">{categories.map((c) => <option key={c} value={c} />)}</datalist>
        </Field>
        <Field label="Description">
          <textarea className={`${inputCls} min-h-[70px]`} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className={btnGhost} onClick={onClose}>Cancel</button>
          <button className={btnPrimary} style={{ background: ACCENT }} disabled={busy || !form.name.trim()}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <BookmarkPlus size={14} />} Save template
          </button>
        </div>
      </form>
    </div>
  );
}

export default function WorkflowBuilderPage() {
  const { id } = useParams<{ id: string }>();
  const wfId = Number(id);
  const { data: wf, isLoading, isError } = useQuery({ queryKey: ['wf', wfId], queryFn: () => workflowsApi.get(wfId), enabled: Number.isFinite(wfId) });
  const { data: catalog } = useQuery({ queryKey: ['wf-catalog'], queryFn: workflowsApi.catalog, staleTime: 300000 });
  const { data: users } = useQuery({ queryKey: ['wf-users'], queryFn: workflowsApi.users, staleTime: 300000 });
  const [reloadKey, setReloadKey] = useState(0);  // bumped after a version restore: rebuild the canvas from the server
  if (isError) return <div className="p-6 text-sm text-[var(--color-danger)]">Workflow not found.</div>;
  if (isLoading || !wf || !catalog || !users) {
    return <div className="flex items-center gap-2 p-6 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading builder…</div>;
  }
  return (
    <ReactFlowProvider>
      <Builder key={`${wf.id}-${reloadKey}`} wf={wf} catalog={catalog} users={users} onReload={() => setReloadKey((k) => k + 1)} />
    </ReactFlowProvider>
  );
}
