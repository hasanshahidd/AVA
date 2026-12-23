'use client';

/** Events: what the extension did on the PCs (GET /data-protection/browser/events: never any text, only the site, the
 *  kinds and counts, and the person's choice). Filters in the URL (days, action, kind, site, q), a per-day chart, the
 *  top sites and people (click one to filter) and the list, a page at a time. */
import { useEffect, useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Search, X } from 'lucide-react';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { DENSE } from '../../admin/ai-guardrails/_box';
import { Empty, Failed, Loading, Segmented, TD, TH, btn, input, primary, when } from '@/components/ai/ui';
import { Bars } from '../overview/_parts';
import {
  ACTION_LABEL, BROWSER_KINDS, QK, TRIGGER_LABEL, errText, getEvents,
  type BrowserKind, type DayRow, type EventAction, type EventFilters,
} from './_api';
import { Box, KindChip } from './_parts';

const DAYS = [{ value: '7', label: '7 days' }, { value: '30', label: '30 days' }, { value: '90', label: '90 days' }] as const;
const ACTIONS: EventAction[] = ['blocked', 'warned', 'masked', 'sent_anyway', 'cancelled'];
const ACTION_TONE: Record<EventAction, { c: string; bg: string }> = {
  blocked: { c: '#9A3412', bg: '#FFF1E7' }, warned: { c: '#92400E', bg: '#FEF4E4' }, masked: { c: '#1D4ED8', bg: '#E9F0FE' },
  sent_anyway: { c: '#B91C1C', bg: '#FEF2F2' }, cancelled: { c: T.ink2, bg: T.track },
};
/** The chart's three stacks: stopped, warned (and then sent or not), masked. */
const STACK: { key: EventAction[]; label: string; color: string }[] = [
  { key: ['blocked'], label: 'Blocked', color: '#C2410C' },
  { key: ['warned', 'sent_anyway', 'cancelled'], label: 'Warned', color: '#F59E0B' },
  { key: ['masked'], label: 'Masked, then sent', color: '#3B82F6' },
];
const PAGE_SIZE = 25;
const SELECT = `rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`;
const KIND_LABEL: Record<BrowserKind, string> = {
  secret: 'Passwords, keys and tokens', card: 'Card numbers', cnic: 'CNIC', iban: 'IBAN / account numbers', ntn: 'NTN',
  passport: 'Passport numbers', ssn: 'US SSN', email: 'E-mail addresses',
};

function ActionChip({ a }: { a: EventAction }) {
  const t = ACTION_TONE[a] ?? ACTION_TONE.cancelled;
  return <span className="inline-flex whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: t.c, background: t.bg }}>{ACTION_LABEL[a] ?? a}</span>;
}

const dayLabel = (s: string) => utc(s.length === 10 ? `${s}T00:00:00` : s)?.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) ?? s;

function PerDay({ rows }: { rows: DayRow[] }) {
  const stacks = rows.map((r) => STACK.map((s) => s.key.reduce((n, k) => n + (r[k] ?? 0), 0)));
  const max = Math.max(1, ...stacks.map((s) => s.reduce((a, b) => a + b, 0)));
  const total = stacks.reduce((n, s) => n + s.reduce((a, b) => a + b, 0), 0);
  return (
    <figure className="m-0 flex flex-col gap-2">
      <div className="flex h-[120px] items-end gap-[3px]" role="img" aria-label={`${total.toLocaleString()} events over ${rows.length} days`}>
        {rows.map((r, i) => {
          const sum = stacks[i].reduce((a, b) => a + b, 0);
          return (
            <div key={r.day} className="flex h-full min-w-[3px] flex-1 flex-col-reverse" title={`${dayLabel(r.day)}: ${STACK.map((s, j) => `${stacks[i][j]} ${s.label.toLowerCase()}`).join(', ')}`}>
              {sum === 0 ? <div className="h-[2px] rounded-sm" style={{ background: T.track }} /> : STACK.map((s, j) => stacks[i][j] > 0 && (
                <div key={s.label} style={{ height: `${(stacks[i][j] / max) * 100}%`, background: s.color }} className="first:rounded-b-sm last:rounded-t-sm" />
              ))}
            </div>
          );
        })}
      </div>
      <figcaption className="flex flex-wrap items-center justify-between gap-2 text-[11px]" style={{ color: T.muted }}>
        <span>{rows[0] ? dayLabel(rows[0].day) : ''}</span>
        <span className="flex flex-wrap gap-3">{STACK.map((s) => (
          <span key={s.label} className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-sm" style={{ background: s.color }} aria-hidden />{s.label}</span>
        ))}</span>
        <span>{rows.length ? dayLabel(rows[rows.length - 1].day) : ''}</span>
      </figcaption>
    </figure>
  );
}

export function EventsBox({ enabled, goSetup, goSettings }: { enabled?: boolean; goSetup: () => void; goSettings: () => void }) {
  const [days, setDays] = useUrlState<string>('days', '7', DAYS.map((d) => d.value), 'replace');
  const [action, setAction] = useUrlState<string>('action', '', ['', ...ACTIONS], 'replace');
  const [kind, setKind] = useUrlState<string>('kind', '', ['', ...BROWSER_KINDS], 'replace');
  const [site, setSite] = useUrlState<string>('site', '', undefined, 'replace');
  const [q, setQ] = useUrlState<string>('q', '', undefined, 'replace');
  const [typed, setTyped] = useState(q);
  useEffect(() => setTyped(q), [q]);
  // search waits for a pause in typing, so it is not one request per key
  useEffect(() => { const t = setTimeout(() => { if (typed.trim() !== q) setQ(typed.trim() || null); }, 350); return () => clearTimeout(t); }, [typed, q, setQ]);
  const [page, setPage] = useState(1);
  const filters: EventFilters = useMemo(() => ({ days: Number(days), action, kind, site, q, page, size: PAGE_SIZE }), [days, action, kind, site, q, page]);
  useEffect(() => setPage(1), [days, action, kind, site, q]);
  const r = useQuery({ queryKey: QK.events(filters), queryFn: () => getEvents(filters), placeholderData: keepPreviousData, refetchInterval: 60_000 });
  const d = r.data;
  const filtered = !!(action || kind || site || q);
  const clear = () => { setAction(null); setKind(null); setSite(null); setQ(null); setTyped(''); };
  const pages = d ? Math.max(1, Math.ceil(d.total / (d.size || PAGE_SIZE))) : 1;

  const filterBar = (
    <div className="flex flex-wrap items-center gap-2" data-dp-event-filters>
      <Segmented label="Time range" value={days} options={DAYS} onChange={(v) => setDays(v)} />
      <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>What happened
        <select value={action} onChange={(e) => setAction(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }}>
          <option value="">All</option>{ACTIONS.map((a) => <option key={a} value={a}>{ACTION_LABEL[a]}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>Found
        <select value={kind} onChange={(e) => setKind(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }}>
          <option value="">Anything</option>{BROWSER_KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
        </select>
      </label>
      {site && <button type="button" className={`${btn} inline-flex items-center gap-1 bg-white`} style={{ borderColor: T.border, color: T.ink2 }} onClick={() => setSite(null)}
        aria-label={`Remove the website filter ${site}`}>Website: {site}<X size={12} aria-hidden /></button>}
      <label className="relative">
        <span className="sr-only">Search person, PC or website</span>
        <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
        <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Search person, PC or website" maxLength={200}
          className={`${input} ${focusRing} w-[240px] pl-7`} style={{ borderColor: T.border }} />
      </label>
      {filtered && <button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.ink2 }} onClick={clear}>Clear filters</button>}
    </div>
  );

  if (r.isLoading) return <Box title="Events" sub="What the extension did on the PCs."><div className="flex flex-col gap-3 p-4">{filterBar}<Loading what="the events" /></div></Box>;
  if (r.isError || !d) return <Box title="Events" sub="What the extension did on the PCs."><div className="flex flex-col gap-3 p-4">{filterBar}<Failed message={errText(r.error, 'load')} onRetry={() => r.refetch()} /></div></Box>;

  const s = d.summary;
  const empty = d.total === 0 && !filtered;
  return (
    <div className="flex flex-col gap-3" data-dp-events>
      <Box title="Events" sub={`What the extension did on the PCs in the last ${days} days. Never what people typed: only the website, what kind of data and what they chose.`}>
        <div className="flex flex-col gap-3 p-4">
          {filterBar}
          {empty ? (
            enabled === false ? (
              <Empty title="Browser protection is off" action={<span className="flex flex-wrap justify-center gap-2">
                <button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.base }} onClick={goSettings}>Check the rules</button>
                <button type="button" className={primary} style={{ background: T.base }} onClick={goSetup}>Keys and set up</button></span>}>
                Turn it on at the top of this tab, create a key and install the extension on the PCs. What it stops or warns about shows here.
              </Empty>
            ) : (
              <Empty title={`Nothing in the last ${days} days`} action={<button type="button" className={primary} style={{ background: T.base }} onClick={goSetup}>Keys and set up</button>}>
                Either nobody tried to send protected data to an AI website, or no PC is connected yet. A connected PC shows &quot;Connected&quot; in the extension&apos;s toolbar button.
              </Empty>
            )
          ) : (
            <div className="grid gap-4 lg:grid-cols-3">
              <section aria-label="Per day" className="min-w-0">
                <h3 className="m-0 mb-1 text-[12.5px] font-bold" style={{ color: T.text }}>Per day</h3>
                {s.per_day.length ? <PerDay rows={s.per_day} /> : <p className="m-0 text-[12px]" style={{ color: T.muted }}>No days to show.</p>}
              </section>
              <section aria-label="Top websites" className="min-w-0">
                <h3 className="m-0 mb-1 text-[12.5px] font-bold" style={{ color: T.text }}>Top websites</h3>
                <Bars label="Top websites" rows={s.by_site.map((x) => ({ key: x.site, count: x.n }))} active={site || null} color="#C2410C"
                  onPick={(k) => setSite(site === k ? null : k)} />
              </section>
              <section aria-label="Top people" className="min-w-0">
                <h3 className="m-0 mb-1 text-[12.5px] font-bold" style={{ color: T.text }}>Top people</h3>
                <Bars label="Top people" rows={s.by_person.map((x) => ({ key: x.user, count: x.n }))} active={q || null}
                  onPick={(k) => { const v = q === k ? '' : k; setTyped(v); setQ(v || null); }} />
              </section>
            </div>
          )}
        </div>
      </Box>

      {!empty && (
        <Box title="Every event" sub={`${d.capped ? 'Newest ' : ''}${d.total.toLocaleString()} event${d.total === 1 ? '' : 's'}${filtered ? ' matching the filters' : ''}`}>
          {!d.rows.length ? (
            <Empty title="Nothing matches these filters" action={<button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.base }} onClick={clear}>Clear filters</button>} />
          ) : (
            <>
              <div className="overflow-x-auto" aria-busy={r.isFetching}>
                <table className={`w-full min-w-[860px] ${DENSE}`} data-dp-event-table>
                  <thead><tr>
                    <th className={TH} scope="col">When</th><th className={TH} scope="col">Person</th><th className={TH} scope="col">PC</th>
                    <th className={TH} scope="col">Website</th><th className={TH} scope="col">Found</th><th className={TH} scope="col">What happened</th><th className={TH} scope="col">How</th>
                  </tr></thead>
                  <tbody style={{ opacity: r.isFetching && r.isPlaceholderData ? 0.6 : 1 }}>{d.rows.map((e) => (
                    <tr key={e.id} className="border-t" style={{ borderColor: T.line }}>
                      <td className={`${TD} whitespace-nowrap`}>{when(e.at)}</td>
                      <td className={`${TD} max-w-[200px] truncate`} title={e.user ?? undefined}>{e.user ?? <span style={{ color: T.faint }}>Not known</span>}</td>
                      <td className={`${TD} max-w-[160px] truncate`} title={[e.device, e.browser, e.ext_version && `extension ${e.ext_version}`].filter(Boolean).join(' · ')}>
                        {e.device ?? <span style={{ color: T.faint }}>—</span>}
                        {e.browser && <span className="block text-[11px]" style={{ color: T.muted }}>{e.browser}</span>}
                      </td>
                      <td className={TD}>
                        <button type="button" className={`border-0 bg-transparent p-0 text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}
                          onClick={() => setSite(e.site)} title="Show only this website">{e.site}</button>
                      </td>
                      <td className={TD}><span className="flex flex-wrap gap-1">{(Object.entries(e.kinds) as [BrowserKind, number][]).filter(([, n]) => n > 0)
                        .map(([k, n]) => <KindChip key={k} kind={k} label={KIND_LABEL[k] ?? k} n={n} />)}</span></td>
                      <td className={TD}><ActionChip a={e.action} /></td>
                      <td className={TD}>{TRIGGER_LABEL[e.trigger] ?? e.trigger}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
              <nav className="flex flex-wrap items-center justify-end gap-2 border-t px-4 py-2 text-[12px]" style={{ borderColor: T.line, color: T.muted }} aria-label="Pages">
                <span className="mr-auto tabular-nums">
                  {((d.page - 1) * (d.size || PAGE_SIZE) + 1).toLocaleString()}–{Math.min(d.page * (d.size || PAGE_SIZE), d.total).toLocaleString()} of {d.total.toLocaleString()}
                </span>
                <button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.ink2 }} disabled={page <= 1 || r.isFetching} onClick={() => setPage(page - 1)}>Previous</button>
                <span className="tabular-nums">Page {page} of {pages}</span>
                <button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.ink2 }} disabled={page >= pages || r.isFetching} onClick={() => setPage(page + 1)}>Next</button>
              </nav>
            </>
          )}
        </Box>
      )}
    </div>
  );
}
