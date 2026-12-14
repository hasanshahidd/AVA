'use client';

/** AI Governance > AI Observability (plan §8.27): what AI agents and LLM apps did (read by the CAIVA agent, sent as
 *  OpenTelemetry, or from the AI gateway's request log), and whether it was allowed. Tabs: Dashboard (with the policy
 *  hits), PCs (per PC: keys, AI traffic, gateway calls, apps and chats), Sessions, Agents (behaviour, and the graph of
 *  who called what), AI services (network), AI tools and Keys on PCs (moved here from the AI gateway). Moved out:
 *  human review to LLM Evaluations, the rule settings to Administration > AI guardrails, ingest keys and text capture
 *  to Administration > AI telemetry; their old ?tab= links still land there. */
import { useEffect, useMemo, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import { Activity, RefreshCw, Settings2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { btn } from '@/components/ai/ui';
import { DEFAULT_STREAM, RANGE_KEYS, type Filters, type Range } from './_api';
import { DateRange, coverRange, type Custom } from './_range';
import { ReadingChip, WaitingBanner, inScope, useSources } from './_reading';
import { SELECT, ScopeFilters } from './_scope';
import { InsightsTab } from './_insights';
import { SessionsTab } from './_sessions';
import { AgentsTab } from './_behaviour';
import { NetworkTab } from './_network';
import { ToolsTab } from './_tools';
import { OnboardingTab } from './_onboarding';
import { PcsTab } from './_pcs';
import { KeysOnPcsTab } from './_keys_on_pcs';

const TABS = [
  { key: 'dashboard', label: 'Dashboard' }, { key: 'pcs', label: 'PCs' }, { key: 'sessions', label: 'Sessions' }, { key: 'agents', label: 'Agents' },
  { key: 'network', label: 'AI services' }, { key: 'tools', label: 'AI tools' }, { key: 'keys', label: 'Keys on PCs' },
] as const;
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);
const SCOPED: Tab[] = ['dashboard', 'sessions', 'agents'];
/** Old ?tab= values: the tab they became, or the page they moved to. */
const OLD_TAB: Record<string, Tab> = { insights: 'dashboard', rules: 'dashboard', graph: 'agents', behaviour: 'agents' };
const MOVED: Record<string, string> = { review: '/ai/evaluations/review' };
const AUTO_REFRESH_MS = 60_000;
const TICK_MS = 10_000;
/** "updated 20 s ago" */
const ago = (t: number) => { const s = Math.round((Date.now() - t) / 1000); return s < 10 ? 'just now' : s < 60 ? `${s} s ago` : `${Math.round(s / 60)} min ago`; };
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
  const [app, setApp] = useUrlState<string>('app', '', undefined, 'replace');
  const [model, setModel] = useUrlState<string>('model', '', undefined, 'replace');
  // Settings (was Administration > AI telemetry): keep chat text or not, and set-up keys for in-house apps (OpenTelemetry)
  const [settingsOpen, setSettings] = useUrlState<string>('settings', '');
  const openSettings = () => setSettings('1');
  useEffect(() => { if (rawTab === 'onboarding') setSettings('1'); }, [rawTab, setSettings]);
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
  const filters = useMemo<Filters>(() => ({ host_id: hostId ?? undefined, source_id: sourceId ?? undefined, stream: stream || undefined,
    app: app || undefined, model: model || undefined }), [hostId, sourceId, stream, app, model]);
  const all = useMemo(() => sources.data?.sources ?? [], [sources.data]);
  const streams = useMemo(() => Array.from(new Set(all.map((s) => s.stream ?? DEFAULT_STREAM))).sort(), [all]);
  // the "still reading" banner follows the filters on the tabs that have them, else shows every PC
  const reading = all.filter((s) => !scoped || inScope(s, filters));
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
        <div className="flex flex-wrap items-center gap-2">
        <nav className="flex flex-wrap gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="AI Observability sections">
          {TABS.map((t) => (
            <button key={t.key} type="button" onClick={() => setTab(t.key)} aria-current={tab === t.key ? 'page' : undefined} data-obs-tab={t.key}
              className={`rounded-md px-3 py-1.5 text-[13px] font-semibold ${focusRing}`}
              style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
              {t.label}
            </button>
          ))}
        </nav>
        <button type="button" onClick={openSettings} aria-haspopup="dialog" data-obs-settings title="Keep chat text or not, and connect an in-house AI app"
          className={`inline-flex items-center gap-1.5 rounded-md border bg-white px-3 py-1.5 text-[12.5px] font-semibold ${focusRing}`} style={{ borderColor: T.border, color: T.base }}>
          <Settings2 size={14} aria-hidden /> Settings
        </button>
        <ReadingChip rows={reading} />
        </div>
      </div>
      {scoped && (
        <div className="flex flex-wrap items-center gap-2 pb-3" data-obs-filter-bar>
          <DateRange range={rangeKey} custom={custom}
            onPick={(r) => { setFrom(null); setTo(null); setRange(r); setPicked(true); }}
            onCustom={(since, until) => { setFrom(since); setTo(until ?? null); setPicked(true); }} />

          <ScopeFilters hostId={hostId} sourceId={sourceId} app={app} model={model} stream={stream} sources={all}
            gatewayHint={tab !== 'agents' && !stream && !hostId && !sourceId && !model}
            set={{ host: setHost, source: setSrc, app: setApp, model: setModel }} />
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
      <WaitingBanner />
      <OneWindow className="pr-1">
        {tab === 'dashboard' && <InsightsTab range={range} filters={filters} openSessions={() => setTab('sessions')} goConnect={openSettings} />}
        {tab === 'sessions' && <SessionsTab range={range} custom={custom} asked={picked} filters={filters} goConnect={openSettings} />}
        {tab === 'agents' && <AgentsTab range={range} filters={filters} initial={rawTab === 'graph' ? 'graph' : undefined} />}
        {tab === 'network' && <NetworkTab range={range} setRange={(v) => setRange(v)} />}
        {tab === 'tools' && <ToolsTab />}
        {tab === 'pcs' && <PcsTab />}
        {tab === 'keys' && <KeysOnPcsTab />}
      </OneWindow>
      {settingsOpen && (
        <RightSlidePanel isOpen onClose={() => setSettings(null)} title="AI Observability settings" width="w-full max-w-[920px]"
          subtitle="Whether the text of prompts and replies copied from PCs is kept, and for how long. Then, only for in-house AI apps that send their own usage data (OpenTelemetry): their set-up keys. The CAIVA agent needs none of it.">
          <OnboardingTab />
        </RightSlidePanel>
      )}
      <ConfirmHost />
    </div>
  );
}
