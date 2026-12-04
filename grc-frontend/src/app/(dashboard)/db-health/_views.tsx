'use client';

/** Database & device health: query plan viewer, deadlock view, check investigation,
 * endpoint form. All read-only against the target (see backend db_health/explain.py, investigate.py). */
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Server, Sparkles, X } from 'lucide-react';
import { dbHealthApi, type Deadlock, type PlanNode, type PlanResult } from '@/lib/dbHealthApi';
import { Loading, nfmt } from '../dashboard/_components/kit';
import { SavePlanButton } from './_analytics';

const errText = (e: unknown) => (e as { response?: { data?: { detail?: string } }; message?: string })?.response?.data?.detail
  || (e as { message?: string })?.message || 'Request failed';
const btn = 'inline-flex h-7 items-center gap-1 rounded-[7px] border border-[#D7DCE3] bg-white px-2 text-[11.5px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60';

/* ─── Query plan viewer ─────────────────────────────────────────────── */

/** Plan-level numbers from explain.summarize (not in dbHealthApi.ts yet: declared here). */
type PlanSummary = { total_cost: number | null; est_rows: number | null; operators: number; warnings: number; scans: number; seeks: number;
  parallel: boolean; memory_grant_kb: number | null; top_operator: string | null };
type PNode = PlanNode & { pct_cost?: number };

const BOX_W = 180, BOX_H = 72, COL_W = 230, ROW_H = 92, PAD = 12;
const CATS: Record<string, string> = { SEEK: '#16A34A', SCAN: '#D97706', JOIN: '#28578F', SORT: '#7C3AED', AGG: '#0E7490', PAR: '#475569', OP: '#94A3B8' };
const opCat = (op: string, engine: string) =>
  /seek|eq_ref|^ref |const access|system access|range access|unique scan|range scan|by index|index only scan|bitmap index/i.test(op)
    || (engine === 'postgres_sql' && /^(Parallel )?Index Scan/.test(op)) ? 'SEEK'
    : /scan|^ALL access|^index access|FULL/i.test(op) ? 'SCAN'
      : /join|loop|nested|merge|hash match/i.test(op) ? 'JOIN'
        : /sort|ordering/i.test(op) ? 'SORT'
          : /aggregate|group|stream|distinct|unique|duplicates|hash/i.test(op) ? 'AGG'
            : /gather|parallel|\bPX /i.test(op) ? 'PAR' : 'OP';
const cut = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
const num = (v: unknown) => (typeof v === 'number' ? nfmt(Math.round(v * 100) / 100) : v == null ? '—' : String(v));

/** SSMS layout: root at the left, children to the right; a parent sits on the row of its first child. */
function layoutPlan(nodes: PNode[]) {
  const ids = new Set(nodes.map((n) => n.id));
  const kids = new Map<number | null, PNode[]>();
  nodes.forEach((n) => { const k = n.parent != null && ids.has(n.parent) ? n.parent : null; kids.set(k, [...(kids.get(k) ?? []), n]); });
  const pos = new Map<number, { x: number; y: number }>();
  let row = 0, cols = 0;
  const place = (n: PNode, depth: number) => {
    if (pos.has(n.id)) return;
    pos.set(n.id, { x: PAD + depth * COL_W, y: PAD + row * ROW_H });
    cols = Math.max(cols, depth + 1);
    const ch = kids.get(n.id) ?? [];
    if (!ch.length) row += 1; else ch.forEach((c) => place(c, depth + 1));
  };
  (kids.get(null) ?? []).forEach((r) => place(r, 0));
  return { pos, w: PAD * 2 + Math.max(cols - 1, 0) * COL_W + BOX_W, h: PAD * 2 + Math.max(row, 1) * ROW_H - (ROW_H - BOX_H) };
}

function PlanDiagram({ nodes, engine, selected, onSelect }: { nodes: PNode[]; engine: string; selected: number | null; onSelect: (id: number) => void }) {
  const [zoom, setZoom] = useState(1);
  const [focus, setFocus] = useState<number | null>(null);
  const { pos, w, h } = layoutPlan(nodes);
  const z = (f: number) => setZoom((v) => Math.min(2, Math.max(0.4, Math.round(v * f * 10) / 10)));
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center gap-1" role="group" aria-label="Zoom">
        <button type="button" className={btn} aria-label="Zoom out" onClick={() => z(1 / 1.25)}>−</button>
        <button type="button" className={btn} aria-label="Reset zoom" onClick={() => setZoom(1)}>{Math.round(zoom * 100)}%</button>
        <button type="button" className={btn} aria-label="Zoom in" onClick={() => z(1.25)}>+</button>
        <span className="ml-2 text-[11px] text-[#64748B]">Data flows right to left; thicker arrows carry more estimated rows. Click an operator for its properties.</span>
      </div>
      <div className="max-h-[52vh] overflow-auto rounded-[10px] border border-[#E2E8F0] bg-[#FBFCFE]">
        <svg width={w * zoom} height={h * zoom} viewBox={`0 0 ${w} ${h}`} role="group" aria-label={`Query plan diagram, ${nodes.length} operators`}>
          <defs><marker id="plan-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto">
            <path d="M0,0 L10,5 L0,10 z" fill="#94A3B8" /></marker></defs>
          {nodes.map((n) => {
            const c = pos.get(n.id), p = n.parent != null ? pos.get(n.parent) : undefined;
            if (!c || !p) return null;
            const sw = Math.min(10, Math.max(1, 1 + Math.log10((Number(n.rows) || 0) + 1) * 1.3));
            const y1 = c.y + BOX_H / 2, y2 = p.y + BOX_H / 2, mid = p.x + BOX_W + (c.x - p.x - BOX_W) / 2;
            return (
              <path key={`e${n.id}`} d={`M${c.x},${y1} H${mid} V${y2} H${p.x + BOX_W + 2}`} fill="none" stroke="#B6C2D1" strokeWidth={sw} markerEnd="url(#plan-arrow)">
                <title>~{nfmt(n.rows ?? null)} rows</title></path>);
          })}
          {nodes.map((n) => {
            const c = pos.get(n.id);
            if (!c) return null;
            const cat = opCat(n.op, engine), on = selected === n.id, ring = on || focus === n.id, warn = n.warnings.length;
            return (
              <g key={n.id} transform={`translate(${c.x} ${c.y})`} tabIndex={0} role="button" aria-pressed={on} className="cursor-pointer outline-none"
                aria-label={`${n.op}${n.object ? ` on ${n.object}` : ''}, ${n.pct_cost != null ? `${n.pct_cost}% of cost, ` : ''}about ${nfmt(n.rows ?? null)} rows${warn ? `, ${warn} warning${warn > 1 ? 's' : ''}` : ''}`}
                onClick={() => onSelect(n.id)} onFocus={() => setFocus(n.id)} onBlur={() => setFocus(null)}
                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(n.id); } }}>
                <rect width={BOX_W} height={BOX_H} rx={8} fill={on ? '#EAF1F9' : '#FFFFFF'} stroke={ring ? '#28578F' : warn ? '#F5C27A' : '#D7DCE3'} strokeWidth={ring ? 2 : 1} />
                <rect x={8} y={8} width={36} height={16} rx={4} fill={CATS[cat]} />
                <text x={26} y={19.5} fontSize={9} fontWeight={700} fill="#FFFFFF" textAnchor="middle">{cat}</text>
                <text x={50} y={20} fontSize={11.5} fontWeight={600} fill="#0F172A">{cut(n.op, 19)}</text>
                <text x={8} y={40} fontSize={10.5} fill="#475569">{n.object ? cut(n.object, 28) : ''}</text>
                <text x={8} y={60} fontSize={10.5}>
                  {n.pct_cost != null && <tspan fontWeight={700} fill={n.pct_cost >= 50 ? '#DC2626' : n.pct_cost >= 20 ? '#D97706' : '#334155'}>{`${n.pct_cost}%   `}</tspan>}
                  <tspan fill="#64748B">~{nfmt(n.rows ?? null)} rows</tspan></text>
                {warn > 0 && (
                  <g transform={`translate(${BOX_W - 12} 0)`}><circle r={9} fill="#D97706" stroke="#FFFFFF" strokeWidth={1.5} />
                    <text y={3.5} fontSize={10} fontWeight={700} fill="#FFFFFF" textAnchor="middle">{warn > 9 ? '9+' : warn > 1 ? warn : '!'}</text></g>)}
                <title>{[n.op, n.object, ...n.warnings].filter(Boolean).join('\n')}</title>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}

function PlanProperties({ n, nodes }: { n: PNode; nodes: PNode[] }) {
  const rows: [string, React.ReactNode][] = [
    ['Operator', n.op], ['Object', n.object ?? '—'], ['Estimated rows', num(n.rows)], ['Subtree cost', num(n.cost)],
    ['Operator cost', n.pct_cost != null ? `${n.pct_cost}% of plan` : '—'], ['Children', nodes.filter((x) => x.parent === n.id).length],
    ['Node id', n.id], ['Warnings', n.warnings.length ? <ul className="m-0 pl-4">{n.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul> : 'None'],
  ];
  return (
    <table className="w-full text-[11.5px]" aria-label="Operator properties">
      <tbody>{rows.map(([k, v]) => (
        <tr key={k} className="border-t border-[#F1F3F7] align-top"><th scope="row" className="py-1 pr-2 text-left font-medium text-[#64748B]">{k}</th>
          <td className="py-1 text-[#0F172A] break-words">{v}</td></tr>))}</tbody>
    </table>
  );
}

export function PlanViewer({ connId, queryId, onClose }: { connId: number; queryId?: string; onClose: () => void }) {
  const [text, setText] = useState('');
  const [mode, setMode] = useState<'diagram' | 'tree'>('diagram');
  const [sel, setSel] = useState<number | null>(null);
  const plan = useMutation({ mutationFn: (b: { query_id?: string; query?: string }) => dbHealthApi.plan(connId, b).then((r) => r.data), onSuccess: () => setSel(null) });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (queryId) plan.mutate({ query_id: queryId }); }, [queryId]);
  const p = plan.data as (PlanResult & { summary?: PlanSummary }) | undefined;
  const nodes = (p?.nodes ?? []) as PNode[];
  const s = p?.summary;
  const picked = nodes.find((n) => n.id === sel);
  const warned = nodes.filter((n) => n.warnings.length);
  const kids = (id: number | null) => nodes.filter((n) => n.parent === id);
  const Tree = ({ parent, depth }: { parent: number | null; depth: number }) => (
    <>{kids(parent).map((n) => (
      <li key={n.id} className="border-t border-[#F1F3F7] py-1" style={{ paddingLeft: depth * 16 }}>
        <span className="font-medium text-[#0F172A]">{n.op}</span>
        {n.object && <span className="text-[#475569]"> on <b className="font-medium">{n.object}</b></span>}
        <span className="text-[#64748B]"> · ~{nfmt(n.rows ?? null)} rows{n.cost != null ? ` · cost ${nfmt(Math.round(Number(n.cost) * 100) / 100)}` : ''}{n.pct_cost != null ? ` (${n.pct_cost}%)` : ''}</span>
        {n.warnings.map((w, i) => <span key={i} className="ml-2 rounded bg-[#FEF4E4] px-1.5 text-[11px] text-[#92400E]">{w}</span>)}
        <ul className="m-0 list-none p-0"><Tree parent={n.id} depth={depth + 1} /></ul>
      </li>))}</>
  );
  const tile = (label: string, v: React.ReactNode, bad?: boolean) => (
    <div className="min-w-0 rounded-[8px] border border-[#E2E8F0] px-2 py-1"><div className="text-[10.5px] text-[#64748B]">{label}</div>
      <div className={`text-[12.5px] font-semibold tabular-nums ${bad ? 'text-[#D97706]' : 'text-[#0F172A]'}`}>{v}</div></div>);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <div role="dialog" aria-label="Query plan" className="max-h-[92vh] w-full max-w-[1120px] overflow-y-auto rounded-[14px] bg-white p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-2 flex items-center gap-2">
          <h2 className="m-0 flex-1 !text-[15px] font-semibold">Query plan</h2>
          <button type="button" aria-label="Close" onClick={onClose}><X size={16} /></button>
        </div>
        <p className="m-0 mb-3 text-[12px] text-[#64748B]">The database estimates or reuses a plan; the query itself is never run.</p>
        <form className="mb-3 flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); plan.mutate({ query: text }); }}>
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} aria-label="SELECT statement to explain"
            placeholder="Or paste a SELECT statement to explain…" className="rounded-[8px] border border-[#D7DCE3] p-2 font-mono text-[12px]" />
          <span><button type="submit" className={btn} disabled={!text.trim() || plan.isPending}>Explain this query</button></span>
        </form>
        {plan.isPending && <Loading rows={3} />}
        {plan.isError && <p role="alert" className="m-0 text-[12.5px] text-[#991B1B]">{errText(plan.error)}</p>}
        {p && (
          <>
            <p className="m-0 mb-2 flex items-center gap-2 text-[11.5px] text-[#64748B]">Source: {p.source}
              <SavePlanButton connId={connId} queryId={plan.variables?.query_id} query={plan.variables?.query} /></p>
            {s && (
              <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8">
                {tile('Estimated cost', num(s.total_cost))}{tile('Estimated rows', num(s.est_rows))}{tile('Operators', s.operators)}
                {tile('Warnings', s.warnings, s.warnings > 0)}{tile('Scans / seeks', `${s.scans} / ${s.seeks}`, s.scans > s.seeks)}
                {tile('Parallel', s.parallel ? 'Yes' : 'No')}
                {tile('Memory grant', s.memory_grant_kb != null ? `${nfmt(Math.round(s.memory_grant_kb / 1024))} MB` : '—')}
                {tile('Top operator', <span className="block truncate" title={s.top_operator ?? ''}>{s.top_operator ?? '—'}</span>)}
              </div>)}
            <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_280px]">
              <div className="min-w-0">
                <div className="mb-2 flex items-center gap-2">
                  <h3 className="m-0 flex-1 !text-[13px] font-semibold">Plan</h3>
                  <span role="group" aria-label="Plan view" className="flex gap-1">
                    {(['diagram', 'tree'] as const).map((m) => (
                      <button key={m} type="button" aria-pressed={mode === m} className={`${btn} ${mode === m ? '!border-[#28578F] !bg-[#EAF1F9]' : ''}`}
                        onClick={() => setMode(m)}>{m === 'diagram' ? 'Diagram' : 'Tree'}</button>))}
                  </span>
                </div>
                {mode === 'diagram' ? <PlanDiagram nodes={nodes} engine={p.engine} selected={sel} onSelect={setSel} />
                  : <ul className="m-0 list-none p-0 text-[12.5px]"><Tree parent={null} depth={0} /></ul>}
              </div>
              <aside className="flex min-w-0 flex-col gap-3" aria-label="Plan details">
                <section>
                  <h3 className="m-0 mb-1 !text-[13px] font-semibold">What to look at</h3>
                  <ul className="m-0 pl-4 text-[12px] text-[#334155]">{p.insights.map((x, i) => <li key={i} className="mb-0.5">{x}</li>)}</ul>
                </section>
                {warned.length > 0 && (
                  <section>
                    <h3 className="m-0 mb-1 !text-[13px] font-semibold">Warnings ({warned.reduce((a, n) => a + n.warnings.length, 0)})</h3>
                    <ul className="m-0 list-none p-0 text-[12px]">{warned.map((n) => (
                      <li key={n.id} className="border-t border-[#F1F3F7] py-1">
                        <button type="button" className="text-left text-[#28578F] hover:underline" onClick={() => { setSel(n.id); setMode('diagram'); }}>
                          {n.op}{n.object ? ` [${n.object}]` : ''}</button>
                        <ul className="m-0 pl-4 text-[#92400E]">{n.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
                      </li>))}</ul>
                  </section>)}
                <section>
                  <h3 className="m-0 mb-1 !text-[13px] font-semibold">Properties</h3>
                  {picked ? <PlanProperties n={picked} nodes={nodes} /> : <p className="m-0 text-[12px] text-[#64748B]">Select an operator in the diagram.</p>}
                </section>
              </aside>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/* ─── Deadlock view ─────────────────────────────────────────────────── */

export function DeadlockView({ deadlocks }: { deadlocks: Deadlock[] }) {
  if (!deadlocks?.length) return null;
  return (
    <div className="mt-2 flex flex-col gap-3">
      {deadlocks.slice(0, 5).map((d, i) => <DeadlockGraph key={i} d={d} />)}
      {deadlocks.length > 5 && <p className="m-0 text-[11.5px] text-[#64748B]">+{deadlocks.length - 5} more</p>}
    </div>
  );
}

function DeadlockGraph({ d }: { d: Deadlock }) {
  const procs = d.processes ?? [];
  const res = d.resources ?? [];
  const H = Math.max(procs.length, res.length, 1) * 74 + 20;
  const py = (i: number) => 20 + i * 74;
  const edges: { p: number; r: number; kind: 'holds' | 'waits' }[] = [];
  res.forEach((r, ri) => {
    procs.forEach((p, pi) => {
      const has = (x: string | string[] | undefined) => (Array.isArray(x) ? x : x != null ? [x] : []).map(String).includes(String(p.id));
      const held = has(r.held_by) || String(p.holds ?? '').includes(r.name ?? '\u0000');
      const wait = has(r.waited_by) || String(p.waits_for ?? '').includes(r.name ?? '\u0000');
      if (held) edges.push({ p: pi, r: ri, kind: 'holds' });
      if (wait) edges.push({ p: pi, r: ri, kind: 'waits' });
    });
  });
  return (
    <figure className="m-0 rounded-[10px] border border-[#EEF1F5] p-2">
      <figcaption className="mb-1 text-[11.5px] text-[#475569]">Deadlock{d.time ? ` at ${/(Z|[+-]\d\d:?\d\d)$/.test(d.time) ? new Date(d.time).toLocaleString() : `${d.time} (server time)`}` : ''}
        {d.victim ? <> · victim <b>{d.victim}</b> (rolled back)</> : null}</figcaption>
      <svg viewBox={`0 0 640 ${H}`} className="w-full" role="img" aria-label="Deadlock graph: sessions on the left, locked objects on the right">
        <defs><marker id="dl-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#B91C1C" /></marker></defs>
        {edges.map((e, i) => (
          <line key={i} x1={230} y1={py(e.p) + 26} x2={400} y2={py(e.r) + 26}
            stroke={e.kind === 'holds' ? '#16A34A' : '#B91C1C'} strokeWidth={2} strokeDasharray={e.kind === 'waits' ? '6 4' : undefined}
            markerEnd={e.kind === 'waits' ? 'url(#dl-arrow)' : undefined} />))}
        {procs.map((p, i) => {
          const victim = d.victim != null && p.id === d.victim;
          return (
            <g key={p.id ?? i} transform={`translate(10 ${py(i)})`}>
              <rect width={220} height={52} rx={8} fill={victim ? '#FDECEC' : '#F8FAFC'} stroke={victim ? '#B91C1C' : '#CBD5E1'} />
              <text x={8} y={18} fontSize={12} fontWeight={600} fill="#0F172A">Session {p.id}{victim ? ' (victim)' : ''}</text>
              <text x={8} y={34} fontSize={10.5} fill="#475569">{[p.login, p.database].filter(Boolean).join(' · ').slice(0, 34)}</text>
              <text x={8} y={47} fontSize={10} fill="#64748B" fontFamily="monospace">{(p.query ?? '').slice(0, 36)}</text>
              <title>{p.query ?? ''}</title>
            </g>
          );
        })}
        {res.map((r, i) => (
          <g key={i} transform={`translate(400 ${py(i)})`}>
            <rect width={230} height={52} rx={8} fill="#EEF2FF" stroke="#A5B4FC" />
            <text x={8} y={20} fontSize={12} fontWeight={600} fill="#1E1B4B">{(r.name ?? 'lock').slice(0, 30)}</text>
            <text x={8} y={38} fontSize={10.5} fill="#475569">{r.mode ? `mode ${r.mode}` : ''}</text>
            <title>{r.name ?? ''}</title>
          </g>))}
      </svg>
      <p className="m-0 text-[11px] text-[#64748B]"><span className="text-[#16A34A]">solid green</span> = holds the lock · <span className="text-[#B91C1C]">dashed red</span> = waits for it</p>
      <DeadlockFindings d={d} />
    </figure>
  );
}

const ids = (x: unknown) => (Array.isArray(x) ? x : x != null && x !== '' ? [x] : []).map(String);

/** Who waits for what, the cycle from the victim, and what usually fixes it. Derived only from the graph. */
function DeadlockFindings({ d }: { d: Deadlock }) {
  const procs = d.processes ?? [], res = d.resources ?? [];
  const holders = (r: Deadlock['resources'][number]) => new Set([...ids(r.held_by), ...procs.filter((p) => r.name && ids(p.holds).includes(r.name)).map((p) => String(p.id))]);
  const waiters = (r: Deadlock['resources'][number]) => new Set([...ids(r.waited_by), ...procs.filter((p) => r.name && ids(p.waits_for).includes(r.name)).map((p) => String(p.id))]);
  const edges = res.flatMap((r) => Array.from(waiters(r)).flatMap((w) => Array.from(holders(r)).filter((h) => h !== w).map((h) => ({ w, h, r }))));
  if (!edges.length && !res.length) return null;
  const cycle: typeof edges = [];
  const seen = new Set<string>();
  for (let cur = d.victim != null ? String(d.victim) : edges[0]?.w; cur && !seen.has(cur);) {
    seen.add(cur);
    const e = edges.find((x) => x.w === cur);
    if (!e) break;
    cycle.push(e);
    cur = e.h;
  }
  const objs = Array.from(new Set(res.map((r) => r.name).filter((n): n is string => !!n)));
  const modes = Array.from(new Set(res.map((r) => r.mode).filter((m): m is string => !!m)));
  const sAndX = modes.some((m) => /^S|IS/.test(m)) && modes.some((m) => /X|U/.test(m));
  const advice = [
    objs.length > 1 ? `Access ${objs.slice(0, 3).join(', ')} in the same order in every transaction (e.g. always ${objs[0]} before ${objs[1]}).`
      : 'Make every transaction take its locks in the same order.',
    'Keep transactions short: commit sooner and never wait on users or slow calls while locks are held.',
    objs.length ? `Index (or cover) the WHERE / JOIN columns used on ${objs.slice(0, 3).join(', ')}: a scan locks far more rows than a seek.` : null,
    sAndX ? 'Readers block writers here (shared vs exclusive): row versioning (READ_COMMITTED_SNAPSHOT / SNAPSHOT isolation on SQL Server) removes the shared locks, where reading the last committed version is acceptable.' : null,
    'Let the application retry the victim on the deadlock error (1205, 40P01, 1213, ORA-00060).',
  ].filter((x): x is string => !!x);
  return (
    <section aria-label="Deadlock findings" className="mt-2 rounded-[8px] bg-[#F8FAFC] p-2 text-[12px] text-[#334155]">
      <h4 className="m-0 mb-1 !text-[12.5px] font-semibold text-[#0F172A]">Findings</h4>
      <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        <dt className="text-[#64748B]">Victim</dt><dd className="m-0">{d.victim ? `Session ${d.victim} (rolled back)` : 'not reported'}</dd>
        <dt className="text-[#64748B]">Cycle</dt>
        <dd className="m-0">{cycle.length ? <ol className="m-0 pl-4">{cycle.map((e, i) => (
          <li key={i}>Session <b>{e.w}</b> waits for <b>{e.r.name ?? 'a lock'}</b>{e.r.mode ? ` (${e.r.mode})` : ''} held by session <b>{e.h}</b></li>))}</ol>
          : 'not enough detail in the graph'}</dd>
        <dt className="text-[#64748B]">Objects</dt><dd className="m-0 break-words">{objs.join(', ') || '—'}</dd>
        <dt className="text-[#64748B]">Lock modes</dt><dd className="m-0">{modes.join(', ') || '—'}</dd>
      </dl>
      <h4 className="m-0 mb-0.5 mt-2 !text-[12.5px] font-semibold text-[#0F172A]">What to do</h4>
      <ul className="m-0 pl-4">{advice.map((a, i) => <li key={i}>{a}</li>)}</ul>
    </section>
  );
}

/* ─── Investigate a check ───────────────────────────────────────────── */

export function Investigate({ runId, checkKey, onClose, onSuggest }: { runId: number; checkKey: string; onClose: () => void; onSuggest?: (a: { action: string; target: string }) => void }) {
  const q = useQuery({ queryKey: ['db-health', 'investigate', runId, checkKey],
    queryFn: () => dbHealthApi.investigate(runId, checkKey).then((r) => r.data), staleTime: Infinity });
  const d = q.data;
  return (
    <div className="mt-2 rounded-[10px] border border-[#C7D2FE] bg-[#F5F7FF] p-3 text-[12.5px] text-[#1E293B]" role="region" aria-label="Investigation">
      <div className="mb-1 flex items-center gap-2">
        <Sparkles size={14} aria-hidden className="text-[#4F46E5]" />
        <b className="flex-1">Investigation{d ? (d.source === 'ai' ? ' (AI, from the evidence below)' : ' (rule-based)') : ''}</b>
        <button type="button" aria-label="Close investigation" onClick={onClose}><X size={14} /></button>
      </div>
      {q.isLoading ? <Loading rows={2} /> : q.isError ? <p role="alert" className="m-0 text-[#991B1B]">{errText(q.error)}</p> : d && (
        <dl className="m-0 grid grid-cols-[90px_1fr] gap-x-2 gap-y-1">
          <dt className="font-semibold">Problem</dt><dd className="m-0">{d.problem}</dd>
          <dt className="font-semibold">Likely cause</dt><dd className="m-0">{d.cause}</dd>
          <dt className="font-semibold">Fix</dt><dd className="m-0">{d.fix}</dd>
          <dt className="font-semibold">Evidence</dt><dd className="m-0"><ul className="m-0 pl-4">{d.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul></dd>
          {!!d.suggested_actions?.length && onSuggest && <>
            <dt className="font-semibold">Suggested action</dt>
            <dd className="m-0">{d.suggested_actions.map((a, i) => (
              <button key={i} type="button" onClick={() => onSuggest({ action: a.action, target: a.target })}
                className="mr-2 rounded-[7px] border border-[#F3C0BE] bg-white px-2 py-0.5 text-[11.5px] text-[#B42318]">
                {a.action.replace('_', ' ')} {a.target} <span className="text-[#64748B]">({a.why}; you confirm it)</span></button>))}</dd>
          </>}
        </dl>
      )}
    </div>
  );
}

/* ─── Endpoint check form ───────────────────────────────────────────── */

const KINDS: { id: string; label: string; port?: number; host: string }[] = [
  { id: 'http', label: 'Website / API (HTTP)', host: 'URL' },
  { id: 'tcp', label: 'TCP port', host: 'Host or IP' },
  { id: 'ping', label: 'Ping', host: 'Host or IP' },
  { id: 'ftp', label: 'FTP server', port: 21, host: 'Host or IP' },
  { id: 'modbus', label: 'Modbus TCP (OT / PLC, read-only)', port: 502, host: 'Host or IP' },
  { id: 'ipmi', label: 'IPMI / BMC sensors', port: 623, host: 'BMC host or IP' },
  { id: 'zabbix', label: 'Zabbix agent', port: 10050, host: 'Host or IP' },
  { id: 'munin', label: 'Munin node', port: 4949, host: 'Host or IP' },
  { id: 'checkmk', label: 'Check_MK agent', port: 6556, host: 'Host or IP' },
];

export function EndpointForm({ onDone }: { onDone: (connectionId?: number) => void }) {
  const qc = useQueryClient();
  const [kind, setKind] = useState('http');
  const [name, setName] = useState('');
  const [target, setTarget] = useState('');
  const [port, setPort] = useState('');
  const [opt, setOpt] = useState<Record<string, string>>({});
  const k = KINDS.find((x) => x.id === kind)!;
  const extra: Record<string, unknown> = {};
  if (kind === 'modbus') Object.assign(extra, { modbus_unit: Number(opt.unit || 1), modbus_address: Number(opt.address || 0), modbus_count: Number(opt.count || 4) });
  if (kind === 'zabbix' && opt.keys) extra.zabbix_keys = opt.keys.split(',').map((x) => x.trim()).filter(Boolean);
  if (kind === 'ftp' && opt.ftp_login) extra.ftp_login = true;
  const add = useMutation({
    mutationFn: () => dbHealthApi.addEndpoint({ name, kind, target, port: port ? Number(port) : undefined, extra,
      ...(kind === 'ipmi' ? { ipmi_user: opt.ipmi_user, ipmi_pass: opt.ipmi_pass } : {}) }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ['db-health'] }); onDone((r?.data as { connection_id?: number } | undefined)?.connection_id); },
  });
  const inp = 'h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12.5px]';
  const o = (key: string, label: string, props: Record<string, unknown> = {}) => (
    <label className="flex flex-col gap-1">{label}<input value={opt[key] ?? ''} onChange={(e) => setOpt((p) => ({ ...p, [key]: e.target.value }))} className={inp} {...props} /></label>);
  return (
    <form className="flex flex-wrap items-end gap-2 text-[12.5px]" onSubmit={(e) => { e.preventDefault(); add.mutate(); }} aria-label="Add endpoint check">
      <label className="flex flex-col gap-1">Type
        <select value={kind} onChange={(e) => { setKind(e.target.value); setPort(''); setOpt({}); }} className={inp}>
          {KINDS.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
        </select></label>
      <label className="flex flex-col gap-1">Name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="Customer portal" className={inp} /></label>
      <label className="flex min-w-[220px] flex-1 flex-col gap-1">{k.host}
        <input required value={target} onChange={(e) => setTarget(e.target.value)} placeholder={kind === 'http' ? 'https://portal.example.com/health' : 'db-01.corp.local'} className={inp} /></label>
      {kind !== 'http' && kind !== 'ping' && <label className="flex flex-col gap-1">Port<input required={kind === 'tcp'} type="number" min={1} max={65535} value={port}
        placeholder={k.port ? String(k.port) : ''} onChange={(e) => setPort(e.target.value)} className={`${inp} w-[90px]`} /></label>}
      {kind === 'modbus' && <>{o('unit', 'Unit id', { type: 'number', placeholder: '1' })}{o('address', 'Start register', { type: 'number', placeholder: '0' })}{o('count', 'Registers', { type: 'number', placeholder: '4' })}</>}
      {kind === 'zabbix' && o('keys', 'Item keys (optional, comma separated)', { placeholder: 'agent.ping, system.cpu.load[all,avg1]' })}
      {kind === 'ipmi' && <>{o('ipmi_user', 'BMC user', { required: true })}{o('ipmi_pass', 'BMC password', { required: true, type: 'password' })}</>}
      {kind === 'ftp' && <label className="flex items-center gap-1"><input type="checkbox" checked={!!opt.ftp_login} onChange={(e) => setOpt((p) => ({ ...p, ftp_login: e.target.checked ? '1' : '' }))} />try anonymous login</label>}
      <button type="submit" disabled={add.isPending} className="h-8 rounded-[8px] bg-[#28578F] px-4 font-semibold text-white disabled:opacity-60">{add.isPending ? 'Checking…' : 'Add and check'}</button>
      {kind === 'ipmi' && <span className="w-full text-[11.5px] text-[#64748B]">Needs ipmitool on the CAIVA server; only sensor readings are requested, never power commands. The password is stored encrypted.</span>}
      {kind === 'modbus' && <span className="w-full text-[11.5px] text-[#64748B]">Read-only (function 3, read holding registers). CAIVA never writes to a PLC.</span>}
      {add.isError && <span role="alert" className="w-full text-[12px] text-[#991B1B]">{errText(add.error)}</span>}
    </form>
  );
}

/* ─── Remediation actions (off by default, confirmed, logged) ───────── */

export function ActionsPanel({ connId, connName, preset, onDone }: {
  connId: number; connName: string; preset?: { action: string; target: string } | null; onDone?: () => void;
}) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['db-health', 'actions', connId], queryFn: () => dbHealthApi.actions(connId).then((r) => r.data) });
  const [action, setAction] = useState(preset?.action ?? '');
  const [target, setTarget] = useState(preset?.target ?? '');
  const [confirm, setConfirm] = useState('');
  useEffect(() => { if (preset) { setAction(preset.action); setTarget(preset.target); } }, [preset]);
  const run = useMutation({
    mutationFn: () => dbHealthApi.runAction(connId, { action, target, confirm }).then((r) => r.data),
    onSuccess: () => { setConfirm(''); qc.invalidateQueries({ queryKey: ['db-health'] }); onDone?.(); },
  });
  const d = q.data;
  if (!d || !d.available.length) return null;
  const inp = 'h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12.5px]';
  return (
    <details className="group mt-3 rounded-[12px] border border-[#F3C0BE] bg-white px-4 py-3 open:pb-4" open={!!preset} data-export-hide>
      <summary className="flex cursor-pointer list-none items-center gap-2 text-[13px] font-semibold text-[#B42318] [&::-webkit-details-marker]:hidden"><span aria-hidden className="transition-transform group-open:rotate-90">›</span>Actions (change the database)</summary>
      {!d.enabled ? (
        <p className="m-0 mt-2 text-[12px] text-[#64748B]">Switched off for this login. An administrator can switch actions on in <b>Schedule and thresholds</b>.
          Everything else on this page is read-only.</p>
      ) : (
        <form className="mt-2 flex flex-col gap-2 text-[12.5px]" onSubmit={(e) => { e.preventDefault(); run.mutate(); }}>
          <p className="m-0 text-[11.5px] text-[#64748B]">These change the target and are logged. The monitoring login needs the matching right (e.g. Postgres pg_signal_backend).</p>
          <label className="flex flex-wrap items-center gap-2">Action
            <select value={action} onChange={(e) => setAction(e.target.value)} className={inp} required>
              <option value="">Choose…</option>
              {d.available.map((a) => <option key={a.action} value={a.action}>{a.label}</option>)}
            </select>
            <span className="text-[11.5px] text-[#64748B]">{d.available.find((a) => a.action === action)?.description}</span>
          </label>
          <label className="flex flex-wrap items-center gap-2">Target
            <input value={target} onChange={(e) => setTarget(e.target.value)} required className={inp}
              placeholder={action === 'start_job' ? 'Agent job name' : action === 'kill_session' && connName ? 'session id (Oracle: sid,serial#)' : 'session / process id'} /></label>
          <label className="flex flex-wrap items-center gap-2">Type <b>{connName}</b> to confirm
            <input value={confirm} onChange={(e) => setConfirm(e.target.value)} required className={inp} aria-label="Confirmation" /></label>
          <span><button type="submit" disabled={run.isPending || confirm !== connName || !action || !target}
            className="h-8 rounded-[8px] bg-[#B42318] px-4 font-semibold text-white disabled:opacity-50">{run.isPending ? 'Running…' : 'Run action'}</button></span>
          {run.isError && <span role="alert" className="text-[12px] text-[#991B1B]">{errText(run.error)}</span>}
          {run.data && <span role="status" className={`text-[12px] ${run.data.ok ? 'text-[#166534]' : 'text-[#991B1B]'}`}>{run.data.ok ? 'Done: ' : 'Refused by the database: '}{run.data.result}</span>}
        </form>
      )}
      {!!d.log.length && (
        <div className="mt-3">
          <h4 className="m-0 mb-1 text-[12px] font-semibold">Action history</h4>
          <ul className="m-0 list-none p-0 text-[11.5px] text-[#475569]">{d.log.slice(0, 10).map((l, i) => (
            <li key={i} className="border-t border-[#F1F3F7] py-1">{new Date(l.at).toLocaleString()} · {l.by} · {l.action} {l.target} · <span className={l.ok ? 'text-[#166534]' : 'text-[#991B1B]'}>{l.result}</span></li>))}</ul>
        </div>
      )}
    </details>
  );
}
