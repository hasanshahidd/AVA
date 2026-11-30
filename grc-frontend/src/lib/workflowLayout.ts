// Workflow builder layout helpers: pure functions (no React), so they can be unit-checked with
// `node --experimental-strip-types src/lib/workflowLayout.check.ts`.
import type { FlowDirection, WfNode } from './workflowsApi';

export const NEXT = 'next'; // handle id for the '' (normal) edge label

/** The output handles a step has, in display order. */
export function outputsOf(n: WfNode): string[] {
  switch (n.type) {
    case 'trigger': case 'wait': return [NEXT];
    case 'action': return [NEXT, 'error'];
    case 'condition': return ['true', 'false'];
    case 'approval': return ['approved', 'rejected'];
    case 'for_each': return ['each', 'done'];
    case 'switch': return [...((n.config.cases as string[]) ?? []).filter(Boolean), 'default'];
    case 'parallel': {
      const b = Math.max(2, Math.min(5, Number(n.config.branches) || 2));
      return [...Array.from({ length: b }, (_, i) => `branch_${i + 1}`), 'done', 'error'];
    }
    case 'wait_until': return ['met', 'timeout'];
    case 'subflow': return ['done', 'error'];
    case 'set_vars': return [NEXT, 'error'];
    case 'business_hours': return [NEXT];
    default: return [];
  }
}

export interface LayoutNode { id: string; position: { x: number; y: number }; data: { node: WfNode; dir: FlowDirection } }
export interface LayoutEdge { source: string; target: string; sourceHandle?: string | null }

export const GAP = { rank: { TB: 170, LR: 320 }, across: { TB: 280, LR: 170 } } as const;

/** Auto-arrange: rank = longest path from the trigger (loops ignored), siblings spread across
 * the other axis in output order (true before false, approved before rejected).
 * TB stacks ranks downwards, LR rightwards. Unconnected steps go after the last rank. */
export function autoLayout<N extends LayoutNode>(nodes: N[], edges: LayoutEdge[], dir: FlowDirection): N[] {
  const notes = nodes.filter((n) => n.data.node.type === 'note');  // comments stay where the user put them
  if (notes.length) {
    const laid = autoLayout(nodes.filter((n) => n.data.node.type !== 'note'), edges, dir);
    const pos = new Map(laid.map((n) => [n.id, n]));
    return nodes.map((n) => pos.get(n.id) ?? { ...n, data: { ...n.data, dir } });
  }
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const order = (e: LayoutEdge) => {
    const src = byId.get(e.source);
    return src ? outputsOf(src.data.node).indexOf(e.sourceHandle ?? NEXT) : 0;
  };
  const out = new Map<string, string[]>();
  [...edges].filter((e) => byId.has(e.source) && byId.has(e.target)).sort((a, b) => order(a) - order(b))
    .forEach((e) => out.set(e.source, [...(out.get(e.source) ?? []), e.target]));
  const rank = new Map<string, number>();
  const roots = nodes.filter((n) => n.data.node.type === 'trigger').map((n) => n.id);
  roots.forEach((r) => rank.set(r, 0));
  // longest path, capped at one pass per node so a loop in the graph can't spin forever
  for (let pass = 0, changed = true; changed && pass < nodes.length; pass++) {
    changed = false;
    for (const [src, tgts] of Array.from(out.entries())) {
      const r = rank.get(src);
      if (r == null) continue;
      for (const t of tgts) if ((rank.get(t) ?? -1) < r + 1) { rank.set(t, r + 1); changed = true; }
    }
  }
  let spare = Math.max(0, ...Array.from(rank.values())) + 1;
  nodes.forEach((n) => { if (!rank.has(n.id)) rank.set(n.id, spare++); });
  // order inside a rank: depth-first from the trigger so children line up with their parent
  const seen: string[] = [];
  const visit = (id: string) => { if (seen.includes(id)) return; seen.push(id); (out.get(id) ?? []).forEach(visit); };
  roots.forEach(visit);
  nodes.forEach((n) => visit(n.id));
  const byRank = new Map<number, string[]>();
  seen.forEach((id) => { const r = rank.get(id)!; byRank.set(r, [...(byRank.get(r) ?? []), id]); });
  const pos = new Map<string, { x: number; y: number }>();
  byRank.forEach((ids, r) => ids.forEach((id, i) => {
    const across = (i - (ids.length - 1) / 2) * GAP.across[dir];
    const along = r * GAP.rank[dir];
    pos.set(id, dir === 'LR' ? { x: along, y: across } : { x: across, y: along });
  }));
  return nodes.map((n) => ({ ...n, position: pos.get(n.id) ?? n.position, data: { ...n.data, dir } }));
}
