'use client';

/** Sensitive departments (tenant setting ai_shadow_sensitive_departments, PUT /ai-inventory/settings, admin:settings:edit):
 *  unapproved AI used on a PC of one of these departments counts as higher risk. */
import Link from 'next/link';
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { usePermissions } from '@/hooks/usePermissions';
import { focusRing } from '@/lib/interactive/tokens';
import { errText } from '@/components/ai/ui';
import { saveAiSettings } from '../../assets/_ai/aiApi';
import type { Shadow } from './_api';

const BTN = `inline-flex cursor-pointer items-center rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB] disabled:opacity-60 ${focusRing}`;

export function SensitiveDepartments({ current }: { current: string[] }) {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const [text, setText] = useState<string | null>(null);   // null = not editing
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await saveAiSettings({ ai_shadow_sensitive_departments: (text ?? '').split(',').map((s) => s.trim()).filter(Boolean) });
      await qc.invalidateQueries({ queryKey: ['ai-inventory'] });
      setText(null);
    } catch (e) {
      setError(errText(e, 'change'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="flex flex-wrap items-center gap-2 rounded-[11px] border border-[#E2E5EC] bg-white px-3 py-2 text-[12px] text-[#334155]" data-shadow-sensitive>
      <b className="font-semibold">Sensitive departments</b>
      {text === null ? (
        <>
          <span className="text-[#64748B]">{current.length ? current.join(', ') : 'none set'}: AI used there counts as higher risk.</span>
          {hasPermission('admin:settings:edit') && <button type="button" className={BTN} onClick={() => setText(current.join(', '))}>Change</button>}
        </>
      ) : (
        <>
          <input value={text} onChange={(e) => setText(e.target.value)} aria-label="Sensitive departments, separated by commas"
            placeholder="Finance, Treasury, HR" className="w-[320px] rounded-md border border-[#D5DBE3] px-2 py-1 text-[12.5px]" />
          <button type="button" className={BTN} onClick={save} disabled={busy}>Save</button>
          <button type="button" className={BTN} onClick={() => setText(null)} disabled={busy}>Cancel</button>
          <span className="text-[11px] text-[#64748B]">The names as written in the asset inventory&apos;s Department, separated by commas.</span>
        </>
      )}
      {error && <span role="alert" className="text-[#B23A3A]">{error}</span>}
    </section>
  );
}

/** What CAIVA looks at for Shadow AI, and how to connect what is missing (hints ported from the ai-gov-gaps branch). */
const SOURCES: { key: 'network_watch' | 'browser_history' | 'netflow' | 'proxy' | 'identity'; what: string; how: string; href: string; link: string }[] = [
  { key: 'network_watch', what: 'Network watch on PCs', how: 'The CAIVA agent sees which programs talk to AI services.', href: '/ai/observability?tab=network', link: 'Network watch' },
  { key: 'browser_history', what: 'Browser history', how: 'The CAIVA agent (1.5.4 or later) or an agentless scan counts visits to AI websites only.', href: '/agents', link: 'Agents' },
  { key: 'netflow', what: 'NetFlow', how: 'Point your routers or firewalls at CAIVA (NetFlow, IPFIX or sFlow) to see AI services by network address, also from devices not in the inventory.', href: '/assets?tab=network&nv=traffic', link: 'Set up on the Traffic page' },
  { key: 'proxy', what: 'Web proxy log', how: "Send your web proxy's access log (Zscaler, Netskope or Squid) to CAIVA by syslog and mark the proxy on the Traffic page.", href: '/assets?tab=network&nv=traffic', link: 'Choose the proxy on the Traffic page' },
  { key: 'identity', what: 'Company sign-in', how: 'Connect Entra ID, Okta or Google Workspace to see the AI apps people connected with their company account.', href: '/admin/connectors?f.category=identity', link: 'Add an identity connector' },
];

export function ShadowSources({ setup }: { setup: Shadow['setup'] }) {
  const missing = SOURCES.filter((s) => !setup[s.key]);
  return (
    <section className="flex flex-col gap-1 rounded-[11px] border border-[#E2E5EC] bg-white px-3 py-2 text-[12px] text-[#334155]" data-shadow-sources>
      <span><b className="font-semibold">What CAIVA looks at</b>{' '}
        <span className="text-[#64748B]">PCs (apps, extensions, AI keys) always;{' '}
          {SOURCES.map((s, i) => (
            <span key={s.key}>{i ? ', ' : ''}{/^[A-Z][a-z]*( |$)/.test(s.what) ? s.what.charAt(0).toLowerCase() + s.what.slice(1) : s.what}: <b className={setup[s.key] ? 'font-semibold text-[#0F7A4A]' : 'font-semibold text-[#9A6410]'}>{setup[s.key] ? 'connected' : 'not connected'}</b></span>
          ))}.</span>
      </span>
      {missing.map((s) => (
        <span key={s.key} className="text-[11.5px] text-[#64748B]" data-not-connected={s.key}>
          {s.what}: {s.how} <Link href={s.href} className="font-semibold text-[#005B96] hover:underline">{s.link} →</Link>
        </span>
      ))}
    </section>
  );
}
