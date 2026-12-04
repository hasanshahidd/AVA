'use client';

/** Fleet overview (PerformanceMonitor "Fleet Overview" style): count tiles, a "Needs attention" strip and one card
 * per login with six mini tiles. Data: GET /db-health/fleet (latest run + latest perf sample per login). */
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { RefreshCw, Search } from 'lucide-react';
import { dbHealthApi, ENGINE_LABEL, type FleetItem, type FleetItemStatus } from '@/lib/dbHealthApi';
import { CARD_SHADOW, Empty, Pill, Skel, fmtWhen, nfmt, utc } from '../dashboard/_components/kit';
import { STATUS, type FleetStatus } from './_shared';
import { errText, num } from './_perf';

const box = `rounded-[14px] border border-[#E2E5EC] bg-white p-[16px] ${CARD_SHADOW}`;
const toFleet = (s: FleetItemStatus): FleetStatus => (s === 'none' ? 'never' : s);
const OFFLINE = { label: 'Offline', c: '#DC2626', ink: '#991B1B', bg: '#FDECEC' };
const EDGE: Record<string, string> = { crit: '#DC2626', warn: '#D97706', ok: '#16A34A', error: '#7C3AED' };
// Offline first, then by severity; "needs attention" = rank <= 3.
const RANK: Record<FleetItemStatus, number> = { crit: 1, error: 2, warn: 3, ok: 4, n_a: 5, none: 6 };
const rank = (i: FleetItem) => (!i.online && i.status !== 'none' ? 0 : RANK[i.status] ?? 6);

export function FleetOverview({ onOpen }: { onOpen: (id: number) => void }) {
  const q = useQuery({ queryKey: ['db-health', 'fleet'], queryFn: () => dbHealthApi.fleet().then((r) => r.data), refetchInterval: 60000 });
  const [search, setSearch] = useState('');
  const [attention, setAttention] = useState(false);
  const [sort, setSort] = useState<'severity' | 'name'>('severity');
  const items = useMemo(() => {
    const s = search.trim().toLowerCase();
    return (q.data?.items ?? [])
      .filter((i) => !s || `${i.name} ${i.host} ${ENGINE_LABEL[i.engine] ?? i.engine}`.toLowerCase().includes(s))
      .filter((i) => !attention || rank(i) <= 3)
      .sort((a, b) => (sort === 'severity' ? rank(a) - rank(b) : 0) || a.name.localeCompare(b.name));
  }, [q.data, search, attention, sort]);

  if (q.isLoading) return (
    <section className={box} aria-label="Fleet overview" aria-busy>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">{Array.from({ length: 7 }, (_, i) => <Skel key={i} h={58} />)}</div>
      <div className="mt-3 grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(280px,1fr))]">{Array.from({ length: 3 }, (_, i) => <Skel key={i} h={190} />)}</div>
    </section>);
  if (q.isError) return <section className={box}><p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p></section>;
  const d = q.data!;
  const T = d.tiles;
  const tiles: { label: string; n: number; c?: string }[] = [
    { label: 'Monitored', n: T.servers }, { label: 'Healthy', n: T.healthy, c: '#16A34A' }, { label: 'Warning', n: T.warning, c: '#D97706' },
    { label: 'Critical', n: T.critical, c: '#DC2626' }, { label: 'Offline', n: T.offline, c: '#DC2626' },
    { label: 'Blocking (recent)', n: T.blocking, c: '#D97706' }, { label: 'Deadlocks (recent)', n: T.deadlocks, c: '#DC2626' },
  ];
  return (
    <div className="flex flex-col gap-3">
      <section className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7" aria-label="Fleet counts">
        {tiles.map((t) => (
          <div key={t.label} className={`${box} !p-3`} style={t.n && t.c ? { borderTop: `3px solid ${t.c}` } : undefined}>
            <p className="m-0 truncate text-[11px] font-medium text-[#64748B]">{t.label}</p>
            <p className="m-0 mt-0.5 text-[20px] font-semibold tabular-nums" style={{ color: t.n && t.c ? t.c : '#0F172A' }}>{nfmt(t.n)}</p>
          </div>))}
      </section>

      {d.attention.length > 0 && (
        <section className={`${box} !p-3`} aria-label="Needs attention">
          <h2 className="m-0 mb-1.5 !text-[13px] font-semibold">Needs attention ({d.attention.length})</h2>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {d.attention.map((a) => (
              <li key={a.id}>
                <button type="button" onClick={() => onOpen(a.id)} className="flex w-full flex-wrap items-center gap-2 rounded-[8px] px-2 py-1 text-left text-[12.5px] hover:bg-[#F8FAFC]">
                  <Pill tone={a.status === 'error' ? OFFLINE : STATUS[toFleet(a.status)]} />
                  <b className="font-medium text-[#28578F]">{a.name}</b>
                  <span className="text-[11.5px] text-[#64748B]">{ENGINE_LABEL[a.engine] ?? a.engine}</span>
                  <span className="min-w-0 flex-1 text-[#334155]">{a.summary}</span>
                </button>
              </li>))}
          </ul>
        </section>)}

      <section className={`${box} !p-3`} aria-label="Monitored logins">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <label className="relative">
            <span className="sr-only">Search logins</span>
            <Search size={13} aria-hidden className="absolute left-2 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
            <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search name, host, engine"
              className="h-8 w-[220px] max-w-full rounded-[8px] border border-[#D7DCE3] pl-7 pr-2 text-[12px]" />
          </label>
          <label className="inline-flex items-center gap-1.5 text-[12px] text-[#334155]">
            <input type="checkbox" checked={attention} onChange={(e) => setAttention(e.target.checked)} /> Needs attention only</label>
          <label className="inline-flex items-center gap-1.5 text-[12px] text-[#334155]">Sort
            <select value={sort} onChange={(e) => setSort(e.target.value as 'name')} className="h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12px]">
              <option value="severity">Severity</option><option value="name">Name</option></select></label>
          <span className="ml-auto inline-flex items-center gap-2 text-[11px] text-[#64748B]">
            Updated {new Date(q.dataUpdatedAt).toLocaleTimeString()}
            <button type="button" onClick={() => q.refetch()} disabled={q.isFetching} aria-label="Refresh fleet"
              className="inline-flex h-7 items-center rounded-[8px] border border-[#D7DCE3] px-2 text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60">
              <RefreshCw size={12} aria-hidden className={q.isFetching ? 'animate-spin' : ''} /></button>
          </span>
        </div>
        {!d.items.length ? <Empty title="Nothing monitored yet" body="Save a database login or device in Asset Discovery; it appears here after its first run." href="/asset-discovery?tab=connections" cta="Add a login" />
          : !items.length ? <Empty compact title="Nothing matches" body="Clear the search or the Needs attention filter." />
          : <div className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(280px,1fr))]">{items.map((i) => <ServerCard key={i.id} i={i} onOpen={() => onOpen(i.id)} />)}</div>}
      </section>
    </div>
  );
}

export function ServerCard({ i, onOpen, selected }: { i: FleetItem; onOpen: () => void; selected?: boolean }) {
  const st = toFleet(i.status);
  const offline = !i.online && i.status !== 'none';
  const t = i.tiles;
  const gb = (mb: number | null) => (mb == null ? '—' : `${num(mb / 1024)} GB`);
  const useThreads = t.threads.max != null || t.threads.free != null;
  const minis: { label: string; value: string; sub?: string; status: FleetItemStatus }[] = [
    { label: 'CPU', value: t.cpu.value == null ? '—' : `${num(t.cpu.value, 0)}%`,
      sub: t.cpu.sql != null ? `SQL ${num(t.cpu.sql, 0)}% · other ${num(t.cpu.other, 0)}%` : t.cpu.source === 'host' ? 'host, all processes' : 'needs a host login', status: t.cpu.status },
    useThreads
      ? { label: 'Threads free', value: num(t.threads.free, 0), sub: t.threads.max != null ? `of ${nfmt(t.threads.max)}` : undefined, status: t.threads.status }
      : { label: 'Sessions', value: num(t.sessions.active, 0), sub: t.sessions.total != null ? `active of ${nfmt(t.sessions.total)}` : undefined, status: t.sessions.status },
    { label: 'Memory', value: t.memory.pct != null ? `${num(t.memory.pct, 0)}%` : t.memory.used_mb != null ? gb(t.memory.used_mb) : t.memory.bp_mb != null ? `BP ${gb(t.memory.bp_mb)}` : '—',
      sub: [t.memory.total_mb != null ? `${gb(t.memory.used_mb)} / ${gb(t.memory.total_mb)}` : '', t.memory.bp_mb != null && (t.memory.pct != null || t.memory.used_mb != null) ? `BP ${gb(t.memory.bp_mb)}` : '',
        t.memory.cache_hit_pct != null ? `hit ${num(t.memory.cache_hit_pct, 1)}%` : ''].filter(Boolean).join(' · ') || undefined, status: t.memory.status },
    { label: 'Blocking', value: num(t.blocking.value, 0), sub: t.blocking.max_wait_s != null ? `max wait ${num(t.blocking.max_wait_s, 0)} s` : undefined, status: t.blocking.status },
    { label: 'Deadlocks', value: num(t.deadlocks.value, 0), sub: t.deadlocks.per_hr != null ? `${num(t.deadlocks.per_hr)}/hr` : undefined, status: t.deadlocks.status },
    { label: 'Checks passing', value: t.collectors.healthy + t.collectors.failing ? `${nfmt(t.collectors.healthy)}/${nfmt(t.collectors.healthy + t.collectors.failing)}` : '—',
      sub: t.collectors.failing ? `${nfmt(t.collectors.failing)} failing` : t.collectors.healthy ? 'all healthy' : offline ? 'not reached' : undefined, status: t.collectors.status },
  ];
  const last = utc(i.last_check);
  return (
    <button type="button" onClick={onOpen} aria-label={`${i.name}: ${offline ? 'offline' : STATUS[st].label}. Open details`}
      className={`flex w-full min-w-0 flex-col gap-2 rounded-[12px] border bg-white p-3 text-left hover:border-[#28578F] hover:shadow-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#28578F] ${selected ? 'border-[#28578F] ring-1 ring-[#28578F]' : 'border-[#E2E8F0]'}`}
      style={{ borderLeft: `4px solid ${offline ? OFFLINE.c : (EDGE[i.status] ?? '#CBD5E1')}` }}>
      <div className="flex w-full items-start gap-2">
        <i aria-hidden className="mt-1.5 inline-block h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: offline ? OFFLINE.c : STATUS[st].c }} />
        <div className="min-w-0 flex-1">
          <p className="m-0 truncate text-[13px] font-semibold text-[#0F172A]">{i.name}</p>
          <p className="m-0 truncate text-[11px] text-[#64748B]">{ENGINE_LABEL[i.engine] ?? i.engine} · {i.host}</p>
        </div>
        <Pill tone={offline ? OFFLINE : STATUS[st]} />
      </div>
      <p className="m-0 text-[11px] text-[#64748B]">
        {i.paused ? 'Paused' : offline ? 'Offline' : i.status === 'none' ? 'Not checked yet' : 'Online'}
        {last ? ` · last check ${fmtWhen(last)}` : ''}
      </p>
      <div className="grid w-full grid-cols-3 gap-1.5">
        {minis.map((m) => {
          const bad = m.status === 'crit' || m.status === 'warn';
          return (
            <div key={m.label} className="min-w-0 rounded-[6px] border border-[#EEF1F5] border-l-[3px] bg-[#FBFCFD] px-1.5 py-1"
              style={{ borderLeftColor: EDGE[m.status] ?? '#CBD5E1', background: m.status === 'crit' ? '#FEF6F6' : m.status === 'warn' ? '#FFFAF0' : undefined }}>
              <p className="m-0 flex items-center gap-1 truncate text-[10px] text-[#64748B]">{m.label}
                {bad && <span className="ml-auto rounded-[3px] px-1 text-[9px] font-bold" style={{ color: m.status === 'crit' ? '#991B1B' : '#92400E', background: m.status === 'crit' ? '#FDECEC' : '#FEF4E4' }}>
                  {m.status === 'crit' ? 'CRIT' : 'WARN'}</span>}</p>
              <p className="m-0 truncate text-[13.5px] font-semibold tabular-nums text-[#0F172A]">{m.value}</p>
              {m.sub && <p className="m-0 truncate text-[9.5px] text-[#64748B]">{m.sub}</p>}
            </div>);
        })}
      </div>
    </button>
  );
}
