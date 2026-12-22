'use client';

/** AI Governance > AI gateway (plan §8.23 / §8.24): the OpenAI-compatible gateway your own apps call, two separate
 *  ways (owner 2026-12-14), each key bound to one of them. Four tabs: CAIVA's own model (1A: keys on CAIVA's built-in
 *  model, CAIVA's bill), Your own AI account (1B: the organization's own provider accounts, each with its own CAIVA
 *  keys, its own bill), Activity (traffic split by account, the request log, programs going around the gateway) and
 *  Settings. The URL keys stay keys / providers / activity so old links work. */
import { useEffect, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { Network } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Segmented } from '@/components/ai/ui';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { type Metric, type Range, type SplitBy } from './_api';
import { OverviewTab } from './_overview';
import { BypassTab } from './_bypass';
import { RequestsTab } from './_requests';
import { RequestDrawer } from './_detail';
import { KeysTab } from './_keys';
import { SettingsTab } from './_settings';
import { ProvidersTab } from './_providers';
import { McpTab } from './_mcp';

const TABS = [
  { key: 'keys', label: "CAIVA's own model" }, { key: 'providers', label: 'Your own AI account' }, { key: 'activity', label: 'Activity' },
  { key: 'mcp', label: 'Agent tools (MCP)' }, { key: 'settings', label: 'Settings' },
] as const;
/** Old tabs, now inside another one (their links keep working). */
const MERGED: Record<string, { tab: Tab; view?: ActivityView }> = {
  requests: { tab: 'activity', view: 'requests' }, bypass: { tab: 'activity', view: 'bypass' }, routes: { tab: 'providers' },
  overview: { tab: 'activity', view: 'traffic' },
};
const VIEWS = [{ value: 'traffic', label: 'Traffic' }, { value: 'requests', label: 'Request log' }, { value: 'bypass', label: 'Apps going around the gateway' }] as const;
type ActivityView = (typeof VIEWS)[number]['value'];
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);
/** Old ?tab= values of tabs that moved to another page. Keys on PCs is AI Observability's: it needs no gateway. */
const MOVED: Record<string, string> = { pckeys: '/ai/observability?tab=keys' };

export default function AiGatewayPage() {
  const router = useRouter();
  const rawTab = useSearchParams()?.get('tab') ?? '';
  useEffect(() => { if (MOVED[rawTab]) router.replace(MOVED[rawTab]); }, [rawTab, router]);
  const [tab, setTab] = useUrlState<Tab>('tab', 'keys', TAB_KEYS);
  const [view, setView] = useUrlState<ActivityView>('view', 'traffic', ['traffic', 'requests', 'bypass'], 'replace');
  useEffect(() => {
    const m = MERGED[rawTab];
    if (!m) return;
    setTab(m.tab);
    if (m.view) setView(m.view);
  }, [rawTab, setTab, setView]);
  const [range, setRange] = useUrlState<Range>('range', '24h', ['24h', '7d', '30d'], 'replace');
  const [by, setBy] = useUrlState<SplitBy>('by', 'model', ['model', 'key', 'app', 'user', 'account'], 'replace');
  const [metric, setMetric] = useUrlState<Metric>('metric', 'requests', ['requests', 'tokens', 'cost'], 'replace');
  const [req, setReq] = useUrlState<string>('req', '');
  const [preset, setPreset] = useState<{ n: number; f: Record<string, string> }>({ n: 0, f: {} });

  const openRequests = (f: Record<string, string>) => {
    setPreset((p) => ({ n: p.n + 1, f: { range, ...f } }));
    setView('requests');
    setTab('activity');
  };
  const reqId = /^\d+$/.test(req) ? Number(req) : null;

  return (
    <div className="flex min-h-0 flex-col" data-ai-gateway={tab}>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <Network size={20} style={{ color: T.base }} aria-hidden /> AI gateway
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            One OpenAI-compatible address for your own apps, two separate ways: <b>CAIVA&apos;s own model</b> (CAIVA&apos;s key, on CAIVA&apos;s AI usage) or <b>your own AI account</b> (your key, your bill). Each CAIVA key uses one of them; every call is checked by the AI guardrails, kept within its key&apos;s budget and recorded here.
          </p>
        </div>
        <nav className="flex flex-wrap gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="AI gateway sections">
          {TABS.map((t) => (
            <button key={t.key} type="button" onClick={() => setTab(t.key)} aria-current={tab === t.key ? 'page' : undefined} data-gateway-tab={t.key}
              className={`rounded-md px-3.5 py-1.5 text-[13px] font-semibold ${focusRing}`}
              style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
              {t.label}
            </button>
          ))}
        </nav>
      </div>
      <OneWindow className="pr-1">
        {tab === 'keys' && <KeysTab openRequests={openRequests} />}
        {tab === 'providers' && (
          <div className="flex flex-col gap-6 pb-4" data-gateway-providers-routes>
            <ProvidersTab openRequests={openRequests} />
          </div>
        )}
        {tab === 'mcp' && <McpTab />}
        {tab === 'settings' && <div className="max-w-3xl pb-4" data-gateway-settings><SettingsTab /></div>}
        {tab === 'activity' && (
          <div className="flex flex-col gap-3">
            <div className="flex">
              <Segmented label="Activity" value={view} options={VIEWS} onChange={(v) => setView(v)} />
            </div>
            {view === 'traffic' ? (
              <OverviewTab trafficOnly range={range} setRange={(v) => setRange(v)} by={by} setBy={(v) => setBy(v)} metric={metric} setMetric={(v) => setMetric(v)}
                openRequests={openRequests} goProviders={() => setTab('providers')} goKeys={() => setTab('keys')} />
            ) : view === 'requests' ? <RequestsTab key={preset.n} preset={preset.f} openRequest={(id) => setReq(String(id))} />
              : <BypassTab goRoutes={() => setTab('providers')} />}
          </div>
        )}
      </OneWindow>
      <RequestDrawer id={reqId} onClose={() => setReq(null)} />
      <ConfirmHost />
    </div>
  );
}
