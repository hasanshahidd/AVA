"use client";

// Visual workflow designer. Backend: /helpdesk/admin/governance/workflows/{process}
// (workflow_designer.py) — the same status + state-transition tables the ticket
// engine enforces. Edits stay in a local draft; Save sends the whole graph, which
// the server validates and applies in one transaction (or refuses with problems).
import { useEffect, useMemo, useState } from "react";
import {
  ReactFlow, Background, Controls, ReactFlowProvider, Handle, Position, MarkerType,
  type Node, type Edge, type NodeProps, type Connection,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ArrowDown, ArrowUp, CheckCircle2, Plus, Trash2, Workflow } from "lucide-react";
import { Empty, ErrorBanner, Loading, PageHeader, useHd } from "../../_ui";
import { Btn, Field, FormError, Input, Note, Section, Select, hdCall } from "../../_admin";

const W = "/helpdesk/admin/governance/workflows";
const PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["problem", "Problem"], ["change", "Change"], ["service_request", "Service request"],
];
const CATEGORIES = ["Open", "Paused", "Resolved"] as const;
const COLUMNS = ["Open", "In progress", "Paused", "Resolved", "Closed"];
const COL_W = 240;
const ROW_H = 92;
const TONE: Record<string, string> = {
  Open: "border-sky-300 bg-sky-50", Paused: "border-amber-300 bg-amber-50", Resolved: "border-emerald-300 bg-emerald-50",
};

type St = { key: string; id?: number; label: string; category: string; order: number; process?: string | null;
  ticket_count: number; is_terminal?: boolean; enabled?: boolean };
type Tr = { from_key: string; to_key: string; guard: string | null; required_role: string | null };
type Draft = { statuses: St[]; transitions: Tr[] };
type Sel = { kind: "node"; key: string } | { kind: "edge"; id: string } | null;

const edgeId = (t: Tr) => `${t.from_key}->${t.to_key}`;
const isClosed = (s: St) => s.category === "Resolved" && (!!s.is_terminal || s.label.trim().toLowerCase() === "closed");

function toDraft(wf: any): Draft {
  return {
    statuses: (wf?.statuses || []).map((s: any) => ({ ...s, key: String(s.id) })),
    transitions: (wf?.transitions || []).map((t: any) => ({
      from_key: String(t.from_status_id), to_key: String(t.to_status_id), guard: t.guard, required_role: t.required_role,
    })),
  };
}

/** Same rule as tickets._default_open_status: lowest-order Open status, this process's own on a tie. */
function entryKey(d: Draft, proc: string): string | null {
  const open = d.statuses.filter((s) => s.category === "Open" && s.enabled !== false)
    .sort((a, b) => a.order - b.order || (a.process === proc ? 0 : 1) - (b.process === proc ? 0 : 1));
  return open[0]?.key ?? null;
}

function column(s: St, entry: string | null): number {
  if (s.category === "Open") return s.key === entry ? 0 : 1;
  if (s.category === "Paused") return 2;
  return isClosed(s) ? 4 : 3;
}

function StatusNode({ data, selected }: NodeProps) {
  const d = data as { s: St; entry: boolean; shared: boolean };
  return (
    <div className={`w-[190px] rounded-xl border-2 px-3 py-2 shadow-sm ${TONE[d.s.category] || "border-slate-300 bg-white"} ${selected ? "ring-2 ring-[#005B96]" : ""}`}>
      <Handle type="target" position={Position.Left} className="!h-3 !w-3 !bg-slate-400" />
      <div className="truncate text-[13px] font-semibold text-[#0F172A]" title={d.s.label}>{d.s.label}</div>
      <div className="mt-0.5 flex flex-wrap gap-1 text-[10.5px] text-[#475569]">
        {d.entry && <span className="rounded bg-[#005B96] px-1 text-white">Entry</span>}
        {d.shared && <span className="rounded bg-slate-200 px-1">shared</span>}
        {!d.s.id && <span className="rounded bg-violet-100 px-1 text-violet-700">new</span>}
        {d.s.ticket_count > 0 && <span>{d.s.ticket_count} ticket(s)</span>}
      </div>
      <Handle type="source" position={Position.Right} className="!h-3 !w-3 !bg-[#005B96]" />
    </div>
  );
}

function ColumnLabel({ data }: NodeProps) {
  return <div className="w-[190px] text-center text-[11px] font-semibold uppercase tracking-wide text-[#64748B]">{String(data.label)}</div>;
}

const nodeTypes = { status: StatusNode, col: ColumnLabel };

export default function WorkflowDesignerPage() {
  const [proc, setProc] = useState("incident");
  const hd = useHd<any>(`${W}/${proc}`);
  const [draft, setDraft] = useState<Draft>({ statuses: [], transitions: [] });
  const [dirty, setDirty] = useState(false);
  const [sel, setSel] = useState<Sel>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [okMsg, setOkMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<null | "save" | "check">(null);
  const [newSt, setNewSt] = useState({ label: "", category: "Open" });
  const [seq, setSeq] = useState(1);

  useEffect(() => {
    if (!hd.data) return;
    setDraft(toDraft(hd.data)); setDirty(false); setSel(null); setProblems(hd.data.problems || []); setOkMsg(null);
  }, [hd.data]);

  const edit = (fn: (d: Draft) => Draft) => { setDraft((d) => fn(d)); setDirty(true); setOkMsg(null); };
  const entry = entryKey(draft, proc);
  const byKey = useMemo(() => Object.fromEntries(draft.statuses.map((s) => [s.key, s])), [draft.statuses]);

  const { nodes, edges } = useMemo(() => {
    const cols: St[][] = COLUMNS.map(() => []);
    draft.statuses.forEach((s) => cols[column(s, entry)].push(s));
    const ns: Node[] = COLUMNS.map((label, c) => ({
      id: `col-${c}`, type: "col", position: { x: c * COL_W, y: 0 }, data: { label }, draggable: false, selectable: false,
    }));
    cols.forEach((list, c) => list.sort((a, b) => a.order - b.order).forEach((s, i) => ns.push({
      id: s.key, type: "status", position: { x: c * COL_W, y: 40 + i * ROW_H }, draggable: false,
      data: { s, entry: s.key === entry, shared: !!s.id && s.process !== proc }, selected: sel?.kind === "node" && sel.key === s.key,
    })));
    const es: Edge[] = draft.transitions.map((t) => {
      const id = edgeId(t);
      const tag = [t.guard === "approved" ? "needs approval" : t.guard, t.required_role].filter(Boolean).join(" · ");
      const on = sel?.kind === "edge" && sel.id === id;
      return {
        id, source: t.from_key, target: t.to_key, label: tag || undefined, selected: on,
        markerEnd: { type: MarkerType.ArrowClosed, color: on ? "#005B96" : "#94a3b8" },
        style: { stroke: on ? "#005B96" : "#94a3b8", strokeWidth: on ? 2.5 : 1.5 },
        labelStyle: { fontSize: 10.5, fill: "#7c2d12" },
      };
    });
    return { nodes: ns, edges: es };
  }, [draft, entry, sel, proc]);

  const addArrow = (from: string, to: string) => {
    if (!from || !to || from === to) return;
    if (draft.transitions.some((t) => t.from_key === from && t.to_key === to)) return;
    edit((d) => ({ ...d, transitions: [...d.transitions, { from_key: from, to_key: to, guard: null, required_role: null }] }));
    setSel({ kind: "edge", id: `${from}->${to}` });
  };
  const onConnect = (c: Connection) => addArrow(c.source || "", c.target || "");

  const addStatus = () => {
    const label = newSt.label.trim();
    if (!label) return;
    const key = `new-${seq}`;
    const order = Math.max(0, ...draft.statuses.map((s) => s.order)) + 1;
    setSeq(seq + 1);
    edit((d) => ({ ...d, statuses: [...d.statuses, { key, label, category: newSt.category, order, process: proc, ticket_count: 0 }] }));
    setNewSt({ label: "", category: newSt.category });
    setSel({ kind: "node", key });
  };
  const patchStatus = (key: string, p: Partial<St>) =>
    edit((d) => ({ ...d, statuses: d.statuses.map((s) => (s.key === key ? { ...s, ...p } : s)) }));
  const removeStatus = (key: string) => {
    edit((d) => ({ statuses: d.statuses.filter((s) => s.key !== key),
      transitions: d.transitions.filter((t) => t.from_key !== key && t.to_key !== key) }));
    setSel(null);
  };
  /** Swap a status with its neighbour in the same column (order drives the column layout). */
  const move = (key: string, dir: -1 | 1) => {
    const s = byKey[key];
    const peers = draft.statuses.filter((x) => column(x, entry) === column(s, entry)).sort((a, b) => a.order - b.order);
    const o = peers[peers.findIndex((x) => x.key === key) + dir];
    if (!o) return;
    // equal orders (common in seeded data): nudge one side instead of a no-op swap
    const [a, b] = o.order !== s.order ? [o.order, s.order] : dir === 1 ? [s.order + 1, o.order] : [s.order, o.order + 1];
    edit((d) => ({ ...d, statuses: d.statuses.map((x) => (x.key === key ? { ...x, order: a } : x.key === o.key ? { ...x, order: b } : x)) }));
  };
  const patchArrow = (id: string, p: Partial<Tr>) =>
    edit((d) => ({ ...d, transitions: d.transitions.map((t) => (edgeId(t) === id ? { ...t, ...p } : t)) }));
  const removeArrow = (id: string) => { edit((d) => ({ ...d, transitions: d.transitions.filter((t) => edgeId(t) !== id) })); setSel(null); };

  const submit = async (dryRun: boolean) => {
    setBusy(dryRun ? "check" : "save"); setErr(null); setOkMsg(null);
    const body = {
      statuses: draft.statuses.map((s) => ({ key: s.key, id: s.id ?? null, label: s.label, category: s.category, order: s.order })),
      transitions: draft.transitions,
    };
    const r = await hdCall("put", `${W}/${proc}${dryRun ? "?dry_run=true" : ""}`, body);
    setBusy(null);
    if (!r.ok) { setErr(r.error || "Request failed."); return; }
    setProblems(r.data?.problems || []);
    if (r.data?.saved) { setDraft(toDraft(r.data.workflow)); setDirty(false); setSel(null); setOkMsg("Workflow saved. Tickets now follow it."); }
    else if (r.data?.ok) setOkMsg("No problems found. Save to apply.");
  };
  const switchProc = (p: string) => {
    if (dirty && !window.confirm("Discard your unsaved workflow changes?")) return;
    setProc(p);
  };

  const node = sel?.kind === "node" ? byKey[sel.key] : null;
  const arrow = sel?.kind === "edge" ? draft.transitions.find((t) => edgeId(t) === sel.id) : null;
  const guards: string[] = hd.data?.guards || ["approved"];
  const roles: { code: string; name: string }[] = hd.data?.roles || [];

  return (
    <div className="flex flex-col gap-4 p-6 text-[#0F172A]">
      <PageHeader icon={Workflow} title="Workflow designer"
        subtitle="Each process's statuses and the moves allowed between them. The ticket engine enforces exactly this."
        actions={<>
          <Select value={proc} onChange={(e) => switchProc(e.target.value)} aria-label="Process" className="!w-44">
            {PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </Select>
          <Btn onClick={() => hd.reload()} disabled={!dirty || !!busy}>Discard changes</Btn>
          <Btn onClick={() => submit(true)} busy={busy === "check"} disabled={!!busy}>Validate</Btn>
          <Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy === "save"} disabled={!dirty || !!busy} onClick={() => submit(false)}>Save workflow</Btn>
        </>} />
      {hd.error && <ErrorBanner msg={hd.error} />}
      {hd.data && !hd.data.enforced && (
        <Note>This process has no transitions yet, so any status move is currently allowed. Saving a workflow starts enforcing it on every ticket of this process.</Note>
      )}
      <FormError msg={err} />
      {problems.length > 0 && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-[13px] text-rose-700">
          <div className="mb-1 font-semibold">Fix these before saving:</div>
          <ul className="list-disc pl-5">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
        </div>
      )}
      {okMsg && problems.length === 0 && (
        <div className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-700">
          <CheckCircle2 size={15} /> {okMsg}
        </div>
      )}
      {hd.loading && !hd.data ? <Loading what="workflow" /> : (
        <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
          <div className="h-[620px] rounded-xl border border-[#E2E5EC] bg-white">
            {draft.statuses.length === 0 ? <Empty icon={Workflow} title="No statuses for this process" hint="Add the first status on the right." /> : (
              <ReactFlowProvider>
                <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} onConnect={onConnect} fitView
                  fitViewOptions={{ padding: 0.15 }} minZoom={0.3} maxZoom={1.6} proOptions={{ hideAttribution: true }}
                  nodesDraggable={false} deleteKeyCode={null}
                  onNodeClick={(_, n) => n.type === "status" && setSel({ kind: "node", key: n.id })}
                  onEdgeClick={(_, e) => setSel({ kind: "edge", id: e.id })} onPaneClick={() => setSel(null)}>
                  <Background gap={20} size={1} color="#e2e8f0" />
                  <Controls showInteractive={false} position="bottom-right" />
                </ReactFlow>
              </ReactFlowProvider>
            )}
          </div>
          <aside className="flex flex-col gap-4 rounded-xl border border-[#E2E5EC] bg-white p-4">
            {node ? (
              <Section title="Status" description={node.process && node.process !== proc ? "Shared with other processes: a rename applies everywhere." : undefined}>
                <Field label="Name" required>
                  <Input value={node.label} maxLength={140} disabled={(hd.data?.statuses || []).some((x: any) => x.id === node.id && x.label === "Closed")}
                    onChange={(e) => patchStatus(node.key, { label: e.target.value })} />
                </Field>
                <Field label="Category">
                  <Select value={node.category} onChange={(e) => patchStatus(node.key, { category: e.target.value })}>
                    {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                  </Select>
                </Field>
                <div className="flex gap-2">
                  <Btn icon={<ArrowUp size={14} />} onClick={() => move(node.key, -1)}>Up</Btn>
                  <Btn icon={<ArrowDown size={14} />} onClick={() => move(node.key, 1)}>Down</Btn>
                </div>
                <Field label="Add an allowed move to…" hint="Or drag from this status's right dot to another status.">
                  <Select value="" onChange={(e) => addArrow(node.key, e.target.value)}>
                    <option value="">Select a status…</option>
                    {draft.statuses.filter((s) => s.key !== node.key && !draft.transitions.some((t) => t.from_key === node.key && t.to_key === s.key))
                      .map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
                  </Select>
                </Field>
                {node.ticket_count > 0
                  ? <p className="m-0 text-[12px] text-[#64748B]">Used by {node.ticket_count} ticket(s), so it can&apos;t be deleted.</p>
                  : <Btn variant="danger" icon={<Trash2 size={14} />} onClick={() => removeStatus(node.key)}>
                      {node.process && node.process !== proc ? "Remove from this workflow" : "Delete status"}
                    </Btn>}
              </Section>
            ) : arrow ? (
              <Section title="Allowed move" description={`${byKey[arrow.from_key]?.label} → ${byKey[arrow.to_key]?.label}`}>
                <Field label="Guard">
                  <Select value={arrow.guard || ""} onChange={(e) => patchArrow(edgeId(arrow), { guard: e.target.value || null })}>
                    <option value="">None</option>
                    {guards.map((g) => <option key={g} value={g}>{g === "approved" ? "Requires approval" : g}</option>)}
                  </Select>
                </Field>
                <Field label="Required role" hint="Only people holding this role (Governance → Roles) can make this move.">
                  <Select value={arrow.required_role || ""} onChange={(e) => patchArrow(edgeId(arrow), { required_role: e.target.value || null })}>
                    <option value="">Anyone allowed to edit tickets</option>
                    {arrow.required_role && !roles.some((r) => r.code === arrow.required_role) && <option value={arrow.required_role}>{arrow.required_role}</option>}
                    {roles.map((r) => <option key={r.code} value={r.code}>{r.code} · {r.name}</option>)}
                  </Select>
                </Field>
                <Btn variant="danger" icon={<Trash2 size={14} />} onClick={() => removeArrow(edgeId(arrow))}>Remove this move</Btn>
              </Section>
            ) : (
              <Section title="Add a status" description="Click a status or an arrow to edit it. Drag between the dots to allow a move.">
                <Field label="Name" required>
                  <Input value={newSt.label} maxLength={140} placeholder="e.g. Awaiting vendor"
                    onChange={(e) => setNewSt({ ...newSt, label: e.target.value })} onKeyDown={(e) => e.key === "Enter" && addStatus()} />
                </Field>
                <Field label="Category">
                  <Select value={newSt.category} onChange={(e) => setNewSt({ ...newSt, category: e.target.value })}>
                    {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                  </Select>
                </Field>
                <Btn variant="primary" className="!bg-[#005B96] !text-white" icon={<Plus size={14} />} disabled={!newSt.label.trim()} onClick={addStatus}>Add status</Btn>
              </Section>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
