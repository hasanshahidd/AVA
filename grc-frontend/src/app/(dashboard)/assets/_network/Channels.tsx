'use client';

/** Phone and chat channels for network alarms (SMS, Telegram, WhatsApp) + "Send test" for every channel.
 * Secrets come back masked (••••1234): leaving them as they are keeps the saved value. */
import { useState } from 'react';
import Link from 'next/link';
import { useMutation } from '@tanstack/react-query';
import { CircleCheck, CircleAlert, MessageSquareText, Send, Smartphone } from 'lucide-react';
import { netmonApi, type NetmonSettings, type NotifyChannel, type NotifySent, type SmsSettings } from '@/lib/netmonApi';
import { ago } from './Alarms';

type Notify = NetmonSettings['notify'];
const field = 'h-9 w-full min-w-0 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal';
const lbl = 'flex min-w-0 flex-col gap-1 text-[12px] font-medium text-[#334155]';
const list = (v: string) => v.split(/[,;\n]+/).map((x) => x.trim()).filter(Boolean);
const errText = (e: unknown) => { const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail; return typeof d === 'string' ? d : 'Could not send the test message. Try again.'; };

/** "Send test" for one channel, with the form's current (unsaved) values. */
export function TestButton({ channel, notify, disabled }: { channel: NotifyChannel; notify: Partial<Notify>; disabled?: boolean }) {
  const m = useMutation({ mutationFn: () => netmonApi.testNotify(channel, notify).then((r) => r.data) });
  const res = m.data;
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-2">
      <button type="button" onClick={() => m.mutate()} disabled={disabled || m.isPending}
        className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-[9px] border border-[#D7DCE3] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-50">
        <Send size={13} aria-hidden />{m.isPending ? 'Sending…' : 'Send test'}</button>
      {res?.ok && <span role="status" className="inline-flex items-center gap-1 text-[12px] text-[#166534]"><CircleCheck size={13} aria-hidden />Sent. Check that it arrived.</span>}
      {res && !res.ok && <span role="alert" className="inline-flex min-w-0 items-center gap-1 text-[12px] text-[#991B1B]"><CircleAlert size={13} className="shrink-0" aria-hidden />{res.error}</span>}
      {m.isError && <span role="alert" className="text-[12px] text-[#991B1B]">{errText(m.error)}</span>}
    </span>);
}

function Pill({ on }: { on: boolean }) {
  return <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${on ? 'bg-[#E8F5EC] text-[#166534]' : 'bg-[#F1F5F9] text-[#64748B]'}`}>{on ? 'On' : 'Off'}</span>;
}

function Card({ icon, title, on, help, children }: { icon: React.ReactNode; title: string; on: boolean; help: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-2.5 rounded-[12px] border border-[#E2E8F0] p-3">
      <div className="flex items-center gap-2"><span className="text-[#28578F]">{icon}</span><b className="text-[13px] text-[#0F172A]">{title}</b><Pill on={on} /></div>
      <p className="m-0 text-[11.5px] leading-relaxed text-[#64748B]">{help}</p>
      {children}
    </div>);
}

export default function Channels({ notify, onChange, whatsappReady, sent }: {
  notify: Notify; onChange: (n: Notify) => void; whatsappReady: boolean; sent: NotifySent[];
}) {
  const sms = notify.sms; const tg = notify.telegram;
  const setSms = (p: Partial<SmsSettings>) => onChange({ ...notify, sms: { ...sms, ...p } });
  const [smsTo, setSmsTo] = useState(sms.to.join(', '));
  const [waTo, setWaTo] = useState(notify.whatsapp_to.join(', '));
  const smsOn = !!sms.provider && sms.to.length > 0;
  const tgOn = !!tg.bot_token && !!tg.chat_id;
  const suppressed = sent.filter((x) => x.kind === 'suppressed' && Date.now() - new Date(x.ts).getTime() < 3600_000).length;
  const failed = sent.find((x) => !x.ok);
  return (
    <div className="flex flex-col gap-3">
      <header>
        <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Phone and chat</h2>
        <p className="m-0 mt-0.5 text-[12px] text-[#64748B]">Reach the on-call person when they are away from email. Uses the same &quot;Notify from&quot; level as above.</p>
      </header>
      <div className="grid gap-3 lg:grid-cols-3">
      <Card icon={<Smartphone size={15} aria-hidden />} title="SMS" on={smsOn}
        help="A short text (one SMS: severity, device, problem and a link). To keep costs down, CAIVA sends at most the number per hour you set; during an alarm storm the rest is counted and sent as one summary text later.">
        <div className="grid gap-2.5">
          <label className={lbl}>Send with
            <select value={sms.provider} onChange={(e) => setSms({ provider: e.target.value as SmsSettings['provider'] })} className={`${field} bg-white`}>
              <option value="">Off</option><option value="twilio">Twilio</option><option value="gateway">My SMS gateway (web address)</option></select></label>
          <label className={lbl}>Phone numbers
            <input value={smsTo} onChange={(e) => { setSmsTo(e.target.value); setSms({ to: list(e.target.value) }); }} placeholder="+966501234567, +966551234567" className={field} /></label>
          {sms.provider === 'twilio' && <>
            <label className={lbl}>Account SID<input value={sms.twilio_sid} onChange={(e) => setSms({ twilio_sid: e.target.value.trim() })} placeholder="AC…" autoComplete="off" className={field} /></label>
            <label className={lbl}>Auth token<input type="password" value={sms.twilio_token} onChange={(e) => setSms({ twilio_token: e.target.value.trim() })} autoComplete="new-password" className={field} /></label>
            <label className={lbl}>Send from (Twilio number)<input value={sms.twilio_from} onChange={(e) => setSms({ twilio_from: e.target.value.trim() })} placeholder="+15551234567" className={field} /></label>
          </>}
          {sms.provider === 'gateway' && <label className={lbl}>Gateway web address
            <input value={sms.gateway_url} onChange={(e) => setSms({ gateway_url: e.target.value.trim() })} placeholder="https://sms.example.com/send?key=…&to={to}&text={text}" autoComplete="off" className={field} />
            <span className="font-normal text-[11.5px] text-[#64748B]">CAIVA opens this address once per number, with {'{to}'} and {'{text}'} filled in.</span></label>}
          <label className={lbl}>At most
            <span className="flex items-center gap-1.5"><input type="number" min={1} max={200} value={sms.max_per_hour} onChange={(e) => setSms({ max_per_hour: Number(e.target.value) })} className={`${field} w-24`} />
              <span className="whitespace-nowrap font-normal text-[#64748B]">SMS per hour</span></span></label>
        </div>
        {suppressed > 0 && <p className="m-0 rounded-[9px] bg-[#FEF7E6] px-3 py-2 text-[12px] text-[#92400E]">{suppressed} alarm text{suppressed === 1 ? ' was' : 's were'} held back in the last hour because of the limit. A summary text follows when there is room.</p>}
        <div className="mt-auto pt-1"><TestButton channel="sms" notify={notify} disabled={!smsOn} /></div>
      </Card>

      <Card icon={<Send size={15} aria-hidden />} title="Telegram" on={tgOn}
        help={<>Create a bot with @BotFather, add it to your team&apos;s group, then paste the bot token and the group&apos;s chat ID (a number; groups start with -).</>}>
        <div className="grid gap-2.5">
          <label className={lbl}>Bot token<input type="password" value={tg.bot_token} onChange={(e) => onChange({ ...notify, telegram: { ...tg, bot_token: e.target.value.trim() } })} placeholder="123456789:ABC…" autoComplete="new-password" className={field} /></label>
          <label className={lbl}>Chat ID<input value={tg.chat_id} onChange={(e) => onChange({ ...notify, telegram: { ...tg, chat_id: e.target.value.trim() } })} placeholder="-1001234567890" className={field} /></label>
        </div>
        <div className="mt-auto pt-1"><TestButton channel="telegram" notify={notify} disabled={!tgOn} /></div>
      </Card>

      <Card icon={<MessageSquareText size={15} aria-hidden />} title="WhatsApp" on={whatsappReady && notify.whatsapp_to.length > 0}
        help={whatsappReady ? 'Sent from your Help Desk WhatsApp number. WhatsApp only delivers to people who messaged that number in the last 24 hours, so use SMS or Telegram for on-call alerts.'
          : <>WhatsApp is not connected yet. Connect it once in <Link href="/helpdesk/admin/channels" className="font-semibold text-[#28578F] underline">Help Desk → Settings → Channels</Link>, then add numbers here.</>}>
        <label className={lbl}>Phone numbers
          <input value={waTo} onChange={(e) => { setWaTo(e.target.value); onChange({ ...notify, whatsapp_to: list(e.target.value) }); }} disabled={!whatsappReady} placeholder="+966501234567" className={`${field} disabled:bg-[#F8FAFC]`} /></label>
        <div className="mt-auto pt-1"><TestButton channel="whatsapp" notify={notify} disabled={!whatsappReady || !notify.whatsapp_to.length} /></div>
      </Card>
      </div>
      {failed && <p className="m-0 text-[11.5px] text-[#991B1B]">Last failed send: {failed.channel} {ago(failed.ts)}: {failed.error}</p>}
      <p className="m-0 text-[11.5px] text-[#64748B]">Save settings to start using a channel. &quot;Send test&quot; uses what is in the form now.</p>
    </div>);
}
