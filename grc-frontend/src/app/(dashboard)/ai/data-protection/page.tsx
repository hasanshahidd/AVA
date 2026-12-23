'use client';

/** AI Governance > Data protection: the one place for masking. What CAIVA hides (secrets, cards, CNIC, IBAN …), where
 *  it hides it (AI gateway, AI Observability, Help Desk AI, the browser) with those places' text-saving and keep-time
 *  settings (moved here from AI gateway → Settings and AI Observability → Settings), the browser guard that warns or
 *  blocks before staff send such data to AI websites, and a test box. Tabs: Overview / Browser / Try it (?tab=).
 *  Data: GET /data-protection (assets:ai_governance:view); changes only when it says can_edit. */
import { useQuery } from '@tanstack/react-query';
import { Ban, EyeOff, ShieldCheck, TriangleAlert, Activity } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Failed } from '@/components/ai/ui';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { Kpi } from '../overview/_parts';
import { QK, errText, getMain, type DataProtection } from './_api';
import { OverviewTab } from './_overview';
import { BrowserTab, type BrowserView } from './_browser';
import { TryTab } from './_try';

const TABS = [{ key: 'overview', label: 'Overview' }, { key: 'browser', label: 'Browser' }, { key: 'try', label: 'Try it' }] as const;
type Tab = (typeof TABS)[number]['key'];
const statusOf = (e: unknown) => (e as { response?: { status?: number } } | null)?.response?.status ?? 0;
const num = (n: number | null | undefined) => (n == null ? '—' : n.toLocaleString());

function Tiles({ d, loading, failed, openEvents }: {
  d?: DataProtection; loading: boolean; failed: boolean; openEvents: (action: 'blocked' | 'warned') => void;
}) {
  if (loading) {
    return (
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4" aria-busy="true" aria-label="Loading the last 7 days">
        {[0, 1, 2, 3].map((i) => <div key={i} className="h-[96px] animate-pulse rounded-[11px]" style={{ background: T.track }} />)}
      </div>
    );
  }
  if (failed) return null;   // the tab below says what failed, with Try again
  const c = d?.counts_7d;
  const missing = 'Could not be counted just now';
  const off = d && !d.places.browser.enabled;
  return (
    <section className="grid grid-cols-2 gap-2 lg:grid-cols-4" style={{ gridAutoRows: '1fr' }} aria-label="Last 7 days" data-dp-tiles>
      <Kpi n={num(c?.gateway?.masked)} label="Hidden in gateway calls" icon={EyeOff} href="/ai/gateway?tab=activity&view=requests"
        sub={c?.gateway?.masked == null ? missing : 'Calls with secrets or personal data hidden'}
        tip="AI gateway calls in which CAIVA hid secrets or personal data (by the guardrails, or in the saved copy)." />
      <Kpi n={num(c?.observability?.rule_hits)} label="Found on PCs" icon={Activity} href="/ai/observability?tab=dashboard&range=7d"
        sub={c?.observability?.rule_hits == null ? missing : 'Secrets or personal data in AI chats on PCs'}
        tip="Times the 'secrets or personal data in prompts' rule flagged an AI chat on a PC." />
      <Kpi n={num(c?.browser?.blocked)} label="Blocked in the browser" icon={Ban} tone={c?.browser?.blocked ? '#9A3412' : undefined} onClick={() => openEvents('blocked')}
        sub={off ? 'Browser protection is off' : c?.browser?.blocked == null ? missing : 'Stopped before it reached an AI website'}
        tip="Pastes or sends the browser extension stopped on an AI website." />
      <Kpi n={num(c?.browser?.warned)} label="Warned in the browser" icon={TriangleAlert} tone={c?.browser?.warned ? '#92400E' : undefined} onClick={() => openEvents('warned')}
        sub={off ? 'Browser protection is off' : c?.browser?.warned == null ? missing
          : `${num(c?.browser?.sent_anyway)} sent anyway · ${num(c?.browser?.masked)} masked first`}
        tip="Times the browser extension warned someone before they sent data to an AI website." />
    </section>
  );
}

export default function DataProtectionPage() {
  const [tab, setTab] = useUrlState<Tab>('tab', 'overview', TABS.map((t) => t.key));
  const [view, setView] = useUrlState<BrowserView>('view', 'settings', ['settings', 'setup', 'events']);
  const [, setAction] = useUrlState<string>('action', '', undefined, 'replace');
  const q = useQuery({ queryKey: QK.main, queryFn: getMain, staleTime: 30_000, retry: (n, e) => statusOf(e) !== 403 && n < 2 });
  const forbidden = statusOf(q.error) === 403;
  const openEvents = (a: 'blocked' | 'warned') => { setTab('browser'); setView('events'); setAction(a); };
  const failed = q.isError || (!q.isLoading && !q.data);
  const mainError = failed ? (
    <Failed message={forbidden ? 'You need the AI governance view permission to see Data protection.' : errText(q.error, 'load')}
      onRetry={forbidden ? undefined : () => q.refetch()} />
  ) : null;

  return (
    <div className="flex min-h-0 flex-col" data-data-protection={tab}>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <ShieldCheck size={20} style={{ color: T.base }} aria-hidden /> Data protection
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            What CAIVA hides (passwords, card numbers, CNICs and more), where it hides it, and how the browser stops staff sending it to AI websites.
          </p>
        </div>
        <nav className="flex flex-wrap gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="Data protection sections">
          {TABS.map((t) => (
            <button key={t.key} type="button" onClick={() => setTab(t.key)} aria-current={tab === t.key ? 'page' : undefined} data-dp-tab={t.key}
              className={`rounded-md px-3.5 py-1.5 text-[13px] font-semibold ${focusRing}`}
              style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
              {t.label}
            </button>
          ))}
        </nav>
      </div>
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {!forbidden && <Tiles d={q.data} loading={q.isLoading} failed={failed} openEvents={openEvents} />}
          {tab === 'overview' && (mainError ?? (q.data && <OverviewTab d={q.data} goBrowser={() => { setTab('browser'); setView('settings'); }} />))}
          {tab === 'browser' && (forbidden ? mainError : <BrowserTab d={q.data} loading={q.isLoading} error={mainError} view={view} setView={(v) => setView(v)} />)}
          {tab === 'try' && (forbidden ? mainError : <TryTab browserOn={q.data?.places.browser.enabled} />)}
        </div>
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
