'use client';

/** AI Governance > AI gateway (plan §8.23 / §8.24): the OpenAI-compatible gateway your own apps call. Four tabs:
 *  Start (its two ways, CAIVA's AI or your own key, each with its steps; then traffic), Keys & access, Providers &
 *  routes, and Activity (the request log, and programs going around the gateway). Settings and "Connect your app"
 *  open from the header. */
import { useEffect, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { Network, Plug, Settings2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Segmented } from '@/components/ai/ui';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { type Metric, type Range, type SplitBy } from './_api';
import { OverviewTab } from './_overview';
import { BypassTab } from './_bypass';
import { Connect } from './_connect';
import { RequestsTab } from './_requests';
import { RequestDrawer } from './_detail';
import { KeysTab } from './_keys';
import { RoutesTab } from './_routes';
import { SettingsTab } from './_settings';
import { ProvidersTab } from './_providers';

const TABS = [
  { key: 'overview', label: 'Start' }, { key: 'keys', label: 'Keys & access' },
  { key: 'providers', label: 'Providers & routes' }, { key: 'activity', label: 'Activity' },
] as const;
/** Old tabs, now inside another one (their links keep working). */
const MERGED: Record<string, { tab: Tab; view?: ActivityView }> = {
  requests: { tab: 'activity', view: 'requests' }, bypass: { tab: 'activity', view: 'bypass' }, routes: { tab: 'providers' }, settings: { tab: 'overview' },
};
const VIEWS = [{ value: 'requests', label: 'Request log' }, { value: 'bypass', label: 'Apps going around the gateway' }] as const;
type ActivityView = (typeof VIEWS)[number]['value'];
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);
/** Old ?tab= values of tabs that moved to another page. Keys on PCs is AI Observability's: it needs no gateway. */
const MOVED: Record<string, string> = { pckeys: '/ai/observability?tab=keys' };

export default function AiGatewayPage() {
  const router = useRouter();
  const rawTab = useSearchParams()?.get('tab') ?? '';
  useEffect(() => { if (MOVED[rawTab]) router.replace(MOVED[rawTab]); }, [rawTab, router]);
  const [tab, setTab] = useUrlState<Tab>('tab', 'overview', TAB_KEYS);
  const [view, setView] = useUrlState<ActivityView>('view', 'requests', ['requests', 'bypass'], 'replace');
  const [settings, setSettings] = useState(false);
  useEffect(() => {
    const m = MERGED[rawTab];
    if (!m) return;
    setTab(m.tab);
    if (m.view) setView(m.view);
    if (rawTab === 'settings') setSettings(true);
  }, [rawTab, setTab, setView]);
  const [range, setRange] = useUrlState<Range>('range', '24h', ['24h', '7d', '30d'], 'replace');
  const [by, setBy] = useUrlState<SplitBy>('by', 'model', ['model', 'key', 'app', 'user'], 'replace');
  const [metric, setMetric] = useUrlState<Metric>('metric', 'requests', ['requests', 'tokens', 'cost'], 'replace');
  const [req, setReq] = useUrlState<string>('req', '');
  const [preset, setPreset] = useState<{ n: number; f: Record<string, string> }>({ n: 0, f: {} });
  const [connect, setConnect] = useState(false);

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
            One OpenAI-compatible address for your own apps: every call is checked by the AI guardrails, kept within its key&apos;s budget and recorded here.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
        <nav className="flex flex-wrap gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="AI gateway sections">
          {TABS.map((t) => (
            <button key={t.key} type="button" onClick={() => setTab(t.key)} aria-current={tab === t.key ? 'page' : undefined} data-gateway-tab={t.key}
              className={`rounded-md px-3.5 py-1.5 text-[13px] font-semibold ${focusRing}`}
              style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
              {t.label}
            </button>
          ))}
        </nav>
        <button type="button" onClick={() => setSettings(true)} aria-haspopup="dialog" data-gateway-settings
          className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-[12.5px] font-semibold ${focusRing}`} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }}>
          <Settings2 size={14} aria-hidden /> Settings
        </button>
        <button type="button" onClick={() => setConnect(true)} aria-haspopup="dialog" data-connect-open
          className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-[12.5px] font-semibold ${focusRing}`} style={{ borderColor: T.border, color: T.base, background: '#fff' }}>
          <Plug size={14} aria-hidden /> Connect your app
        </button>
        </div>
      </div>
      <OneWindow className="pr-1">
        {tab === 'overview' && (
          <OverviewTab range={range} setRange={(v) => setRange(v)} by={by} setBy={(v) => setBy(v)} metric={metric} setMetric={(v) => setMetric(v)}
            openRequests={openRequests} goProviders={() => setTab('providers')} goKeys={() => setTab('keys')} openConnect={() => setConnect(true)} />
        )}
        {tab === 'keys' && <KeysTab openRequests={openRequests} />}
        {tab === 'providers' && (
          <div className="flex flex-col gap-6 pb-4" data-gateway-providers-routes>
            <ProvidersTab />
            <RoutesTab />
          </div>
        )}
        {tab === 'activity' && (
          <div className="flex flex-col gap-3">
            <div className="flex">
              <Segmented label="Activity" value={view} options={VIEWS} onChange={(v) => setView(v)} />
            </div>
            {view === 'requests' ? <RequestsTab key={preset.n} preset={preset.f} openRequest={(id) => setReq(String(id))} />
              : <BypassTab goRoutes={() => setTab('providers')} />}
          </div>
        )}
      </OneWindow>
      <RightSlidePanel isOpen={settings} onClose={() => setSettings(false)} width="w-full max-w-2xl"
        title={<span className="inline-flex items-center gap-2"><Settings2 size={16} aria-hidden />AI gateway settings</span>}>
        <SettingsTab />
      </RightSlidePanel>
      <RightSlidePanel isOpen={connect} onClose={() => setConnect(false)} width="w-full max-w-2xl"
        title={<span className="inline-flex items-center gap-2"><Plug size={16} aria-hidden />Connect your app</span>}>
        <Connect />
      </RightSlidePanel>
      <RequestDrawer id={reqId} onClose={() => setReq(null)} />
      <ConfirmHost />
    </div>
  );
}
