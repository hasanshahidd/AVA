'use client';

/** Administration > AI guardrails: one page, two tabs (Settings, Activity), each its own route so Back works. */
import Link from 'next/link';
import { ShieldAlert } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { GuardSettingsTab } from './_settings';
import { GuardActivityTab } from './_activity';
import { PcUsageRules } from './_pc_rules';

const TABS = [
  { key: 'settings', label: 'Settings', href: '/admin/ai-guardrails' },
  { key: 'activity', label: 'Activity', href: '/admin/ai-guardrails/activity' },
] as const;

export default function GuardrailsShell({ tab }: { tab: 'settings' | 'activity' }) {
  return (
    <div className="flex min-h-0 flex-col" data-ai-guardrails={tab}>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <ShieldAlert size={20} style={{ color: T.base }} aria-hidden /> AI guardrails
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            Safety checks around CAIVA&apos;s own AI features: what the AI is sent, what it answers, what it may do, and a record of every call.
          </p>
        </div>
        <nav className="flex gap-1 rounded-lg p-1" style={{ background: T.track }} aria-label="AI guardrails sections">
          {TABS.map((t) => (
            <Link key={t.key} href={t.href} aria-current={tab === t.key ? 'page' : undefined} data-guard-tab={t.key}
              className="rounded-md px-3.5 py-1.5 text-[13px] font-semibold"
              style={tab === t.key ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
              {t.label}
            </Link>
          ))}
        </nav>
      </div>
      <OneWindow className="pr-1">
        {tab === 'settings' ? (<>
          <h2 className="pb-2 text-[16px] font-bold" style={{ color: T.text }}>Guardrails
            <span className="ml-2 text-[12.5px] font-semibold" style={{ color: T.muted }}>block / mask, for CAIVA&apos;s AI features and calls through the CAIVA AI gateway</span></h2>
          <GuardSettingsTab />
          <PcUsageRules />
        </>) : <GuardActivityTab />}
      </OneWindow>
    </div>
  );
}
