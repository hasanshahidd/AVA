/** The agent graph's model: turns GET /graph (agents, sub-agents, models, tools and their call edges, plus each node's
 *  sessions, people and rule hits) into five columns read left to right: PC and people -> AI app -> sub-agents ->
 *  models and tool groups -> MCP servers and single tools. Tools are grouped by kind (shell, file edits, reads, web,
 *  MCP, sub-agent starts, other); each column band shows its top N and folds the rest into one "N more" node, so a big
 *  estate stays readable. Pure functions, no React. Private to the observability page. */
import type { Graph, GraphEdge, GraphNode } from './_api';

export type Named = { name: string; count: number };
/** /graph's node with the detail agent_map.py adds (absent on an older backend: every field optional). */
export type MapNode = GraphNode & {
  sessions?: number; recent_sessions?: number[]; users?: string[]; web?: Named[]; commands?: Named[]; mcp?: Named[];
  rule_hits?: number; hits_by_rule?: Record<string, number>;
};
export type SessionRow = { title: string | null; user_name: string | null; last_at: string | null; turns: number };
export type MapGraph = Omit<Graph, 'nodes'> & { nodes: MapNode[]; sessions?: Record<string, SessionRow> };

export type Group = 'shell' | 'edit' | 'read' | 'web' | 'mcp' | 'agent' | 'other';
export const GROUPS: { key: Group; label: string; what: string }[] = [
  { key: 'shell', label: 'Shell commands', what: 'Commands the AI ran on the PC (Bash, PowerShell, a terminal).' },
  { key: 'edit', label: 'File edits', what: 'Files the AI wrote, edited or patched.' },
  { key: 'read', label: 'Reads and search', what: 'Files the AI read and searches it ran over the code or disk.' },
  { key: 'web', label: 'Web and browser', what: 'Web pages fetched or searched, and browsers the AI drove.' },
  { key: 'mcp', label: 'MCP tools', what: 'Tools from MCP servers: add-ons that give the AI extra abilities.' },
  { key: 'agent', label: 'Sub-agent starts', what: 'Calls that started a sub-agent for part of the task.' },
  { key: 'other', label: 'Other tools', what: 'Every other tool: plans, notes, questions to the user.' },
];

// shortcut: tool names matched by pattern (any app's names); a tool an app names oddly lands in "Other tools".
const SHELL = /^(bash|powershell|bashoutput|killshell)$|shell|exec_command|run_in_terminal|run_command|terminal|execute_command|^exec$/i;
const EDIT = /^(edit|multiedit|write|notebookedit)$|apply_patch|write_file|replace|edit_file|create_file|str_replace/i;
const READ = /^(read|notebookread|grep|glob|ls)$|read_file|view_file|search|grep|glob|find|list_dir|codebase/i;
const WEB = /^(webfetch|websearch)$|browser|navigate|chrome|playwright|fetch|screenshot|^computer$|web_search|url/i;
const AGENT = /^(task|agent|spawn_agent|subagent|delegate)$/i;

/** "mcp__github__create_issue" -> { server: "github", tool: "create_issue" } (the name every CAIVA reader writes). */
export const mcpOf = (tool: string) => {
  const m = /^mcp__(.+?)__(.+)$/.exec(tool);
  return m ? { server: m[1], tool: m[2] } : null;
};
export function groupOf(tool: string): Group {
  if (mcpOf(tool)) return 'mcp';
  if (AGENT.test(tool)) return 'agent';
  if (SHELL.test(tool)) return 'shell';
  if (EDIT.test(tool)) return 'edit';
  if (WEB.test(tool)) return 'web';
  if (READ.test(tool)) return 'read';
  return 'other';
}
const KNOWN_SERVERS: Record<string, string> = {
  Claude_Browser: 'Claude app browser', 'claude-in-chrome': 'Chrome (Claude extension)', ccd_turn: 'Claude app task list',
  ccd_session: 'Claude app sessions', ccd_session_mgmt: 'Claude app sessions', ccd_view: 'Claude app window',
  playwright: 'Playwright browser', 'computer-use': 'Screen control',
};
export const serverLabel = (s: string) => KNOWN_SERVERS[s]
  ?? (/^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(s) ? `Connector ${s.slice(0, 8)}` : s.replace(/^plugin_[^_]+_/, '').replace(/[_-]+/g, ' ').trim());
/** Model ids without their date stamp: "claude-opus-4-5-20251101" -> "claude-opus-4-5". */
export const modelLabel = (m: string) => m.replace(/[-@]\d{8}$/, '');

// ─── the view model ───────────────────────────────────────────────────────────

export type VKind = 'host' | 'app' | 'subagent' | 'model' | 'group' | 'server' | 'tool' | 'more';
export type Risk = 'high' | 'medium' | 'low';
export type VNode = {
  id: string; kind: VKind; label: string; full: string; calls: number; errors: number; sessions: number;
  /** what `errors` is out of: calls, except an app's or PC's (calls = turns, errors = failed steps of `steps`) */
  steps?: number;
  ruleHits: number; risk: Risk; riskWhy: string[];
  /** the /graph nodes behind it (an app, a sub-agent, a model; a group's or server's tools; a host's apps) */
  members: MapNode[]; group?: Group; people?: string[]; hostId?: number | null; sourceId?: number;
  /** a "more" node: the band it folds and how many nodes */
  band?: string; hidden?: number;
};
export type VEdge = { id: string; source: string; target: string; count: number; errors: number; risk: Risk };
export type Column = { key: string; title: string; bands: { key: string; title?: string; nodes: VNode[] }[] };
export type View = { columns: Column[]; nodes: Map<string, VNode>; edges: VEdge[]; all: Map<string, VNode>; totals: Totals };
export type Totals = { hosts: number; apps: number; subagents: number; models: number; tools: number; servers: number;
  people: number; calls: number; errors: number };

const CAP: Record<string, number> = { host: 8, app: 8, subagent: 7, model: 5, group: 7, server: 7, tool: 6 };
const RANK: Record<Risk, number> = { high: 2, medium: 1, low: 0 };
const worst = (a: Risk, b: Risk): Risk => (RANK[a] >= RANK[b] ? a : b);

function vnode(id: string, kind: VKind, label: string, members: MapNode[], extra: Partial<VNode> = {}): VNode {
  return { id, kind, label, full: label, calls: 0, errors: 0, sessions: 0, ruleHits: 0, risk: 'low', riskWhy: [], members, ...extra };
}

/** Builds the columns. `open`: bands the user unfolded ("N more" clicked); `expanded`: tool groups shown tool by tool. */
export function buildView(g: MapGraph, open: Set<string>, expanded: Set<Group>): View {
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const all = new Map<string, VNode>();
  const add = (v: VNode) => { all.set(v.id, v); return v; };
  const raw: GraphEdge[] = g.edges.filter((e) => byId.has(e.source) && byId.has(e.target));
  const out = new Map<string, GraphEdge[]>();
  for (const e of raw) out.set(e.source, [...(out.get(e.source) ?? []), e]);

  // apps (sources and gateway keys) and the PCs they ran on
  const apps = g.nodes.filter((n) => n.kind === 'agent');
  const hostKey = (n: MapNode) => (n.gateway ? 'host:gateway' : n.host_asset_id ? `host:${n.host_asset_id}` : `host:name:${n.host_name ?? '?'}`);
  for (const a of apps) {
    const failed = (out.get(a.id) ?? []).reduce((s, e) => s + e.errors, 0);
    const steps = (out.get(a.id) ?? []).reduce((s, e) => s + e.count, 0);
    const hits = a.rule_hits ?? 0;
    add(vnode(a.id, 'app', a.label, [a], { calls: a.calls, errors: failed, steps, sessions: a.sessions ?? 0, ruleHits: hits,
      people: a.users ?? [], sourceId: a.source_id, hostId: a.host_asset_id, full: a.gateway ? a.label : `${a.label} on ${a.host_name || 'a PC not known'}`,
      risk: hits ? 'high' : 'low', riskWhy: hits ? [ruleWords(a.hits_by_rule, hits)] : [] }));
    const hk = hostKey(a);
    const h = all.get(hk) ?? add(vnode(hk, 'host', a.gateway ? 'AI gateway' : a.host_name || 'PC not known', [],
      { hostId: a.gateway ? null : a.host_asset_id ?? null, people: [], steps: 0 }));
    h.members.push(a);
    h.calls += a.calls;
    h.errors += failed;
    h.steps = (h.steps ?? 0) + steps;
    h.sessions += a.sessions ?? 0;
    h.ruleHits += hits;
    h.people = Array.from(new Set([...(h.people ?? []), ...(a.users ?? [])]));
    if (hits) { h.risk = 'high'; h.riskWhy = [`${hits} rule hit${hits > 1 ? 's' : ''} in its apps`]; }
  }
  for (const n of g.nodes) {
    if (n.kind === 'subagent') add(vnode(n.id, 'subagent', n.label === 'sub-agent' ? 'Sub-agents' : n.label, [n],
      { ...nodeStats(n), full: n.label === 'sub-agent' ? 'Sub-agents (the app does not name them)' : n.label }));
    if (n.kind === 'model') {
      const v = add(vnode(n.id, 'model', modelLabel(n.label), [n], nodeStats(n)));
      v.full = n.label;
      if (v.ruleHits) { v.risk = 'high'; v.riskWhy = ['outside the model allow-list']; }
    }
  }
  // tools -> groups, MCP tools -> servers, single tools when their group is expanded
  for (const t of g.nodes.filter((n) => n.kind === 'tool')) {
    const grp = groupOf(t.label);
    const meta = GROUPS.find((x) => x.key === grp)!;
    const gv = all.get(`group:${grp}`) ?? add(vnode(`group:${grp}`, 'group', meta.label, [], { group: grp }));
    gv.members.push(t);
    mergeStats(gv, t);
    const m = mcpOf(t.label);
    if (m) {
      const sv = all.get(`server:${m.server}`) ?? add(vnode(`server:${m.server}`, 'server', serverLabel(m.server), [], { group: 'mcp' }));
      sv.full = m.server;
      sv.members.push(t);
      mergeStats(sv, t);
    }
    if (expanded.has(grp)) add(vnode(t.id, 'tool', m ? m.tool : t.label, [t], { ...nodeStats(t), group: grp, full: t.label }));
  }
  for (const v of Array.from(all.values())) scoreRisk(v);

  // logical edges, before folding
  const owner = (id: string) => (all.has(id) ? id : null);
  const logical = new Map<string, VEdge>();
  const edge = (s: string, t: string, count: number, errors: number) => {
    const k = `${s}->${t}`;
    const e = logical.get(k) ?? { id: k, source: s, target: t, count: 0, errors: 0, risk: 'low' as Risk };
    e.count += count;
    e.errors += errors;
    logical.set(k, e);
  };
  for (const a of apps) edge(hostKey(a), a.id, Math.max(all.get(a.id)!.steps ?? 0, a.calls), all.get(a.id)!.errors);
  for (const e of raw) {
    const s = owner(e.source);
    const tn = byId.get(e.target)!;
    if (!s) continue;
    if (tn.kind === 'tool') {
      const grp = groupOf(tn.label);
      edge(s, `group:${grp}`, e.count, e.errors);
      const m = mcpOf(tn.label);
      if (m) edge(`group:mcp`, `server:${m.server}`, e.count, e.errors);
      if (all.has(tn.id)) edge(m ? `server:${m.server}` : `group:${grp}`, tn.id, e.count, e.errors);
    } else if (all.has(tn.id)) edge(s, tn.id, e.count, e.errors);
  }

  // columns and bands, each band capped (top by calls) with the rest in one "more" node
  const list = (k: VKind, f: (v: VNode) => boolean = () => true) => Array.from(all.values()).filter((v) => v.kind === k && f(v)).sort((a, b) => b.calls - a.calls);
  const groupOrder = (v: VNode) => GROUPS.findIndex((x) => x.key === v.group);
  const cols: Column[] = [
    { key: 'host', title: 'PC and people', bands: [{ key: 'host', nodes: list('host') }] },
    { key: 'app', title: 'AI apps', bands: [{ key: 'app', nodes: list('app') }] },
    { key: 'subagent', title: 'Sub-agents', bands: [{ key: 'subagent', nodes: list('subagent') }] },
    { key: 'calls', title: 'Models and tools', bands: [{ key: 'model', title: 'Models', nodes: list('model') },
      { key: 'group', title: 'Tool groups', nodes: list('group').sort((a, b) => groupOrder(a) - groupOrder(b)) }] },
    { key: 'leaf', title: 'MCP servers and tools', bands: [{ key: 'server', title: 'MCP servers', nodes: list('server') },
      ...GROUPS.filter((x) => expanded.has(x.key)).map((x) => ({ key: `tool:${x.key}`, title: x.label,
        nodes: list('tool', (v) => v.group === x.key) }))] },
  ];
  const visible = new Map<string, string>();      // logical id -> shown id
  for (const c of cols) {
    for (const b of c.bands) {
      const cap = CAP[b.key.split(':')[0]] ?? 6;
      if (b.nodes.length > cap + 1 && !open.has(b.key)) {
        const rest = b.nodes.slice(cap);
        const more = vnode(`more:${b.key}`, 'more', `${rest.length} more`, rest.flatMap((r) => r.members), { band: b.key, hidden: rest.length });
        for (const r of rest) { mergeView(more, r); visible.set(r.id, more.id); }
        b.nodes = [...b.nodes.slice(0, cap), more];
      }
      for (const n of b.nodes) if (n.kind !== 'more') visible.set(n.id, n.id);
    }
    c.bands = c.bands.filter((b) => b.nodes.length);
  }
  const columns = cols.filter((c) => c.bands.length);
  const nodes = new Map<string, VNode>();
  for (const c of columns) for (const b of c.bands) for (const n of b.nodes) nodes.set(n.id, n);
  const folded = new Map<string, VEdge>();
  for (const e of Array.from(logical.values())) {
    const s = visible.get(e.source);
    const t = visible.get(e.target);
    if (!s || !t || s === t) continue;
    const k = `${s}->${t}`;
    const f = folded.get(k) ?? { id: k, source: s, target: t, count: 0, errors: 0, risk: 'low' as Risk };
    f.count += e.count;
    f.errors += e.errors;
    f.risk = worst(f.risk, nodes.get(t)?.risk ?? 'low');
    folded.set(k, f);
  }
  const tools = g.nodes.filter((n) => n.kind === 'tool');
  const totals: Totals = {
    hosts: list('host', (h) => h.id !== 'host:gateway').length, apps: apps.length, subagents: list('subagent').length, models: list('model').length,
    tools: tools.length, servers: list('server').length,
    people: new Set(apps.flatMap((a) => a.users ?? [])).size,
    calls: raw.reduce((s, e) => s + e.count, 0), errors: raw.reduce((s, e) => s + e.errors, 0),
  };
  return { columns, nodes, edges: Array.from(folded.values()).sort((a, b) => a.count - b.count), all, totals };
}

function nodeStats(n: MapNode): Partial<VNode> {
  return { calls: n.calls, errors: n.errors, sessions: n.sessions ?? 0, ruleHits: n.rule_hits ?? 0 };
}
function mergeStats(v: VNode, n: MapNode) {
  v.calls += n.calls;
  v.errors += n.errors;
  v.sessions = Math.max(v.sessions, n.sessions ?? 0);   // shortcut: the busiest member's sessions (a lower bound), not the union
  v.ruleHits += n.rule_hits ?? 0;
}
function mergeView(v: VNode, r: VNode) {
  if (r.steps != null) v.steps = (v.steps ?? 0) + r.steps;
  v.calls += r.calls;
  v.errors += r.errors;
  v.sessions = Math.max(v.sessions, r.sessions);
  v.ruleHits += r.ruleHits;
  v.risk = worst(v.risk, r.risk);
}
function ruleWords(by: Record<string, number> | undefined, n: number) {
  const names: Record<string, string> = { data_leak: 'secret or personal data', risky_tool: 'risky tool', model_allowlist: 'model not allowed',
    budget: 'over budget', unscanned: 'text not scanned', ai_service: 'unapproved AI service' };
  const parts = Object.entries(by ?? {}).map(([k, c]) => `${c.toLocaleString()} ${names[k] ?? k.replace(/_/g, ' ')}`);
  return parts.length ? `Rule hits: ${parts.join(', ')}` : `${n} rule hit${n > 1 ? 's' : ''}`;
}

/** Where the risk is: shell, an MCP server that can run commands, web, MCP, rule hits; then failures. */
function scoreRisk(v: VNode) {
  const why = [...v.riskWhy];
  let r: Risk = v.risk;
  const bump = (to: Risk, w: string) => { r = worst(r, to); why.push(w); };
  if (v.kind === 'group' && v.group === 'shell') bump('high', 'runs commands on the PC');
  if ((v.kind === 'server' || v.kind === 'group' && v.group === 'mcp') && v.members.some((m) => SHELL.test(mcpOf(m.label)?.tool ?? '')))
    bump('high', 'an MCP server here can run commands');
  else if (v.kind === 'server' || v.kind === 'group' && v.group === 'mcp') bump('medium', 'third-party MCP add-on');
  if (v.kind === 'group' && v.group === 'web') bump('medium', 'reaches the internet');
  if (v.kind === 'tool' && v.group === 'shell') bump('high', 'runs commands on the PC');
  if (v.kind === 'tool' && v.group === 'web') bump('medium', 'reaches the internet');
  if (v.kind !== 'app' && v.kind !== 'host' && v.kind !== 'model' && v.ruleHits) bump('high', `${v.ruleHits} rule hit${v.ruleHits > 1 ? 's' : ''}`);
  v.risk = r;
  v.riskWhy = Array.from(new Set(why));
}

export const failRate = (v: { calls?: number; count?: number; steps?: number; errors: number }) => {
  const n = v.count ?? v.steps ?? v.calls ?? 0;
  return n ? v.errors / n : 0;
};
/** Failure tiers for edge colour: none, some (< 10 %), many (>= 10 %). */
export const failTier = (rate: number): Risk => (rate >= 0.1 ? 'high' : rate > 0 ? 'medium' : 'low');

/** Edges a node touches, and the nodes at their other ends (hover / select highlight). */
export function neighbours(v: View, id: string): Set<string> {
  const s = new Set([id]);
  for (const e of v.edges) {
    if (e.source === id) s.add(e.target);
    if (e.target === id) s.add(e.source);
  }
  return s;
}

/** Search: a node matches on its label, its full name or any tool / app inside it. */
export function matches(v: VNode, q: string): boolean {
  if (!q) return true;
  const t = q.toLowerCase();
  return v.label.toLowerCase().includes(t) || v.full.toLowerCase().includes(t)
    || v.members.some((m) => m.label.toLowerCase().includes(t)) || (v.people ?? []).some((p) => p.toLowerCase().includes(t));
}
