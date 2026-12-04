'use client';

/** Network monitoring settings: thresholds, who gets notified, retention, and how to point devices at CAIVA. */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle } from 'lucide-react';
import { netmonApi, type AlarmSeverity, type NetmonSettings } from '@/lib/netmonApi';
import { CARD_SHADOW, Loading } from '../../dashboard/_components/kit';
import { ago } from './Alarms';
import Channels, { TestButton } from './Channels';

/** Says plainly when polling is off, has nothing to poll, or looks stopped (no poll for 3 rounds). Uses the SAVED
 * settings, not the unsaved checkbox. */
function pollNote(enabled: boolean, devices: number, last: string | null | undefined) {
  const box = (tone: 'warn' | 'info', body: React.ReactNode) => (
    <div role={tone === 'warn' ? 'alert' : 'status'} className={`flex flex-wrap items-center gap-x-3 gap-y-2 rounded-[10px] px-3 py-2 text-[12px] ${tone === 'warn' ? 'bg-[#FEF7E6] text-[#92400E]' : 'bg-[#EEF4FB] text-[#1E3A5F]'}`}>
      <AlertTriangle size={14} className="shrink-0" aria-hidden /><span className="min-w-0 flex-1">{body}</span>
    </div>);
  if (!enabled) return box('info', 'Monitoring is off: devices are not polled and no new alarms are raised from polling. Traps and syslog are still received.');
  if (!devices) return box('info', 'No SNMP devices to poll yet. Add a switch, router or firewall with its SNMP login in DB & Device Health.');
  const mins = last ? (Date.now() - new Date(last).getTime()) / 60_000 : Infinity;
  if (mins <= 15) return null;
  return box('warn', <><b>Polling looks stopped.</b> {last ? `The last poll was ${ago(last)}` : 'No poll has run yet'}, but it should run every 5 minutes. Usually the CAIVA background worker (Celery worker and beat) is not running: ask your administrator to start it. <b>Poll now</b> below checks the devices once.</>);
}

const errText = (e: unknown) => { const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail; return typeof d === 'string' ? d : 'Could not save'; };

export default function MonSettings() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['netmon', 'settings'], queryFn: () => netmonApi.settings().then((r) => r.data) });
  const [s, setS] = useState<NetmonSettings | null>(null);
  const [emails, setEmails] = useState('');
  useEffect(() => { if (q.data) { setS(q.data.settings); setEmails(q.data.settings.notify.emails.join(', ')); } }, [q.data]);
  const save = useMutation({
    mutationFn: () => netmonApi.saveSettings({ ...s!, notify: { ...s!.notify, emails: emails.split(/[,\s;]+/).map((x) => x.trim()).filter(Boolean) } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['netmon'] }),
  });
  const poll = useMutation({ mutationFn: () => netmonApi.pollNow().then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: ['netmon'] }) });
  if (q.isLoading || !s) return <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}><Loading rows={5} /></div>;
  const set = <K extends keyof NetmonSettings>(k: K, v: NetmonSettings[K]) => setS({ ...s, [k]: v });
  const setN = <K extends keyof NetmonSettings['notify']>(k: K, v: NetmonSettings['notify'][K]) => setS({ ...s, notify: { ...s.notify, [k]: v } });
  const num = (k: 'util_warn' | 'util_crit' | 'util_samples' | 'err_pct' | 'cpu_pct' | 'mem_pct', label: string, unit: string, min: number, max: number, step = 1) => (
    <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">{label}
      <span className="flex items-center gap-1.5"><input type="number" min={min} max={max} step={step} value={s[k]} onChange={(e) => set(k, Number(e.target.value))}
        className="h-9 w-24 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" /><span className="font-normal text-[#64748B]">{unit}</span></span></label>);
  const d = q.data!;
  const formNotify = { ...s.notify, emails: emails.split(/[,\s;]+/).map((x) => x.trim()).filter(Boolean) };
  return (
    <form className="grid gap-3 xl:grid-cols-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <section className={`flex flex-col gap-3 rounded-[14px] bg-white p-4 ${CARD_SHADOW}`}>
        <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Monitoring</h2>
        <label className="inline-flex items-center gap-2 text-[12.5px]"><input type="checkbox" checked={s.enabled} onChange={(e) => set('enabled', e.target.checked)} />Poll devices every 5 minutes</label>
        <dl className="m-0 grid grid-cols-3 gap-2 rounded-[10px] bg-[#F8FAFC] px-3 py-2.5 text-[12px]">
          <div><dt className="text-[11px] text-[#64748B]">SNMP devices</dt><dd className="m-0 font-semibold tabular-nums text-[#0F172A]">{d.devices}</dd></div>
          <div><dt className="text-[11px] text-[#64748B]">Last poll</dt><dd className="m-0 font-semibold text-[#0F172A]">{d.last_poll ? ago(d.last_poll) : 'Never'}</dd></div>
          <div><dt className="text-[11px] text-[#64748B]">Last trap / syslog</dt><dd className="m-0 font-semibold text-[#0F172A]">{d.last_event ? ago(d.last_event) : 'None yet'}</dd></div>
        </dl>
        {pollNote(q.data!.settings.enabled, d.devices, d.last_poll)}
        <p className="m-0 text-[12px] text-[#475569]">Devices are the SNMP logins in <Link href="/db-health?tab=list" className="font-semibold text-[#28578F] underline">DB & Device Health</Link>; add a switch there to monitor it here.</p>
        <div className="flex flex-wrap gap-4">
          {num('util_warn', 'Busy link at', '% of speed', 1, 100)}
          {num('util_crit', 'Saturated link at', '% of speed', 1, 100)}
          {num('util_samples', 'For', 'polls in a row', 1, 12)}
          {num('err_pct', 'Interface errors at', '% of packets', 0.01, 100, 0.01)}
          {num('cpu_pct', 'Device CPU at', '% busy', 1, 100)}
          {num('mem_pct', 'Device memory at', '% used', 1, 100)}
        </div>
        <p className="m-0 text-[11.5px] text-[#64748B]">A link alarms only after it stays over the line for that many polls, so a short burst is not a problem. A port that goes down alarms when it was up before, or when the map shows it as a link to another device. CPU and memory alarm after two polls in a row over the line.</p>
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => poll.mutate()} disabled={poll.isPending} className="inline-flex h-8 items-center rounded-[9px] border border-[#D7DCE3] bg-white px-3 text-[12px] font-medium text-[#334155] disabled:opacity-50">{poll.isPending ? 'Polling…' : 'Poll now'}</button>
          {poll.data && <span className="text-[12px] text-[#475569]">{poll.data.skipped ?? `${poll.data.devices ?? 0} polled${poll.data.unreachable ? `, ${poll.data.unreachable} not answering` : ''}`}</span>}
          {poll.isError && <span className="text-[12px] text-[#991B1B]">{errText(poll.error)}</span>}
        </div>
      </section>

      <section className={`flex flex-col gap-3 rounded-[14px] bg-white p-4 ${CARD_SHADOW}`}>
        <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Who is notified</h2>
        <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Emails
          <span className="flex flex-wrap items-center gap-2"><input value={emails} onChange={(e) => setEmails(e.target.value)} placeholder="noc@company.com, oncall@company.com" className="h-9 min-w-[220px] flex-1 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" />
            <TestButton channel="emails" notify={formNotify} disabled={!formNotify.emails.length} /></span></label>
        {(['slack', 'teams', 'webhook'] as const).map((k) => (
          <label key={k} className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">{k === 'slack' ? 'Slack incoming webhook' : k === 'teams' ? 'Microsoft Teams webhook' : 'Generic webhook (JSON POST)'}
            <span className="flex flex-wrap items-center gap-2"><input value={s.notify[k] ?? ''} onChange={(e) => setN(k, e.target.value || null)} placeholder="https://…" className="h-9 min-w-[220px] flex-1 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" />
              <TestButton channel={k} notify={formNotify} disabled={!s.notify[k]} /></span></label>))}
        <div className="flex flex-wrap items-end gap-4">
          <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Notify from
            <select value={s.notify.min_severity} onChange={(e) => setN('min_severity', e.target.value as AlarmSeverity)} className="h-9 rounded-[9px] border border-[#D7DCE3] bg-white px-2 text-[12.5px] font-normal">
              <option value="critical">Critical only</option><option value="major">Major and worse</option><option value="minor">Minor and worse</option><option value="warning">Warnings and worse</option></select></label>
          <label className="inline-flex items-center gap-2 pb-2 text-[12.5px]"><input type="checkbox" checked={s.notify.on_resolve} onChange={(e) => setN('on_resolve', e.target.checked)} />Also when it clears</label>
        </div>
        <p className="m-0 text-[11.5px] text-[#64748B]">Symptoms of an upstream outage and alarms inside a maintenance window are never sent. A flapping alarm sends at most once every 30 minutes.</p>
      </section>

      <section className={`flex flex-col gap-3 rounded-[14px] bg-white p-4 xl:col-span-2 ${CARD_SHADOW}`}>
        <Channels notify={s.notify} onChange={(n) => setS({ ...s, notify: n })} whatsappReady={d.whatsapp_ready} sent={d.sent ?? []} />
      </section>

      <section className={`flex flex-col gap-2 rounded-[14px] bg-white p-4 xl:col-span-2 ${CARD_SHADOW}`}>
        <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Send traps and syslog to CAIVA</h2>
        <p className="m-0 text-[12px] text-[#475569]">Point each device at the CAIVA collector&apos;s address: SNMP traps to UDP 162, syslog to UDP 514. Only devices in the inventory are accepted; for SNMPv2c traps, the device&apos;s community must match the one saved in DB & Device Health.</p>
        <p className="m-0 text-[12px] text-[#475569]">SNMPv3 traps and informs work too, and are the safer choice: CAIVA checks and decrypts them with the device&apos;s v3 user from DB & Device Health (SHA / SHA-256 / MD5, AES-128), so use the same user, passwords and security level on the device. Informs are confirmed back to the device, so it stops resending.</p>
        <pre className="m-0 overflow-x-auto rounded-[10px] bg-[#0F172A] p-3 text-[11.5px] leading-relaxed text-[#E2E8F0]">{`! Cisco IOS
snmp-server enable traps snmp linkdown linkup coldstart warmstart
snmp-server host <caiva-collector-ip> version 2c <community>
! or, with SNMPv3 (user as saved in DB & Device Health):
! snmp-server host <caiva-collector-ip> version 3 priv <v3-user>
logging host <caiva-collector-ip>
logging trap warnings`}</pre>
        <div className="flex flex-wrap gap-4">
          <label className="flex items-center gap-1.5 text-[12px] text-[#334155]">Keep traps / syslog
            <input type="number" min={1} max={90} value={s.event_retention_days} onChange={(e) => set('event_retention_days', Number(e.target.value))} className="h-8 w-20 rounded-[9px] border border-[#D7DCE3] px-2 text-[12px]" />days</label>
          <label className="flex items-center gap-1.5 text-[12px] text-[#334155]">Keep traffic samples
            <input type="number" min={1} max={30} value={s.sample_retention_days} onChange={(e) => set('sample_retention_days', Number(e.target.value))} className="h-8 w-20 rounded-[9px] border border-[#D7DCE3] px-2 text-[12px]" />days</label>
          <label className="flex items-center gap-1.5 text-[12px] text-[#334155]">Keep hourly averages
            <input type="number" min={7} max={400} value={s.hourly_retention_days ?? 90} onChange={(e) => set('hourly_retention_days', Number(e.target.value))} className="h-8 w-20 rounded-[9px] border border-[#D7DCE3] px-2 text-[12px]" />days</label>
          <label className="flex items-center gap-1.5 text-[12px] text-[#334155]">Keep daily averages
            <input type="number" min={30} max={1830} value={s.daily_retention_days ?? 730} onChange={(e) => set('daily_retention_days', Number(e.target.value))} className="h-8 w-20 rounded-[9px] border border-[#D7DCE3] px-2 text-[12px]" />days</label>
        </div>
      </section>

      <div className="flex items-center gap-3 xl:col-span-2">
        <button type="submit" disabled={save.isPending} style={{ color: '#fff' }} className="inline-flex h-9 items-center rounded-[10px] bg-[#28578F] px-4 text-[12.5px] font-semibold disabled:opacity-50">{save.isPending ? 'Saving…' : 'Save settings'}</button>
        {save.isSuccess && <span className="text-[12px] text-[#166534]">Saved.</span>}
        {save.isError && <span role="alert" className="text-[12px] text-[#991B1B]">{errText(save.error)}</span>}
      </div>
    </form>
  );
}
