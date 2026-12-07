'use client';

/** AI Governance > AI gateway (plan §8.23 / §8.24): the OpenAI-compatible gateway your own apps call. Overview,
 *  route health, the request log (with each call's prompt and reply for administrators), keys, routes and
 *  settings with the "Connect your app" panel. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Network } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { QK, getRoutes, type Metric, type Range, type SplitBy } from './_api';
import { OverviewTab } from './_overview';
import { HealthTab } from './_health';
import { RequestsTab } from './_requests';
import { RequestDrawer } from './_detail';
import { KeysTab } from './_keys';
import { RoutesTab } from './_routes';
import { SettingsTab } from './_settings';

const TABS = [
  { key: 'overview', label: 'Overview' }, { key: 'health', label: 'Health' }, { key: 'requests', label: 'Request log' },
  { key: 'keys', label: 'Keys' }, { key: 'routes', label: 'Routes' }, { key: 'settings', label: 'Settings' },
] as const;
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);

export default function AiGatewayPage() {
  const [tab, setTab] = useUrlState<Tab>('tab', 'overview', TAB_KEYS);
  const [range, setRange] = useUrlState<Range>('range', '24h', ['24h', '7d', '30d'], 'replace');
  const [by, setBy] = useUrlState<SplitBy>('by', 'model', ['model', 'key', 'app', 'user'], 'replace');
  const [metric, setMetric] = useUrlState<Metric>('metric', 'requests', ['requests', 'tokens', 'cost'], 'replace');
  const [req, setReq] = useUrlState<string>('req', '');
  const [preset, setPreset] = useState<{ n: number; f: Record<string, string> }>({ n: 0, f: {} });
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const hasRoutes = routes.data ? routes.data.routes.length > 0 : null;

  const openRequests = (f: Record<string, string>) => {
    setPreset((p) => ({ n: p.n + 1, f: { range, ...f } }));
    setTab('requests');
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
        {tab === 'overview' && (
          <OverviewTab range={range} setRange={(v) => setRange(v)} by={by} setBy={(v) => setBy(v)} metric={metric} setMetric={(v) => setMetric(v)}
            openRequests={openRequests} openRequest={(id) => setReq(String(id))} hasRoutes={hasRoutes} goRoutes={() => setTab('routes')} />
        )}
        {tab === 'health' && <HealthTab goRoutes={() => setTab('routes')} openRequests={openRequests} />}
        {tab === 'requests' && <RequestsTab key={preset.n} preset={preset.f} openRequest={(id) => setReq(String(id))} />}
        {tab === 'keys' && <KeysTab openRequests={openRequests} />}
        {tab === 'routes' && <RoutesTab />}
        {tab === 'settings' && <SettingsTab />}
      </OneWindow>
      <RequestDrawer id={reqId} onClose={() => setReq(null)} />
      <ConfirmHost />
    </div>
  );
}
