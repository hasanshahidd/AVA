'use client';

/** AI Governance > AI Observability (plan §8.27): what AI agents and LLM apps did (read by the CAIVA agent, sent as
 *  OpenTelemetry, or from the AI gateway's request log), and whether it was allowed. Four tabs: Dashboard (with the
 *  policy hits), Sessions, Agents (behaviour, and the graph of who called what) and AI services (network). Moved out:
 *  human review to LLM Evaluations, the rule settings to Administration > AI guardrails, ingest keys and text capture
 *  to Administration > AI telemetry; their old ?tab= links still land there. */
import { useEffect, useMemo, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import { Activity, RefreshCw } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { btn } from '@/components/ai/ui';
import { DEFAULT_STREAM, RANGE_KEYS, type Filters, type Range } from './_api';
import { DateRange, coverRange, type Custom } from './_range';
import { ReadingBanner, inScope, isReading, useSources } from './_reading';
import { InsightsTab } from './_insights';
import { SessionsTab } from './_sessions';
import { AgentsTab } from './_behaviour';
import { NetworkTab } from './_network';
import { ToolsTab } from './_tools';

const TABS = [
  { key: 'dashboard', label: 'Dashboard' }, { key: 'sessions', label: 'Sessions' }, { key: 'agents', label: 'Agents' }, { key: 'network', label: 'AI services' }, { key: 'tools', label: 'AI tools' },
] as const;
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);
const SCOPED: Tab[] = ['dashboard', 'sessions', 'agents'];
/** Old ?tab= values: the tab they became, or the page they moved to. */
const OLD_TAB: Record<string, Tab> = { insights: 'dashboard', rules: 'dashboard', graph: 'agents', behaviour: 'agents' };
const MOVED: Record<string, string> = { review: '/ai/evaluations/review', onboarding: '/admin/ai-telemetry' };
const TELEMETRY_SETUP = '/admin/ai-telemetry';
const AUTO_REFRESH_MS = 60_000;
const TICK_MS = 10_000;
/** "updated 20 s ago" */
const ago = (t: number) => { const s = Math.round((Date.now() - t) / 1000); return s < 10 ? 'just now' : s < 60 ? `${s} s ago` : `${Math.round(s / 60)} min ago`; };
const SELECT = `max-w-[260px] rounded-md border bg-white px-2 py-1 text-[12.5px] font-normal ${focusRing}`;
const FILTER_LABEL = 'flex items-center gap-1.5 text-[12px] font-semibold';

export default function AiObservabilityPage() {
  const router = useRouter();
  const rawTab = useSearchParams()?.get('tab') ?? '';
  const [tabKey, setTab] = useUrlState<Tab>('tab', 'dashboard', TAB_KEYS);
  const tab: Tab = OLD_TAB[rawTab] ?? tabKey;
  useEffect(() => { if (MOVED[rawTab]) router.replace(MOVED[rawTab]); }, [rawTab, router]);
  const [rangeKey, setRange] = useUrlState<Range>('range', '24h', RANGE_KEYS, 'replace');
  const [from, setFrom] = useUrlState<string>('from', '', undefined, 'replace');
  const [to, setTo] = useUrlState<string>('to', '', undefined, 'replace');
  const [host, setHost] = useUrlState<string>('host', '', undefined, 'replace');
  const [src, setSrc] = useUrlState<string>('source', '', undefined, 'replace');
  const [stream, setStream] = useUrlState<string>('stream', '', undefined, 'replace');
  const [picked, setPicked] = useState(false);
  const qc = useQueryClient();
  const fetching = useIsFetching({ queryKey: ['ai-obs'] }) > 0;
  const [updated, setUpdated] = useState(() => Date.now());
  const [, setTick] = useState(0);
  const sources = useSources();
  const sourceId = /^\d+$/.test(src) ? Number(src) : null;
  const hostId = /^\d+$/.test(host) ? Number(host) : null;
  const scoped = SCOPED.includes(tab);
  const custom: Custom = from && !Number.isNaN(Date.parse(from)) ? { since: from, until: to || undefined } : null;
  // a custom range: the tabs that take only a preset get the shortest one that reaches back to its start
  const range: Range = custom ? coverRange(custom.since) : rangeKey;
  const filters = useMemo<Filters>(() => ({ host_id: hostId ?? undefined, source_id: sourceId ?? undefined, stream: stream || undefined }),
    [hostId, sourceId, stream]);
  const all = useMemo(() => sources.data?.sources ?? [], [sources.data]);
  const streams = useMemo(() => Array.from(new Set(all.map((s) => s.stream ?? DEFAULT_STREAM))).sort(), [all]);
  // one filter for where the AI ran: each PC (all its apps), and under it each app on it; apps on no PC on their own
  const places = useMemo(() => {
    const m = new Map<string, { label: string; hostId: number | null; apps: typeof all }>();
    all.filter((s) => !stream || (s.stream ?? DEFAULT_STREAM) === stream).forEach((s) => {
      const k = s.host_asset_id ? `h${s.host_asset_id}` : 'none';
      const g = m.get(k) ?? { label: s.host_asset_id ? s.host_asset_name || s.host_name || `PC ${s.host_asset_id}` : 'Not linked to a PC', hostId: s.host_asset_id, apps: [] };
      m.set(k, { ...g, apps: [...g.apps, s] });
    });
    return Array.from(m.values()).sort((a, b) => (a.hostId == null ? 1 : b.hostId == null ? -1 : a.label.localeCompare(b.label)));
  }, [all, stream]);
  const place = sourceId ? `s${sourceId}` : hostId ? `h${hostId}` : '';
  const pickPlace = (v: string) => {
    setHost(v.startsWith('h') ? v.slice(1) : null);
    setSrc(v.startsWith('s') ? v.slice(1) : null);
  };
  // the "still reading" banner follows the filters on the tabs that have them, else shows every PC
  const reading = all.filter((s) => isReading(s) && (!scoped || inScope(s, filters)));
  // the page refreshes itself every minute (while it is visible); Refresh does it now; the button says when it last did
  useEffect(() => {
    const t = setInterval(() => { if (document.visibilityState === 'visible') qc.invalidateQueries({ queryKey: ['ai-obs'] }); }, AUTO_REFRESH_MS);
    const tick = setInterval(() => setTick((n) => n + 1), TICK_MS);
    return () => { clearInterval(t); clearInterval(tick); };
  }, [qc]);
  useEffect(() => { if (!fetching) setUpdated(Date.now()); }, [fetching]);

  return (
    <div className="flex min-h-0 flex-col" data-ai-observability={tab}>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <Activity size={20} style={{ color: T.base }} aria-hidden /> AI Observability
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            What your AI agents and LLM apps did, step by step, from their own telemetry and the AI gateway, and whether it was allowed.
          </p>
        </div>
        <nav className="flex flex-wrap gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="AI Observability sections">
          {TABS.map((t) => (
            <button key={t.key} type="button" onClick={() => setTab(t.key)} aria-current={tab === t.key ? 'page' : undefined} data-obs-tab={t.key}
              className={`rounded-md px-3 py-1.5 text-[13px] font-semibold ${focusRing}`}
              style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
              {t.label}
            </button>
          ))}
        </nav>
      </div>
      {scoped && (
        <div className="flex flex-wrap items-center gap-2 pb-3" data-obs-filter-bar>
          <DateRange range={rangeKey} custom={custom}
            onPick={(r) => { setFrom(null); setTo(null); setRange(r); setPicked(true); }}
            onCustom={(since, until) => { setFrom(since); setTo(until ?? null); setPicked(true); }} />

          {places.length > 0 && (
            <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
              <span className="sr-only">PC or app</span>
              <select value={place} onChange={(e) => pickPlace(e.target.value)} className={SELECT} style={{ borderColor: T.border }} data-obs-place-filter>
                <option value="">All PCs and apps{tab !== 'agents' && !stream ? ', and the AI gateway' : ''}</option>
                {places.map((g) => (
                  <optgroup key={g.label} label={g.label}>
                    {g.hostId != null && <option value={`h${g.hostId}`}>{g.label}: every app</option>}
                    {g.apps.map((s) => <option key={s.id} value={`s${s.id}`}>{s.label}{g.hostId == null && s.host_name ? ` · ${s.host_name}` : ''}</option>)}
                  </optgroup>
                ))}
              </select>
            </label>
          )}
          {(streams.length > 1 || stream) && (
            <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
              Stream
              <select value={stream} onChange={(e) => setStream(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }} data-obs-stream-filter>
                <option value="">All streams</option>
                {Array.from(new Set([...streams, ...(stream ? [stream] : [])])).map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </label>
          )}
          <button type="button" className={`${btn} ml-auto inline-flex items-center gap-1.5 bg-white`} style={{ borderColor: T.border, color: T.ink2 }}
            onClick={() => qc.invalidateQueries({ queryKey: ['ai-obs'] })} disabled={fetching} data-obs-refresh
            title="The page also refreshes itself every minute">
            <RefreshCw size={13} aria-hidden className={fetching ? 'animate-spin' : ''} style={{ color: T.base }} />
            {fetching ? 'Refreshing…' : <>Refresh <span className="font-normal" style={{ color: T.muted }}>· updated {ago(updated)}</span></>}
          </button>
        </div>
      )}
      <ReadingBanner rows={reading} />
      <OneWindow className="pr-1">
        {tab === 'dashboard' && <InsightsTab range={range} filters={filters} openSessions={() => setTab('sessions')} goConnect={() => router.push(TELEMETRY_SETUP)} />}
        {tab === 'sessions' && <SessionsTab range={range} custom={custom} asked={picked} filters={filters} goConnect={() => router.push(TELEMETRY_SETUP)} />}
        {tab === 'agents' && <AgentsTab range={range} filters={filters} initial={rawTab === 'graph' ? 'graph' : undefined} />}
        {tab === 'network' && <NetworkTab range={range} setRange={(v) => setRange(v)} />}
        {tab === 'tools' && <ToolsTab />}
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
