'use client';

/** Performance tab (first tab of DB & Device Health): one toolbar (server, range, Live, Open checks), a row of
 * KPI tiles with sparklines, then same-size chart cards two per row. ?server=<id> holds the selection.
 * Data: GET /db-health/fleet (server list, status) and /connections/{id}/perf (series). */
import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ArrowUpRight, Check, ChevronDown, RefreshCw, Search, Server, X } from 'lucide-react';
import { dbHealthApi, ENGINE_LABEL, type FleetItem, type PerfPoint, type RunningQuery } from '@/lib/dbHealthApi';
import { usePermissions } from '@/hooks/usePermissions';
import { CARD_SHADOW, Empty, Pill, Skel, fmtWhen, utc } from '../dashboard/_components/kit';
import { STATUS } from './_shared';
import { PerfControls, PerfGrid, errText, httpStatus, num, usePerf } from './_perf';

const card = `rounded-[14px] border border-[#E2E5EC] bg-white ${CARD_SHADOW}`;
const RANK: Record<string, number> = { error: 0, crit: 1, warn: 2, ok: 3, n_a: 4, none: 5 };
const rank = (i: FleetItem) => (!i.online && i.status !== 'none' ? 0 : RANK[i.status] ?? 5);
const PERF_ENGINES = ['postgres_sql', 'mssql_sql', 'mysql_sql'];
const OFFLINE = { label: 'Offline', c: '#DC2626', ink: '#991B1B', bg: '#FDECEC' };
const tone = (i: FleetItem) => (!i.online && i.status !== 'none' ? OFFLINE : STATUS[i.status === 'none' ? 'never' : i.status]);

export function PerformanceTab({ selected, onSelect, onOpen }: { selected: number | null; onSelect: (id: number) => void; onOpen: (id: number) => void }) {
  const q = useQuery({ queryKey: ['db-health', 'fleet'], queryFn: () => dbHealthApi.fleet().then((r) => r.data), refetchInterval: 60000 });
  const servers = useMemo(() => (q.data?.items ?? []).filter((i) => PERF_ENGINES.includes(i.engine))
    .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)), [q.data]);
  // default: the first reachable server (an offline one has nothing new to chart)
  const cur = servers.find((i) => i.id === selected) ?? servers.find((i) => i.online) ?? servers[0];

  if (q.isLoading) return <div className="flex flex-col gap-4"><Skel h={64} /><Skel h={96} /><Skel h={260} /></div>;
  if (q.isError) return <section className={`${card} p-4`}><p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p></section>;
  if (!servers.length || !cur) return (
    <section className={`${card} p-5`}><Empty title="No database servers to chart yet"
      body="Performance charts cover PostgreSQL, SQL Server and MySQL / MariaDB. Save a read-only monitoring login in Asset Discovery; charts start with its first check."
      href="/asset-discovery?tab=connections" cta="Add a database login" /></section>);
  return <ServerPerformance key={cur.id} cur={cur} servers={servers} onSelect={onSelect} onOpen={onOpen} />;
}

function ServerPerformance({ cur, servers, onSelect, onOpen }: { cur: FleetItem; servers: FleetItem[]; onSelect: (id: number) => void; onOpen: (id: number) => void }) {
  const { hasPermission } = usePermissions();
  const offline = !cur.online && cur.status !== 'none';
  const canRun = hasPermission('compliance:discover:execute');
  const p = usePerf(cur.id, canRun && cur.online);
  const [spike, setSpike] = useState<string | null>(null);
  const last = utc(cur.tiles.sampled_at ?? cur.last_check);
  return (
    <div className="flex flex-col gap-4">
      {/* toolbar: which server, how far back, live, drill-down */}
      <section className={`${card} flex flex-wrap items-center gap-x-4 gap-y-3 px-4 py-3`} aria-label="Server and time range">
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <ServerPicker cur={cur} servers={servers} onSelect={onSelect} />
          <p className="m-0 hidden min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-[#64748B] md:flex">
            <Pill tone={tone(cur)} />
            {last && <span>last sample {fmtWhen(last)}</span>}
          </p>
        </div>
        <PerfControls p={p} compact />
        <button type="button" onClick={() => onOpen(cur.id)}
          className="inline-flex h-8 items-center gap-1.5 rounded-[9px] bg-[#28578F] px-3 text-[12px] font-semibold text-white hover:bg-[#1F4573]"
          title="Health checks, slow queries, plans, alerts and settings">
          Open checks <ArrowUpRight size={13} aria-hidden /></button>
      </section>

      {offline && <p role="alert" className="m-0 rounded-[10px] border border-[#F7C4C4] bg-[#FEF2F2] px-4 py-2.5 text-[12.5px] text-[#991B1B]">
        <b>Offline.</b> The last check could not connect, so no new samples are coming in. Older samples are shown below; Open checks shows the error.</p>}
      {p.msg && <p role="alert" className="m-0 rounded-[10px] bg-[#FEF4E4] px-4 py-2.5 text-[12.5px] text-[#92400E]">{p.msg}</p>}

      <Kpis cur={cur} points={p.q.data?.points ?? []} />

      <section aria-label={`${cur.name} charts`} className="flex flex-col gap-2">
        <p className="m-0 text-[11.5px] text-[#94A3B8]">Tip: click any point on a chart to see which queries ran at that time.</p>
        <PerfGrid p={p} engine={cur.engine} onPick={setSpike} />
      </section>
      {cur.online && canRun && <RunningNow connId={cur.id} live={p.live} />}
      {spike && <SpikeQueries connId={cur.id} t={spike} onClose={() => setSpike(null)} />}
    </div>
  );
}

type Lvl = 'ok' | 'warn' | 'crit' | 'none';
const LVL: Record<Lvl, { line: string; ink: string }> = {
  ok: { line: '#28578F', ink: '#0F172A' }, none: { line: '#94A3B8', ink: '#0F172A' },
  warn: { line: '#D97706', ink: '#92400E' }, crit: { line: '#DC2626', ink: '#991B1B' },
};
const lvl = (v: number | null | undefined, warn: number, crit: number, lowIsBad = false): Lvl =>
  v == null ? 'none' : lowIsBad ? (v <= crit ? 'crit' : v <= warn ? 'warn' : 'ok') : v >= crit ? 'crit' : v >= warn ? 'warn' : 'ok';

/** Six headline numbers, each with a sparkline of the selected range. Falls back to the fleet card values. */
function Kpis({ cur, points }: { cur: FleetItem; points: PerfPoint[] }) {
  const t = cur.tiles;
  const cpuOf = (p: PerfPoint) => (p.cpu_sql == null && p.cpu_other == null ? p.cpu_host : (p.cpu_sql ?? 0) + (p.cpu_other ?? 0));
  const series = (f: (p: PerfPoint) => number | null | undefined) => points.map((p) => ({ v: f(p) ?? null }));
  const lastOf = (f: (p: PerfPoint) => number | null | undefined) => { for (let i = points.length - 1; i >= 0; i--) { const v = f(points[i]); if (v != null) return v; } return null; };
  const gb = (mb: number | null | undefined) => (mb == null ? null : `${num(mb / 1024)} GB`);
  const cpu = lastOf(cpuOf) ?? t.cpu.value;
  const mem = lastOf((p) => p.mem_used_pct) ?? t.memory.pct;
  const memLast = [...points].reverse().find((p) => p.mem_total_mb != null);
  const sess = lastOf((p) => p.active_sessions) ?? t.sessions.active;
  const blocked = lastOf((p) => p.blocked) ?? t.blocking.now ?? t.blocking.value;
  const tps = lastOf((p) => p.tps);
  const hit = lastOf((p) => p.cache_hit_pct) ?? t.memory.cache_hit_pct ?? null;
  const bp = lastOf((p) => p.bp_mb) ?? t.memory.bp_mb ?? null;
  const tiles: { label: string; value: string; sub: string; level: Lvl; data: { v: number | null }[]; max?: number }[] = [
    { label: 'CPU', value: cpu == null ? '—' : `${num(cpu, 0)}%`, level: lvl(cpu, 75, 90), data: series(cpuOf), max: 100,
      sub: t.cpu.sql != null ? `SQL ${num(t.cpu.sql, 0)}% · other ${num(t.cpu.other, 0)}%` : cpu != null ? 'host, all processes' : 'needs a host login' },
    { label: 'Memory', value: mem == null ? '—' : `${num(mem, 0)}%`, level: lvl(mem, 90, 97), data: series((p) => p.mem_used_pct), max: 100,
      sub: memLast ? `${gb(memLast.mem_used_mb)} of ${gb(memLast.mem_total_mb)}` : t.memory.total_mb != null ? `${gb(t.memory.used_mb)} of ${gb(t.memory.total_mb)}` : 'not reported' },
    { label: 'Active sessions', value: sess == null ? '—' : num(sess, 0), level: 'ok', data: series((p) => p.active_sessions),
      sub: t.sessions.total != null ? `of ${num(t.sessions.total, 0)} connected` : 'running queries now' },
    { label: 'Blocked sessions', value: blocked == null ? '—' : num(blocked, 0), level: lvl(blocked, 1, 5), data: series((p) => p.blocked),
      sub: t.blocking.max_wait_s ? `longest wait ${num(t.blocking.max_wait_s, 0)} s` : 'waiting on a lock' },
    { label: 'Transactions / s', value: tps == null ? '—' : num(tps, 1), level: 'ok', data: series((p) => p.tps), sub: 'commits and rollbacks' },
    { label: 'Cache hit', value: hit == null ? '—' : `${num(hit, 1)}%`, level: lvl(hit, 95, 90, true), data: series((p) => p.cache_hit_pct),
      sub: bp != null ? `buffer pool ${gb(bp)}` : 'reads served from memory' },
  ];
  return (
    <section className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6" aria-label="Key figures">
      {tiles.map((k) => {
        const c = LVL[k.level];
        return (
          <div key={k.label} className={`${card} flex min-w-0 flex-col overflow-hidden px-4 py-3`}>
            <p className="m-0 flex items-center gap-1.5 text-[11.5px] font-medium text-[#64748B]">
              {k.level === 'warn' || k.level === 'crit' ? <i aria-hidden className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: c.line }} /> : null}{k.label}</p>
            <p className="m-0 mt-1 text-[24px] font-semibold leading-none tabular-nums" style={{ color: c.ink }}>{k.value}</p>
            <p className="m-0 mt-1.5 truncate text-[11px] text-[#94A3B8]" title={k.sub}>{k.sub}</p>
          </div>);
      })}
    </section>
  );
}

const DOT = (i: FleetItem) => (!i.online && i.status !== 'none' ? '#DC2626' : ({ crit: '#DC2626', error: '#DC2626', warn: '#D97706', ok: '#16A34A' } as Record<string, string>)[i.status] ?? '#94A3B8');

/** Server switcher: a button (status dot, name, engine and host) that opens a searchable list. */
function ServerPicker({ cur, servers, onSelect }: { cur: FleetItem; servers: FleetItem[]; onSelect: (id: number) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const [hi, setHi] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const list = servers.filter((s) => `${s.name} ${s.host} ${ENGINE_LABEL[s.engine] ?? s.engine}`.toLowerCase().includes(q.trim().toLowerCase()));
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open]);
  useEffect(() => { if (open) { setQ(''); setHi(Math.max(0, servers.findIndex((s) => s.id === cur.id))); } }, [open, servers, cur.id]);
  const pick = (id: number) => { onSelect(id); setOpen(false); };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') setOpen(false);
    else if (e.key === 'ArrowDown') { e.preventDefault(); setHi((h) => Math.min(list.length - 1, h + 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi((h) => Math.max(0, h - 1)); }
    else if (e.key === 'Enter' && list[hi]) { e.preventDefault(); pick(list[hi].id); }
  };
  const statusText = (s: FleetItem) => (!s.online && s.status !== 'none' ? 'Offline' : STATUS[s.status === 'none' ? 'never' : s.status].label);
  return (
    <div ref={root} className="relative min-w-0" onKeyDown={onKey}>
      <button type="button" aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className={`group flex min-w-0 max-w-[460px] items-center gap-3 rounded-[12px] border py-1.5 pl-1.5 pr-3 text-left transition-colors ${open ? 'border-[#28578F] bg-[#F5F9FD] ring-2 ring-[#28578F]/15' : 'border-[#E2E5EC] bg-white hover:border-[#BFD3EA] hover:bg-[#F8FAFC]'}`}>
        <span aria-hidden className="relative grid h-10 w-10 shrink-0 place-items-center rounded-[10px] bg-[#EAF1F9] text-[#28578F]">
          <Server size={18} />
          <i className="absolute -right-0.5 -top-0.5 h-3 w-3 rounded-full border-2 border-white" style={{ background: DOT(cur) }} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[10.5px] font-medium uppercase tracking-[0.06em] text-[#94A3B8]">Server</span>
          <span className="block truncate text-[15px] font-semibold leading-5 text-[#0F172A]">{cur.name}</span>
          <span className="block truncate text-[11.5px] text-[#64748B]">{ENGINE_LABEL[cur.engine] ?? cur.engine} · {cur.host}</span>
        </span>
        <span className="ml-1 hidden shrink-0 rounded-full bg-[#F1F5F9] px-2 py-0.5 text-[11px] font-medium text-[#475569] sm:inline">{servers.length} servers</span>
        <ChevronDown size={16} aria-hidden className={`shrink-0 text-[#64748B] transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>
      {open && (
        <div className="absolute left-0 top-[calc(100%+6px)] z-40 w-[380px] max-w-[90vw] overflow-hidden rounded-[12px] border border-[#E2E5EC] bg-white shadow-[0_12px_32px_rgba(16,24,40,.16)]">
          <label className="relative block border-b border-[#EEF1F5] p-2">
            <span className="sr-only">Search servers</span>
            <Search size={14} aria-hidden className="absolute left-4 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
            <input autoFocus value={q} onChange={(e) => { setQ(e.target.value); setHi(0); }} placeholder="Search by name, host or engine"
              className="h-9 w-full rounded-[8px] bg-[#F8FAFC] pl-8 pr-2 text-[12.5px] outline-none focus:bg-white focus:ring-2 focus:ring-[#28578F]/20" />
          </label>
          <ul role="listbox" aria-label="Servers" className="m-0 max-h-[320px] list-none overflow-auto p-1.5">
            {list.map((s, i) => {
              const on = s.id === cur.id;
              return (
                <li key={s.id} role="option" aria-selected={on}>
                  <button type="button" onClick={() => pick(s.id)} onMouseEnter={() => setHi(i)}
                    className={`flex w-full items-center gap-3 rounded-[9px] px-2.5 py-2 text-left ${i === hi ? 'bg-[#F1F5F9]' : ''}`}>
                    <i aria-hidden className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: DOT(s) }} />
                    <span className="min-w-0 flex-1">
                      <span className={`block truncate text-[13px] ${on ? 'font-semibold text-[#28578F]' : 'font-medium text-[#0F172A]'}`}>{s.name}</span>
                      <span className="block truncate text-[11.5px] text-[#64748B]">{ENGINE_LABEL[s.engine] ?? s.engine} · {s.host}</span>
                    </span>
                    <span className="shrink-0 text-[11px] text-[#94A3B8]">{statusText(s)}</span>
                    {on ? <Check size={14} aria-hidden className="shrink-0 text-[#28578F]" /> : <span className="w-[14px] shrink-0" />}
                  </button>
                </li>);
            })}
            {!list.length && <li className="px-3 py-4 text-center text-[12px] text-[#64748B]">No server matches &ldquo;{q}&rdquo;.</li>}
          </ul>
        </div>)}
    </div>
  );
}

const fmtDur = (v: number | null) => {
  if (v == null) return '—';
  const s = Math.max(0, v);
  if (s < 60) return `${num(s, 1)} s`;
  const w = Math.round(s);
  return w < 3600 ? `${Math.floor(w / 60)} m ${w % 60} s` : `${num(s / 3600, 1)} h`;
};
const isIdleTx = (r: RunningQuery) => (r.state ?? '').startsWith('idle in transaction');

/** DBA Dash "Running queries": what is executing right now, longest first. Refreshes every 15 s while Live is on. */
function RunningNow({ connId, live }: { connId: number; live: boolean }) {
  const q = useQuery({ queryKey: ['db-health', 'running', connId], queryFn: () => dbHealthApi.running(connId).then((r) => r.data),
    refetchInterval: live ? 15000 : false, retry: false, refetchOnWindowFocus: false });
  const items = q.data?.items ?? [];
  const blocked = items.filter((i) => i.blocked_by).length;
  const idle = items.filter(isIdleTx).length;
  const active = items.length - idle;
  return (
    <section className={`${card} overflow-hidden`} aria-label="Running queries">
      <header className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
        <h3 className="m-0 !text-[13px] font-semibold text-[#0F172A]">Running now</h3>
        {q.data && <span className="rounded-full bg-[#F1F5F9] px-2 py-0.5 text-[11px] font-medium text-[#475569]">{active} running</span>}
        {idle > 0 && <span title="Sessions holding a transaction open without running anything: they keep locks and can block others" className="rounded-full bg-[#FEF3C7] px-2 py-0.5 text-[11px] font-semibold text-[#92400E]">{idle} idle in transaction</span>}
        {blocked > 0 && <span className="rounded-full bg-[#FDECEC] px-2 py-0.5 text-[11px] font-semibold text-[#991B1B]">{blocked} blocked</span>}
        <span className="ml-auto text-[11px] text-[#94A3B8]">{q.data ? `as of ${utc(q.data.at)?.toLocaleTimeString()}` : ''}{live ? ' · refreshes with Live' : ''}</span>
        <button type="button" onClick={() => q.refetch()} disabled={q.isFetching} aria-label="Refresh running queries" title="Refresh"
          className="grid h-7 w-7 place-items-center rounded-[8px] border border-[#D7DCE3] bg-white text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60">
          <RefreshCw size={12} aria-hidden className={q.isFetching ? 'animate-spin' : ''} /></button>
      </header>
      {q.isLoading ? <div className="p-4"><Skel h={60} /></div>
        : q.isError ? <p role="alert" className="m-0 px-4 py-3 text-[12px] text-[#991B1B]">{httpStatus(q.error) === 403 ? 'Viewing running queries needs execute permission.' : errText(q.error)}</p>
        : !items.length ? <p className="m-0 px-4 py-4 text-[12px] text-[#64748B]">Nothing is running right now: the server is idle.</p>
        : (
          <div className="max-h-[280px] overflow-auto">
            <table className="w-full text-[12px]">
              <thead className="sticky top-0 bg-[#F8FAFC] text-left text-[11px] uppercase tracking-[0.04em] text-[#64748B]">
                <tr><th className="px-4 py-2 font-medium">Session</th><th className="font-medium">User / database</th><th className="font-medium">State</th>
                  <th className="text-right font-medium">Duration</th><th className="pl-3 font-medium">Waiting on</th><th className="font-medium">Blocked by</th><th className="pr-4 font-medium">Query</th></tr>
              </thead>
              <tbody>{items.map((r: RunningQuery) => (
                <tr key={r.session} className={`border-t border-[#F1F3F7] align-top ${r.blocked_by ? 'bg-[#FFF7F7]' : ''}`}>
                  <td className="px-4 py-2 font-mono text-[11.5px] text-[#334155]">{r.session}</td>
                  <td className="py-2 text-[#334155]">{r.user ?? '—'}<span className="block text-[11px] text-[#94A3B8]">{r.database ?? ''}</span></td>
                  <td className="py-2 text-[#475569]">{isIdleTx(r)
                    ? <span title="Not running: the transaction is open and waiting for the app. Duration is how long it has been idle." className="rounded-full bg-[#FEF3C7] px-2 py-0.5 text-[11px] font-medium text-[#92400E]">Idle in transaction</span>
                    : r.state ?? '—'}</td>
                  <td className={`py-2 text-right tabular-nums ${(r.duration_s ?? 0) >= 30 ? 'font-semibold text-[#B45309]' : 'text-[#334155]'}`}>{fmtDur(r.duration_s)}</td>
                  <td className="py-2 pl-3 text-[#475569]">{r.wait ?? '—'}</td>
                  <td className="py-2">{r.blocked_by ? <span className="rounded-full bg-[#FDECEC] px-2 py-0.5 text-[11px] font-semibold text-[#991B1B]">{r.blocked_by}</span> : <span className="text-[#CBD5E1]">—</span>}</td>
                  <td className="max-w-[420px] py-2 pr-4"><code className="block truncate text-[11px] text-[#334155]" title={r.query ?? ''}>{r.query ?? '—'}</code></td>
                </tr>))}</tbody>
            </table>
          </div>)}
    </section>
  );
}

/** Chart drill-down: the statements that used the most time around the clicked moment. Query statistics are
 * stored by each health-check run (they cover the time since the previous run), so the window reaches forward
 * to the run that recorded that moment. */
function SpikeQueries({ connId, t, onClose }: { connId: number; t: string; onClose: () => void }) {
  const at = utc(t);
  const start = at ? new Date(at.getTime() - 15 * 60000).toISOString() : '';
  const end = at ? new Date(at.getTime() + 75 * 60000).toISOString() : '';
  const q = useQuery({ queryKey: ['db-health', 'spike', connId, t], queryFn: () => dbHealthApi.queriesAt(connId, start, end).then((r) => r.data), enabled: !!at });
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [onClose]);
  const items = q.data?.items ?? [];
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-[#0F172A]/25" onClick={onClose}>
      <aside role="dialog" aria-label="Queries at this time" onClick={(e) => e.stopPropagation()}
        className="flex h-full w-full max-w-[640px] flex-col bg-white shadow-[0_0_40px_rgba(16,24,40,.2)]">
        <header className="flex items-start gap-3 border-b border-[#EEF1F5] px-5 py-4">
          <div className="min-w-0 flex-1">
            <p className="m-0 text-[11px] font-medium uppercase tracking-[0.06em] text-[#94A3B8]">What ran at this time</p>
            <h3 className="m-0 mt-0.5 !text-[16px] font-semibold text-[#0F172A]">{at ? at.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : t}</h3>
            <p className="m-0 mt-1 text-[11.5px] text-[#64748B]">Top statements by total time, from the check run that covers this moment (query statistics are collected on every run).</p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
        </header>
        <div className="min-h-0 flex-1 overflow-auto px-5 py-4">
          {q.isLoading ? <Skel h={160} />
            : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>
            : !items.length ? <Empty compact title="No query statistics for this time"
                body="Statements are recorded by the Slowest queries check on each scheduled run. PostgreSQL needs pg_stat_statements; try a point closer to a run, or Run now." />
            : (
              <ol className="m-0 flex list-none flex-col gap-2.5 p-0">
                {items.map((r, i) => (
                  <li key={r.query_id} className="rounded-[10px] border border-[#E6E9EF] p-3">
                    <div className="flex items-center gap-2 text-[12px]">
                      <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-[#EAF1F9] text-[11px] font-semibold text-[#28578F]">{i + 1}</span>
                      <b className="tabular-nums text-[#0F172A]">{num(r.total_ms, 0)} ms</b>
                      <span className="text-[#64748B]">· {num(r.calls, 0)} calls · avg {num(r.mean_ms, 2)} ms</span>
                      <span className="ml-auto text-[11px] font-medium text-[#475569]">{num(r.share_pct, 1)}% of time</span>
                    </div>
                    <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[#F1F5F9]"><div className="h-full rounded-full bg-[#28578F]" style={{ width: `${Math.min(100, r.share_pct)}%` }} /></div>
                    <code className="mt-2 block whitespace-pre-wrap break-words rounded-[8px] bg-[#F8FAFC] p-2 text-[11px] leading-5 text-[#334155]">{r.query ?? '(text not available)'}</code>
                  </li>))}
              </ol>)}
        </div>
      </aside>
    </div>
  );
}
