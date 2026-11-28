"use client";

/**
 * Help Desk → My notifications: the signed-in agent picks, per event, bell and/or email,
 * and opts into a daily digest email. Backend: helpdesk_native/notify_prefs.py.
 */
import { useEffect, useState } from "react";
import Link from "next/link";
import { BellRing, Lock } from "lucide-react";
import { apiClient } from "@/lib/api";
import { ErrorBanner, Loading, PageHeader, useHd } from "../_ui";
import { Btn, Field, FormError, Note, Section, Select, Toggle, hdCall } from "../_admin";
import { HowItWorks } from "../settings/_guide";

type Ev = { key: string; label: string; locked: boolean; bell: boolean; email: boolean; default: { bell: boolean; email: boolean } };

const hourLabel = (h: number) => `${String(h).padStart(2, "0")}:00`;

export default function MyNotificationsPage() {
  const { data, loading, error, reload } = useHd<any>("/helpdesk/my-notifications");
  const [events, setEvents] = useState<Ev[]>([]);
  const [digest, setDigest] = useState(false);
  const [hour, setHour] = useState(8);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [preview, setPreview] = useState<any | null>(null);

  useEffect(() => {
    if (!data) return;
    setEvents(data.events); setDigest(data.digest_enabled); setHour(data.digest_hour);
  }, [data]);

  const set = (key: string, ch: "bell" | "email", v: boolean) => {
    setSaved(false);
    setEvents(events.map((e) => (e.key === key ? { ...e, [ch]: v } : e)));
  };

  const save = async () => {
    const bad = events.find((e) => e.locked && !e.bell && !e.email);
    if (bad) { setErr(`“${bad.label}” must keep the bell or email on.`); return; }
    setBusy(true); setErr(null);
    const prefs = Object.fromEntries(events.map((e) => [e.key, { bell: e.bell, email: e.email }]));
    const r = await hdCall("put", "/helpdesk/my-notifications", { prefs, digest_enabled: digest, digest_hour: hour });
    setBusy(false);
    if (r.ok) { setSaved(true); reload(); } else setErr(r.error || "Save failed.");
  };

  const reset = () => { setSaved(false); setEvents(events.map((e) => ({ ...e, ...e.default }))); };

  const showPreview = async () => {
    try {
      const res = await apiClient.get("/helpdesk/my-notifications/digest-preview");
      setPreview(res.data);
    } catch { setErr("Couldn't load the digest preview."); }
  };

  return (
    <div className="flex flex-col gap-5 text-[#0F172A]">
      <PageHeader icon={BellRing} title="My notifications" subtitle="Choose how the Help Desk tells you about your tickets." />
      <HowItWorks>
        For each event, tick Bell to get a notification in the bell at the top of CAIVA, and Email to get an email
        at your sign-in address. Untick both to stop that event. The defaults are what the Help Desk did before this
        page existed. Two events can't be switched off completely: “My approval is requested” (an approval only you
        can give would otherwise stall, and nobody else is asked) and “SLA breached” (a contractual miss the ticket
        owner must see); keep at least one of their boxes ticked. These choices apply to you only, and to agent
        alerts only: requesters' emails, and posts to Teams or Slack channels, are set by your administrator.
      </HowItWorks>
      {error && <ErrorBanner msg={error} />}
      {loading || !data ? <Loading what="your notification settings" /> : (
        <>
          {!data.mailbox_configured && (
            <Note>No outgoing Help Desk mailbox is set up yet, so emails (including the daily digest) are not sent. Bell notifications work. An administrator can add one under Help Desk settings → Email accounts.</Note>
          )}
          {data.mailbox_configured && !data.email_enabled && (
            <Note>Help Desk email is switched off for this workspace, so only bell notifications are delivered.</Note>
          )}
          <Section title="Events" description="Where each Help Desk event reaches you.">
            <div className="overflow-hidden rounded-xl border border-[#E2E5EC] bg-white">
              <table className="w-full text-[13px]">
                <thead>
                  <tr className="text-left text-[11.5px] uppercase tracking-wide">
                    <th className="!bg-[#005B96] px-4 py-2.5 !font-semibold !text-white">Event</th>
                    <th className="!bg-[#005B96] px-4 py-2.5 text-center !font-semibold !text-white">Bell</th>
                    <th className="!bg-[#005B96] px-4 py-2.5 text-center !font-semibold !text-white">Email</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#F1F5F9]">
                  {events.map((e) => {
                    const lastOn = e.locked && (e.bell ? 1 : 0) + (e.email ? 1 : 0) === 1;
                    return (
                      <tr key={e.key}>
                        <td className="px-4 py-2.5">
                          {e.label}
                          {e.locked && <span className="ml-2 inline-flex items-center gap-1 text-[11px] text-[#64748B]"><Lock size={11} /> can't be turned off</span>}
                        </td>
                        {(["bell", "email"] as const).map((ch) => (
                          <td key={ch} className="px-4 py-2.5 text-center">
                            <input type="checkbox" aria-label={`${e.label}: ${ch}`} checked={e[ch]}
                              disabled={lastOn && e[ch]} onChange={(ev) => set(e.key, ch, ev.target.checked)} />
                          </td>
                        ))}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Section>

          <Section title="Daily digest" description="One email a day with your open tickets, the ones at risk and yesterday's breaches.">
            <div className="flex max-w-xl flex-col gap-3 rounded-xl border border-[#E2E5EC] bg-white p-4">
              <Toggle checked={digest} onChange={(v) => { setSaved(false); setDigest(v); }} label="Send me a daily digest" />
              <Field label={`Send at (${data.timezone} time)`} hint="Sent once a day within that hour. Skipped on days with nothing open, at risk or breached.">
                <Select value={hour} onChange={(e) => { setSaved(false); setHour(Number(e.target.value)); }} disabled={!digest}>
                  {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
                </Select>
              </Field>
              <div><Btn onClick={showPreview}>Preview today's digest</Btn></div>
              {preview && (
                <div className="rounded-lg border border-[#E2E5EC] p-3 text-[12.5px] text-[#334155]">
                  {([["breached", "SLA breaches in the last 24 hours"], ["at_risk", "At risk of breaching"], ["open", "Your open tickets"]] as const).map(([k, title]) => (
                    <div key={k} className="mb-2 last:mb-0">
                      <div className="font-semibold">{title} ({preview[k].count})</div>
                      {preview[k].tickets.length === 0 ? <div className="text-[#94A3B8]">None.</div> : (
                        <ul className="m-0 list-disc pl-5">
                          {preview[k].tickets.map((t: any) => (
                            <li key={t.name}><Link href={`/helpdesk/tickets/${t.name}`} className="text-[#005B96] hover:underline">#{t.name}</Link> {t.subject}{t.priority ? ` (${t.priority})` : ""}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </Section>

          <FormError msg={err} />
          {saved && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">Saved. New notifications follow these settings.</div>}
          <div className="flex gap-2">
            <Btn variant="primary" busy={busy} onClick={save}>Save my settings</Btn>
            <Btn onClick={reset} disabled={busy}>Reset events to defaults</Btn>
          </div>
        </>
      )}
    </div>
  );
}
