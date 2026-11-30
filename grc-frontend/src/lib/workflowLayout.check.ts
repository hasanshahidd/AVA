// Unit check for the builder's auto-arrange. Run: node --experimental-strip-types src/lib/workflowLayout.check.ts
import assert from 'node:assert/strict';
import { GAP, NEXT, autoLayout, outputsOf, type LayoutEdge, type LayoutNode } from './workflowLayout.ts';
import type { NodeType } from './workflowsApi';

const N = (id: string, type: NodeType, config: Record<string, unknown> = {}): LayoutNode =>
  ({ id, position: { x: 999, y: 999 }, data: { node: { id, type, label: id, config }, dir: 'TB' } });
const E = (source: string, target: string, sourceHandle: string = NEXT): LayoutEdge => ({ source, target, sourceHandle });
const at = (ns: LayoutNode[], id: string) => ns.find((n) => n.id === id)!.position;

// a branching flow: trigger -> approval -> (approved: a1 -> end) / (rejected: a2 -> end)
const nodes = [N('end', 'end'), N('a2', 'action'), N('a1', 'action'), N('ap', 'approval'), N('trigger', 'trigger')];
const edges = [E('trigger', 'ap'), E('ap', 'a2', 'rejected'), E('ap', 'a1', 'approved'), E('a1', 'end'), E('a2', 'end')];

// vertical: ranks go down, siblings across; approved (first output) sits left of rejected
const tb = autoLayout(nodes, edges, 'TB');
assert.deepEqual(at(tb, 'trigger'), { x: 0, y: 0 });
assert.equal(at(tb, 'ap').y, GAP.rank.TB);
assert.equal(at(tb, 'a1').y, at(tb, 'a2').y);
assert.ok(at(tb, 'a1').x < at(tb, 'a2').x, 'approved branch is drawn before rejected');
assert.equal(at(tb, 'end').y, 3 * GAP.rank.TB, 'join node sits below both branches (longest path)');
assert.ok(tb.every((n) => n.data.dir === 'TB'));

// horizontal: same ranks, but along x; siblings stacked on y
const lr = autoLayout(nodes, edges, 'LR');
assert.deepEqual(at(lr, 'trigger'), { x: 0, y: 0 });
assert.equal(at(lr, 'end').x, 3 * GAP.rank.LR);
assert.equal(at(lr, 'a1').x, at(lr, 'a2').x);
assert.ok(at(lr, 'a1').y < at(lr, 'a2').y);
assert.ok(lr.every((n) => n.data.dir === 'LR'));

// a loop in the graph must not hang, and every node still gets a position
const loop = autoLayout([N('trigger', 'trigger'), N('x', 'action'), N('y', 'action')],
  [E('trigger', 'x'), E('x', 'y'), E('y', 'x')], 'TB');
assert.ok(loop.every((n) => Number.isFinite(n.position.x) && Number.isFinite(n.position.y)));

// an unconnected step goes after the last rank instead of overlapping the trigger
const lone = autoLayout([N('trigger', 'trigger'), N('a', 'action'), N('orphan', 'end')], [E('trigger', 'a')], 'TB');
assert.ok(at(lone, 'orphan').y > at(lone, 'a').y);

// edges to missing nodes are ignored; empty graph is fine
assert.equal(autoLayout([N('trigger', 'trigger')], [E('trigger', 'ghost')], 'LR').length, 1);
assert.equal(autoLayout([], [], 'TB').length, 0);

// outputs: switch cases plus default; blank cases dropped
assert.deepEqual(outputsOf({ id: 's', type: 'switch', config: { cases: ['critical', '', 'high'] } }), ['critical', 'high', 'default']);
assert.deepEqual(outputsOf({ id: 'e', type: 'end', config: {} }), []);

console.log('workflowLayout: all checks passed');

// ── version diff ──────────────────────────────────────────────────────────
import { diffVersions } from './workflowDiff.ts';
const base = { name: 'A', trigger_type: 'manual', trigger_event: null, schedule_cron: null,
  graph: { nodes: [N('trigger', 'trigger').data.node, { id: 'x', type: 'action' as NodeType, label: 'X', config: { a: 1 } }],
    edges: [{ source: 'trigger', target: 'x', label: '' }] } };
const same = diffVersions(base, { ...base, graph: { ...base.graph, nodes: base.graph.nodes.map((n) => ({ ...n, position: { x: 9, y: 9 } })) } });
assert.deepEqual(same, { added: [], removed: [], changed: [], links: false, trigger: false, name: false }, 'moving steps is not a change');
const d = diffVersions(base, { ...base, name: 'B', trigger_type: 'schedule',
  graph: { nodes: [base.graph.nodes[0], { id: 'x', type: 'action' as NodeType, label: 'X', config: { a: 2 } }, { id: 'y', type: 'end' as NodeType, label: 'Y', config: {} }],
    edges: [{ source: 'trigger', target: 'x', label: '' }, { source: 'x', target: 'y', label: '' }] } });
assert.deepEqual(d, { added: ['Y'], removed: [], changed: ['X'], links: true, trigger: true, name: true });
assert.deepEqual(diffVersions({ ...base, graph: undefined }, base).added, ['trigger', 'X'], 'missing graph is handled');
console.log('workflowDiff: all checks passed');

// ── new step types: outputs ───────────────────────────────────────────────
assert.deepEqual(outputsOf({ id: 'p', type: 'parallel', config: { branches: 3 } }), ['branch_1', 'branch_2', 'branch_3', 'done', 'error']);
assert.deepEqual(outputsOf({ id: 'p', type: 'parallel', config: { branches: 99 } }).length, 7, 'clamped to 5 branches');
assert.deepEqual(outputsOf({ id: 'p', type: 'parallel', config: {} }), ['branch_1', 'branch_2', 'done', 'error']);
assert.deepEqual(outputsOf({ id: 'w', type: 'wait_until', config: {} }), ['met', 'timeout']);
assert.deepEqual(outputsOf({ id: 's', type: 'subflow', config: {} }), ['done', 'error']);
assert.deepEqual(outputsOf({ id: 'v', type: 'set_vars', config: {} }), [NEXT, 'error']);
console.log('outputs of new step types: all checks passed');

// notes keep their place and don't take a rank
const withNote = autoLayout([N('trigger', 'trigger'), { ...N('memo', 'note'), position: { x: 555, y: -40 } }, N('a', 'action')],
  [E('trigger', 'a')], 'TB');
assert.deepEqual(at(withNote, 'memo'), { x: 555, y: -40 });
assert.equal(at(withNote, 'a').y, GAP.rank.TB);
assert.equal(withNote.length, 3);
assert.deepEqual(outputsOf({ id: 'n', type: 'note', config: {} }), []);
console.log('notes in auto-arrange: all checks passed');
