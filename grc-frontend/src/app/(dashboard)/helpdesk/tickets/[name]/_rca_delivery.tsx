"use client";

/** Send the RCA (port of Avacom incident-analysis ui/delivery-section.tsx). Avacom sends along routes an
 *  administrator sets up; in CAIVA each connected Microsoft Teams, Slack, Jira Service Management or ServiceNow
 *  connection (Administration → Connectors) is a place to send to. Every send is listed below, sent or not.
 *  Sending takes helpdesk:tickets:edit (the API enforces it). */
import { useState } from "react";
import Link from "next/link";
import { Send } from "lucide-react";
import { Btn, FormError, Select, hdCall } from "../../_admin";
import { useHd } from "../../_ui";
import { Block, CARD, Pill, ROW, Rows, TONE, rcaBase, whenAt } from "./_rca_parts";

const CHANNEL_LABELS: Record<string, string> = { teams: "Microsoft Teams", slack: "Slack", jira: "Jira", servicenow: "ServiceNow" };
const STATUS: Record<string, [string, string]> = {
  sent: [TONE.green, "sent"], failed: [TONE.red, "not sent"], sending: [TONE.amber, "sending"], unknown: [TONE.gray, "outcome unknown"],
};
type Channel = { provider_id: string; provider_type: string; name: string; label: string };
type Delivery = {
  id: string; route_name: string; provider_type: string; trigger: string; status: string; sent_by: string; sent_at: string;
  reference: string | null; link: string | null; error: string | null; unknown: boolean;
};

function DeliveryLine({ d }: { d: Delivery }) {
  const [cls, text] = STATUS[d.unknown ? "unknown" : d.status] ?? [TONE.gray, d.status];
  return (
    <li className={`${ROW} text-[13px]`}>
      <div className="flex flex-wrap items-center gap-2">
        <Pill cls={cls} title={d.unknown ? "The server stopped while sending: check the channel." : undefined}>{text}</Pill>
        <span className="font-medium text-slate-700">{d.route_name}</span>
        <span className="text-slate-500">{CHANNEL_LABELS[d.provider_type] ?? d.provider_type}</span>
        {d.trigger === "automatic" && <Pill cls={TONE.gray}>automatic</Pill>}
        {d.reference && (d.link
          ? <a className="text-[#005B96] underline underline-offset-4" href={d.link} target="_blank" rel="noopener noreferrer">{d.reference}</a>
          : <span>{d.reference}</span>)}
        <span className="text-[12px] text-slate-400">{d.trigger === "automatic" ? "" : `by ${d.sent_by} `}at {whenAt(d.sent_at)}</span>
      </div>
      {d.error && <p className="mt-1 text-[12px] text-rose-600">{d.error}</p>}
    </li>
  );
}

/** `part`: "send" (the form, on the Fix sub-tab) or "log" (the send log, on History); both by default. */
export function DeliverySection({ name, canEdit, part }: { name: string; canEdit: boolean; part?: "send" | "log" }) {
  const { data, reload } = useHd<{ channels: Channel[]; deliveries: Delivery[] }>(`${rcaBase(name)}/deliveries`);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!data) return null;
  if (part === "log") {
    return (
      <Block title="Where the RCA was sent" intro="Every send of the RCA to Teams, Slack, Jira or ServiceNow.">
        {data.deliveries.length > 0 ? <Rows>{data.deliveries.map((d) => <DeliveryLine key={d.id} d={d} />)}</Rows>
          : <p className="text-[13px] text-slate-400">Not sent yet. Send it from the Fix tab.</p>}
      </Block>
    );
  }
  const channels = data.channels;
  const target = channels.find((c) => c.provider_id === chosen) ?? (channels.length === 1 ? channels[0] : undefined);

  const send = async () => {
    if (!target) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `${rcaBase(name)}/deliveries`, { connection_id: target.provider_id });
    setBusy(false);
    if (!r.ok) setErr(r.error || "Could not send the RCA.");
    reload();
  };

  return (
    <Block title="Send the RCA"
      intro="The latest RCA goes out as a Teams card, a Slack message, a Jira issue or a ServiceNow incident, with a link back to this ticket. Each send is logged under History &amp; hints and on the ticket's activity.">
      <div className={`${CARD} p-4`}>
        {channels.length === 0 ? (
          <p className="text-[13px] text-slate-500">
            No channel is connected yet. An administrator connects Microsoft Teams (with a channel webhook), Slack (with a default
            channel), Jira Service Management (with a project key) or ServiceNow under{" "}
            <Link href="/admin/connectors" className="text-[#005B96] underline underline-offset-4">Administration → Connectors</Link>;
            each connected one shows up here.
          </p>
        ) : canEdit ? (
          <div className="flex flex-wrap items-center gap-2">
            <div className="w-72">
              <Select aria-label="Send to" value={target?.provider_id ?? ""} onChange={(e) => setChosen(e.target.value)}>
                {!target && <option value="">Send to…</option>}
                {channels.map((c) => <option key={c.provider_id} value={c.provider_id}>{c.name} ({c.label})</option>)}
              </Select>
            </div>
            <Btn variant="primary" icon={<Send size={14} />} busy={busy} disabled={!target} onClick={send}>Send</Btn>
          </div>
        ) : (
          <p className="text-[13px] text-slate-500">Sending the RCA needs the Help Desk ticket edit permission.</p>
        )}
        <FormError msg={err} />
      </div>
      {part !== "send" && data.deliveries.length > 0 && <Rows>{data.deliveries.map((d) => <DeliveryLine key={d.id} d={d} />)}</Rows>}
    </Block>
  );
}
