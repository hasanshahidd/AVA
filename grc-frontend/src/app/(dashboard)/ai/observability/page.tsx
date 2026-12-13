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
import { Segmented, btn } from '@/components/ai/ui';
import { DEFAULT_STREAM, RANGES, RANGE_KEYS, type Filters, type Range } from './_api';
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
const REFRESH = [{ ms: 0, label: 'Off' }, { ms: 30_000, label: '30 s' }, { ms: 60_000, label: '1 min' }, { ms: 300_000, label: '5 min' }];
const SELECT = `max-w-[260px] rounded-md border bg-white px-2 py-1 text-[12.5px] font-normal ${focusRing}`;
const FILTER_LABEL = 'flex items-center gap-1.5 text-[12px] font-semibold';

export default function AiObservabilityPage() {
  const router = useRouter();
  const rawTab = useSearchParams()?.get('tab') ?? '';
  const [tabKey, setTab] = useUrlState<Tab>('tab', 'dashboard', TAB_KEYS);
  const tab: Tab = OLD_TAB[rawTab] ?? tabKey;
  useEffect(() => { if (MOVED[rawTab]) router.replace(MOVED[rawTab]); }, [rawTab, router]);
  const [range, setRange] = useUrlState<Range>('range', '24h', RANGE_KEYS, 'replace');
  const [host, setHost] = useUrlState<string>('host', '', undefined, 'replace');
  const [src, setSrc] = useUrlState<string>('source', '', undefined, 'replace');
  const [stream, setStream] = useUrlState<string>('stream', '', undefined, 'replace');
  const [agent, setAgent] = useUrlState<string>('agent', '', undefined, 'replace');
  const [every, setEvery] = useState(0);
  const qc = useQueryClient();
  const fetching = useIsFetching({ queryKey: ['ai-obs'] }) > 0;
  const sources = useSources();
  const sourceId = /^\d+$/.test(src) ? Number(src) : null;
  const hostId = /^\d+$/.test(host) ? Number(host) : null;
  const scoped = SCOPED.includes(tab);
  const filters = useMemo<Filters>(() => ({ host_id: hostId ?? undefined, source_id: sourceId ?? undefined, stream: stream || undefined, agent: agent || undefined }),
    [hostId, sourceId, stream, agent]);
  const all = useMemo(() => sources.data?.sources ?? [], [sources.data]);
  const streams = useMemo(() => Array.from(new Set(all.map((s) => s.stream ?? DEFAULT_STREAM))).sort(), [all]);
  // PCs = the inventory assets the sources run on (a source not linked to an asset has no PC to filter by)
  const hosts = useMemo(() => {
    const m = new Map<number, string>();
    all.forEach((s) => { if (s.host_asset_id && !m.has(s.host_asset_id)) m.set(s.host_asset_id, s.host_asset_name || s.host_name || `PC ${s.host_asset_id}`); });
    if (hostId && !m.has(hostId)) m.set(hostId, `PC ${hostId}`);
    return Array.from(m, ([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name));
  }, [all, hostId]);
  const inStream = all.filter((s) => (!stream || (s.stream ?? DEFAULT_STREAM) === stream) && (!hostId || s.host_asset_id === hostId));
  // the "still reading" banner follows the filters on the tabs that have them, else shows every PC
  const reading = all.filter((s) => isReading(s) && (!scoped || inScope(s, filters)));
  const agents = Array.from(new Set([...inStream.filter((s) => !sourceId || s.id === sourceId).flatMap((s) => s.agents ?? []), ...(agent ? [agent] : [])])).sort();
  // Auto-refresh refetches the open tab's data (only while the page is visible); Refresh does it once.
  useEffect(() => {
    if (!every) return undefined;
    const t = setInterval(() => { if (document.visibilityState === 'visible') qc.invalidateQueries({ queryKey: ['ai-obs'] }); }, every);
    return () => clearInterval(t);
  }, [every, qc]);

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
        <div className="flex flex-wrap items-center gap-2 pb-3">
          <Segmented label="Time range" value={range} options={RANGES} onChange={(v) => setRange(v)} />
          {(hosts.length > 0 || hostId) && (
            <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
              PC
              <select value={host} onChange={(e) => { setHost(e.target.value || null); setSrc(null); }} className={SELECT} style={{ borderColor: T.border }} data-obs-host-filter>
                <option value="">All PCs</option>
                {hosts.map((h) => <option key={h.id} value={String(h.id)}>{h.name}</option>)}
              </select>
            </label>
          )}
          <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
            Source
            <select value={src} onChange={(e) => setSrc(e.target.value || null)} className={`rounded-md border bg-white px-2 py-1 text-[12.5px] font-normal ${focusRing}`}
              style={{ borderColor: T.border }} data-obs-source-filter>
              <option value="">All sources{tab !== 'agents' && !stream && !agent && !hostId ? ' and the AI gateway' : ''}</option>
              {inStream.map((s) => <option key={s.id} value={String(s.id)}>{s.label}{s.host_name ? ` · ${s.host_name}` : ''}</option>)}
            </select>
          </label>
          {(streams.length > 1 || stream) && (
            <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
              Stream
              <select value={stream} onChange={(e) => setStream(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }} data-obs-stream-filter>
                <option value="">All streams</option>
                {Array.from(new Set([...streams, ...(stream ? [stream] : [])])).map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </label>
          )}
          {agents.length > 0 && (
            <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
              Sub-agent
              <select value={agent} onChange={(e) => setAgent(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }} data-obs-agent-filter>
                <option value="">All agents</option>
                {agents.map((a) => <option key={a} value={a}>{a}</option>)}
              </select>
            </label>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
              Auto-refresh
              <select value={every} onChange={(e) => setEvery(Number(e.target.value))} className={SELECT} style={{ borderColor: T.border }} data-obs-auto-refresh>
                {REFRESH.map((o) => <option key={o.ms} value={o.ms}>{o.label}</option>)}
              </select>
            </label>
            <button type="button" className={`${btn} inline-flex items-center gap-1.5 bg-white`} style={{ borderColor: T.border, color: T.ink2 }}
              onClick={() => qc.invalidateQueries({ queryKey: ['ai-obs'] })} disabled={fetching} data-obs-refresh>
              <RefreshCw size={13} aria-hidden className={fetching ? 'animate-spin' : ''} style={{ color: T.base }} />{fetching ? 'Refreshing' : 'Refresh'}
            </button>
          </div>
        </div>
      )}
      <ReadingBanner rows={reading} />
      <OneWindow className="pr-1">
        {tab === 'dashboard' && <InsightsTab range={range} filters={filters} openSessions={() => setTab('sessions')} goConnect={() => router.push(TELEMETRY_SETUP)} />}
        {tab === 'sessions' && <SessionsTab range={range} filters={filters} goConnect={() => router.push(TELEMETRY_SETUP)} />}
        {tab === 'agents' && <AgentsTab range={range} filters={filters} initial={rawTab === 'graph' ? 'graph' : undefined} />}
        {tab === 'network' && <NetworkTab range={range} setRange={(v) => setRange(v)} />}
        {tab === 'tools' && <ToolsTab />}
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
