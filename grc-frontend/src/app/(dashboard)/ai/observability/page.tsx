'use client';

/** AI Governance > AI Observability (plan §8.27): what AI agents and LLM apps did (from their OpenTelemetry data and
 *  the AI gateway's request log), and whether it was allowed. Insights, sessions, the agent graph and behaviour,
 *  governance rules with their findings, review and discovery, and the onboarding of new sources with ingest keys. */
import { useQuery } from '@tanstack/react-query';
import { Activity } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { Segmented } from '@/components/ai/ui';
import { QK, RANGES, RANGE_KEYS, getSources, type Range } from './_api';
import { InsightsTab } from './_insights';
import { SessionsTab } from './_sessions';
import { GraphTab, BehaviourTab } from './_agents';
import { RulesTab } from './_rules';
import { ReviewTab } from './_review';
import { OnboardingTab } from './_onboarding';

const TABS = [
  { key: 'insights', label: 'Insights' }, { key: 'sessions', label: 'Sessions' }, { key: 'graph', label: 'Agent graph' },
  { key: 'behaviour', label: 'Agent behaviour' }, { key: 'rules', label: 'Rules & findings' },
  { key: 'review', label: 'Review & discovery' }, { key: 'onboarding', label: 'Connect & keys' },
] as const;
type Tab = (typeof TABS)[number]['key'];
const TAB_KEYS = TABS.map((t) => t.key);
const SCOPED: Tab[] = ['insights', 'sessions', 'graph', 'behaviour', 'review'];

export default function AiObservabilityPage() {
  const [tab, setTab] = useUrlState<Tab>('tab', 'insights', TAB_KEYS);
  const [range, setRange] = useUrlState<Range>('range', '24h', RANGE_KEYS, 'replace');
  const [src, setSrc] = useUrlState<string>('source', '', undefined, 'replace');
  const sources = useQuery({ queryKey: QK.sources, queryFn: getSources });
  const sourceId = /^\d+$/.test(src) ? Number(src) : null;
  const scoped = SCOPED.includes(tab);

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
          {tab !== 'review' && <Segmented label="Time range" value={range} options={RANGES} onChange={(v) => setRange(v)} />}
          <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>
            Source
            <select value={src} onChange={(e) => setSrc(e.target.value || null)} className={`rounded-md border bg-white px-2 py-1 text-[12.5px] font-normal ${focusRing}`}
              style={{ borderColor: T.border }} data-obs-source-filter>
              <option value="">All sources{tab !== 'review' && tab !== 'behaviour' ? ' and the AI gateway' : ''}</option>
              {(sources.data?.sources ?? []).map((s) => <option key={s.id} value={String(s.id)}>{s.label}{s.host_name ? ` · ${s.host_name}` : ''}</option>)}
            </select>
          </label>
        </div>
      )}
      <OneWindow className="pr-1">
        {tab === 'insights' && <InsightsTab range={range} sourceId={sourceId} openSessions={() => setTab('sessions')} goConnect={() => setTab('onboarding')} />}
        {tab === 'sessions' && <SessionsTab range={range} sourceId={sourceId} goConnect={() => setTab('onboarding')} />}
        {tab === 'graph' && <GraphTab range={range} sourceId={sourceId} />}
        {tab === 'behaviour' && <BehaviourTab range={range} sourceId={sourceId} />}
        {tab === 'rules' && <RulesTab />}
        {tab === 'review' && <ReviewTab range={range} />}
        {tab === 'onboarding' && <OnboardingTab />}
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
