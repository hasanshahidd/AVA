"use client";

/** The fault map as a graph (port of Avacom fault-map ui/fault-map.tsx, nodes.tsx, edges.tsx and lib/layout.ts),
 *  on React Flow as the rest of CAIVA draws its maps. Left to right: the system the ticket hit, its modules, then
 *  their components, each a card whose border and tag say its state; the way to the root cause is red. Arcs right
 *  of the components are dependencies: solid where the CMDB says so, dotted where only the evidence names them.
 *  Click a component to see why it is in its state. */
import { useMemo, useState } from "react";
import { Background, BackgroundVariant, BaseEdge, Controls, Handle, MarkerType, Position, ReactFlow,
  type Edge, type EdgeProps, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { AppWindow, Bell, Blocks, Cpu, Database, Globe, HardDrive, Landmark, Network, Server, Shield, type LucideIcon } from "lucide-react";
import type { ComponentState, FaultMap, MapComponent, MapModule } from "./_rca_types";
import { CARD, Pill, TONE } from "./_rca_parts";

// Avacom's lib/layout.ts sizes; dagre's left-to-right tree is three columns, laid out here by hand
const SIZE = { system: { w: 208, h: 64 }, module: { w: 184, h: 52 }, component: { w: 272, h: 64, withFault: 112 } };
const RANK_GAP = 72, NODE_GAP = 22, ARC_CLEAR = 12;
const COLUMN = [0, SIZE.system.w + RANK_GAP, SIZE.system.w + SIZE.module.w + 2 * RANK_GAP];
const BAD = "#e11d48", LINE = "#94a3b8", DOTTED = "1 4";
const MIN_HEIGHT = 320, MAX_HEIGHT = 640;

const MODULE_ICON: Record<string, LucideIcon> = {
  Application: Blocks, Database, Compute: Cpu, Storage: HardDrive, Network, Security: Shield, External: Globe,
};
const STATE_TEXT: Record<ComponentState, string> = { root_cause: "Root cause", affected: "Affected", ruled_out: "Ruled out", uninvolved: "" };
const CARD_TONE: Record<ComponentState, string> = {
  root_cause: "border-2 border-rose-500", affected: "border-amber-400", ruled_out: "border-slate-200", uninvolved: "border-dashed border-slate-300",
};
const TAG_TONE: Record<ComponentState, string> = {
  root_cause: "bg-rose-600 text-white", affected: "bg-amber-100 text-amber-900 ring-1 ring-amber-300", ruled_out: "bg-slate-100 text-slate-500 ring-1 ring-slate-200", uninvolved: "",
};
const LEGEND: [ComponentState, string, string][] = [
  ["root_cause", "Root cause", "border-2 border-rose-500 bg-rose-50"], ["affected", "Affected", "border-2 border-amber-400 bg-amber-50"],
  ["ruled_out", "Checked, ruled out", "border border-slate-300 bg-emerald-100"], ["uninvolved", "Not involved", "border border-dashed border-slate-300"],
];
// the handles stay invisible: the map is read, not edited
const HIDDEN = "!h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent";

type SystemData = { system: FaultMap["system"] };
type ModuleData = { module: MapModule };
type ComponentData = { component: MapComponent; suspected: boolean; open: boolean; onOpen: (id: string) => void };

const height = (c: MapComponent) => (c.fault ? SIZE.component.withFault : SIZE.component.h);

function SystemNode({ data }: NodeProps<Node<SystemData>>) {
  return (
    <div className={`${CARD} flex items-center gap-3 px-3 shadow-sm`} style={{ width: SIZE.system.w, height: SIZE.system.h }}>
      <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg bg-[#005B96] text-white"><Landmark size={20} /></span>
      <span className="flex min-w-0 flex-col">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">{data.system.kind.replace("_", " ")}</span>
        <span className="truncate text-[14px] font-semibold text-slate-800" title={data.system.name}>{data.system.name}</span>
      </span>
      <Handle id="out" type="source" position={Position.Right} isConnectable={false} className={HIDDEN} />
    </div>
  );
}

function ModuleNode({ data }: NodeProps<Node<ModuleData>>) {
  const m = data.module;
  const Icon = MODULE_ICON[m.name] ?? Server;
  return (
    <div className={`flex items-center gap-2.5 rounded-xl border bg-white px-2.5 shadow-sm ${CARD_TONE[m.state]}`} style={{ width: SIZE.module.w, height: SIZE.module.h }}>
      <span className={`grid h-8 w-8 shrink-0 place-items-center rounded-lg ${m.state === "root_cause" ? "bg-rose-50 text-rose-600" : m.state === "affected" ? "bg-amber-50 text-amber-700" : "bg-slate-100 text-slate-500"}`}><Icon size={16} /></span>
      <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-slate-800">{m.name}</span>
      <span className="grid h-5 min-w-5 place-items-center rounded-full bg-slate-100 px-1.5 text-[11px] font-semibold text-slate-500">{m.components.length}</span>
      <Handle id="in" type="target" position={Position.Left} isConnectable={false} className={HIDDEN} />
      <Handle id="out" type="source" position={Position.Right} isConnectable={false} className={HIDDEN} />
    </div>
  );
}

function ComponentNode({ data }: NodeProps<Node<ComponentData>>) {
  const { component: c, suspected, open, onOpen } = data;
  const tag = suspected ? "Suspected" : STATE_TEXT[c.state];
  const Icon = c.kind === "service" ? AppWindow : Server;
  return (
    <div style={{ width: SIZE.component.w, height: height(c) }} className={`relative ${c.state === "uninvolved" ? "opacity-70" : ""}`}>
      <button type="button" onClick={() => onOpen(c.id)} aria-expanded={open}
        aria-label={[c.name, suspected ? "suspected root cause" : STATE_TEXT[c.state].toLowerCase() || "not involved", c.fault ? `${c.fault.name}: ${c.fault.label}` : null].filter(Boolean).join(", ")}
        className={`nodrag nopan pointer-events-auto relative flex h-full w-full flex-col gap-2 rounded-xl border bg-white p-3 text-left shadow-sm transition hover:-translate-y-0.5 hover:shadow-md ${CARD_TONE[c.state]} ${suspected ? "!border-dashed" : ""} ${open ? "ring-2 ring-[#005B96] ring-offset-2" : ""}`}>
        {tag && <span className={`absolute -top-2 left-3 rounded-full px-2 text-[10px] font-semibold uppercase leading-4 tracking-wide ${suspected ? "border border-dashed border-rose-500 bg-white text-rose-600" : TAG_TONE[c.state]}`}>{tag}</span>}
        <span className="flex items-center gap-2.5">
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-slate-600 text-white"><Icon size={18} /></span>
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="truncate font-mono text-[12.5px] font-semibold text-slate-800" title={c.name}>{c.name}</span>
            <span className="truncate text-[11px] text-slate-400">{c.kind === "service" ? "Service" : "Host"}{c.service ? ` · ${c.service}` : ""}</span>
          </span>
          {c.alerts_count > 0 && (
            <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-slate-700" title={`${c.alerts_count} linked ticket${c.alerts_count === 1 ? "" : "s"}`}>
              <Bell size={11} />{c.alerts_count}
            </span>
          )}
        </span>
        {c.fault && (
          <span className="flex min-w-0 flex-col items-start gap-1">
            <span className={`rounded-md px-1.5 text-[10px] font-semibold uppercase tracking-wide ${c.state === "root_cause" ? "bg-rose-50 text-rose-700" : c.state === "affected" ? "bg-amber-50 text-amber-800" : "bg-slate-100 text-slate-500"}`}>{c.fault.name}</span>
            <span className="line-clamp-2 font-mono text-[11px] leading-snug text-slate-600" title={c.fault.label}>{c.fault.label}</span>
          </span>
        )}
      </button>
      <Handle id="in" type="target" position={Position.Left} isConnectable={false} className={HIDDEN} />
      <Handle id="dep-out" type="source" position={Position.Right} isConnectable={false} className={HIDDEN} />
      <Handle id="dep-in" type="target" position={Position.Right} isConnectable={false} className={HIDDEN} />
    </div>
  );
}

/** A dependency between two components of the same column: an arc right of them (Avacom ui/edges.tsx). */
function ArcEdge({ id, sourceX, sourceY, targetX, targetY, markerEnd, style }: EdgeProps) {
  const depth = 22 + Math.min(42, Math.abs(targetY - sourceY) * 0.1);
  const from = sourceX + ARC_CLEAR, to = targetX + ARC_CLEAR;
  const path = `M ${sourceX},${sourceY} H ${from} C ${from + depth},${sourceY} ${to + depth},${targetY} ${to},${targetY} H ${targetX}`;
  return <BaseEdge id={id} path={path} markerEnd={markerEnd} style={style} />;
}

const NODE_TYPES = { system: SystemNode, module: ModuleNode, component: ComponentNode };
const EDGE_TYPES = { arc: ArcEdge };

function tree(source: string, target: string, onRootPath: boolean): Edge {
  return { id: `tree:${source}->${target}`, source, target, sourceHandle: "out", targetHandle: "in", type: "smoothstep",
    animated: onRootPath, selectable: false, focusable: false, style: { stroke: onRootPath ? BAD : LINE, strokeWidth: onRootPath ? 2 : 1.5 } };
}

function layout(map: FaultMap, open: string | null, onOpen: (id: string) => void): { nodes: Node[]; edges: Edge[]; drawn: number } {
  const nodes: Node[] = [], edges: Edge[] = [];
  let y = 0;
  for (const m of map.modules) {
    const id = `module:${m.name}`, top = y;
    for (const c of m.components) {
      nodes.push({ id: c.id, type: "component", position: { x: COLUMN[2], y }, draggable: false, selectable: false,
        data: { component: c, suspected: map.suspected && c.state === "root_cause", open: c.id === open, onOpen } });
      edges.push(tree(id, c.id, c.state === "root_cause"));
      y += height(c) + NODE_GAP;
    }
    const block = Math.max(y - NODE_GAP - top, SIZE.module.h);
    nodes.push({ id, type: "module", position: { x: COLUMN[1], y: top + block / 2 - SIZE.module.h / 2 }, draggable: false, selectable: false, data: { module: m } });
    edges.push(tree("system", id, m.state === "root_cause"));
    y = top + block + NODE_GAP;
  }
  const drawn = Math.max(y - NODE_GAP, SIZE.system.h);
  nodes.push({ id: "system", type: "system", position: { x: COLUMN[0], y: drawn / 2 - SIZE.system.h / 2 }, draggable: false, selectable: false, data: { system: map.system } });
  const shown = new Set(nodes.map((n) => n.id));
  for (const e of map.edges.filter((e) => shown.has(e.source) && shown.has(e.target))) {
    const intoRoot = e.target === map.root, confirmed = e.kind === "depends_on", color = intoRoot ? BAD : "#64748b";
    edges.push({ id: `dep:${e.source}->${e.target}`, source: e.source, target: e.target, sourceHandle: "dep-out", targetHandle: "dep-in",
      type: "arc", animated: intoRoot && confirmed, selectable: false, focusable: false,
      style: { stroke: color, strokeWidth: confirmed ? 1.5 : 1.75, strokeLinecap: "round", opacity: intoRoot ? 0.9 : 0.6, ...(confirmed ? {} : { strokeDasharray: DOTTED }) },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 } });
  }
  return { nodes, edges, drawn };
}

export function FaultGraph({ map }: { map: FaultMap }) {
  const [open, setOpen] = useState<string | null>(null);
  const { nodes, edges, drawn } = useMemo(() => layout(map, open, (id) => setOpen((was) => (was === id ? null : id))), [map, open]);
  const opened = map.modules.flatMap((m) => m.components).find((c) => c.id === open);
  const evidenceLinks = map.edges.some((e) => e.kind === "named_in_evidence");
  return (
    <div className="flex flex-col gap-2">
      <div style={{ height: Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, drawn + 64)) }} className="overflow-hidden rounded-xl border border-slate-200 bg-slate-50">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES} fitView fitViewOptions={{ padding: 0.12, maxZoom: 1.1 }}
          minZoom={0.2} maxZoom={2} nodesDraggable={false} nodesConnectable={false} nodesFocusable={false} elementsSelectable={false}
          zoomOnScroll={false} preventScrolling={false} proOptions={{ hideAttribution: true }}>
          <Background variant={BackgroundVariant.Dots} gap={20} size={1.25} />
          <Controls showInteractive={false} position="bottom-right" />
        </ReactFlow>
      </div>
      <ul aria-label="Legend" className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-slate-500">
        {LEGEND.map(([state, text, swatch]) => (
          <li key={state} className="inline-flex items-center gap-1.5">
            <span aria-hidden className={`h-3 w-3 rounded-[4px] ${swatch} ${state === "root_cause" && map.suspected ? "!border-dashed" : ""}`} />
            {text}{state === "root_cause" && map.suspected ? " (dashed: suspected)" : ""}
          </li>
        ))}
        {map.edges.length > 0 && <li className="inline-flex items-center gap-1.5"><svg width="22" height="8" aria-hidden><line x1="1" y1="4" x2="21" y2="4" stroke="currentColor" strokeWidth="1.75" /></svg>Depends on</li>}
        {evidenceLinks && <li className="inline-flex items-center gap-1.5"><svg width="22" height="8" aria-hidden><line x1="1" y1="4" x2="21" y2="4" stroke="currentColor" strokeWidth="1.75" strokeDasharray={DOTTED} /></svg>Named in the evidence</li>}
        <li className="text-slate-400">Click a component to see why it is marked so.</li>
      </ul>
      {opened && (
        <div className={`${CARD} flex flex-col gap-1.5 p-3 text-[13px] text-slate-600`} role="region" aria-label={opened.name}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono font-semibold text-slate-800">{opened.name}</span>
            <span className="text-slate-400">{opened.module}</span>
            {STATE_TEXT[opened.state] && <Pill cls={opened.state === "root_cause" ? TONE.red : opened.state === "affected" ? TONE.amber : TONE.gray}>{STATE_TEXT[opened.state]}</Pill>}
          </div>
          <p><span className="font-medium text-slate-700">{opened.state === "ruled_out" ? "Why it was ruled out: " : "Why it is here: "}</span>{opened.reason}</p>
          {opened.fault && <p><span className="font-medium text-slate-700">{opened.fault.name}: </span>{opened.fault.label}</p>}
          {opened.alerts.length > 0 && <p><span className="font-medium text-slate-700">Tickets: </span>{opened.alerts.map((a) => a.name).join("; ")}{opened.alerts_count > opened.alerts.length ? ` and ${opened.alerts_count - opened.alerts.length} more` : ""}</p>}
        </div>
      )}
    </div>
  );
}
