"use client";

// Copy-paste alert config for network monitoring tools. Each template posts the tool's own
// macros in the shape itsm_integrations/service.py NMS_SHAPES parses: a down alert opens an
// incident linked to the CI by host/IP, an up/recovery alert adds a note (or resolves the
// ticket when the API key has "Resolve on recovery").
import { useEffect, useState } from "react";
import { Check, Copy } from "lucide-react";
import { Btn, Note, Section } from "../_admin";
import { getTenantSlug } from "@/lib/api";

const KEY = "<YOUR_API_KEY>";
const TENANT = "<YOUR_TENANT_SLUG>";

type Tool = { id: string; label: string; steps: string[]; config: (url: string) => string };

const json = (o: Record<string, string>) => JSON.stringify(o, null, 2);

const TOOLS: Tool[] = [
  {
    id: "solarwinds", label: "SolarWinds Orion",
    steps: [
      "Alert Manager → edit the node-down alert → Trigger Actions → Add action → Send a GET or POST Request to a Web Server.",
      "Method POST, body type application/json, headers X-API-Key and X-Tenant-Slug, body below.",
      "Add the same action under Reset Actions with \"event\": \"reset\" so recovery is reported.",
    ],
    config: (url) => `URL: ${url}\nX-API-Key: ${KEY}\nX-Tenant-Slug: ${TENANT}\n\n` + json({
      tool: "solarwinds", event: "trigger", node: "${NodeName}", ip: "${IP_Address}",
      alert: "${N=Alerting;M=AlertName}", alert_id: "${N=Alerting;M=AlertObjectID}",
      severity: "${N=Alerting;M=Severity}", status: "${Status}", message: "${N=Alerting;M=AlertMessage}",
    }),
  },
  {
    id: "prtg", label: "PRTG",
    steps: [
      "Setup → Account Settings → Notification Templates → Add → Execute HTTP Action.",
      "URL below, method POST, content type application/json, HTTP headers X-API-Key and X-Tenant-Slug, postdata below.",
      "Add the template to the sensor's Down AND Up notification triggers.",
    ],
    config: (url) => `URL: ${url}\nX-API-Key: ${KEY}\nX-Tenant-Slug: ${TENANT}\n\n` + json({
      tool: "prtg", sensorid: "%sensorid", device: "%device", host: "%host", sensor: "%name",
      status: "%status", message: "%message",
    }),
  },
  {
    id: "zabbix", label: "Zabbix",
    steps: [
      "Alerts → Media types → Create media type → type Webhook; add the parameters and the script below.",
      "Give a user that media, then a Trigger action whose Operations AND Recovery operations send to it.",
    ],
    config: (url) => `Parameters:\n  tool = zabbix\n  event_id = {EVENT.ID}\n  host = {HOST.NAME}\n  ip = {HOST.IP}\n` +
      `  trigger = {EVENT.NAME}\n  severity = {EVENT.SEVERITY}\n  value = {EVENT.VALUE}\n  status = {EVENT.STATUS}\n` +
      `  message = {ALERT.MESSAGE}\n  url = ${url}\n  api_key = ${KEY}\n  tenant = ${TENANT}\n\nScript:\n` +
      `var p = JSON.parse(value), req = new HttpRequest();\nreq.addHeader('Content-Type: application/json');\n` +
      `req.addHeader('X-API-Key: ' + p.api_key);\nreq.addHeader('X-Tenant-Slug: ' + p.tenant);\n` +
      `var url = p.url; delete p.url; delete p.api_key; delete p.tenant;\nreq.post(url, JSON.stringify(p));\n` +
      `if (req.getStatus() >= 300) throw 'CAIVA returned ' + req.getStatus();\nreturn 'OK';`,
  },
  {
    id: "nagios", label: "Nagios",
    steps: [
      "Add this command to commands.cfg and set it as host_notification_commands on a contact.",
      "Enable d (down), u (unreachable) and r (recovery) host notification options for that contact.",
    ],
    config: (url) => `define command {\n  command_name notify-host-caiva\n  command_line /usr/bin/curl -s -X POST ` +
      `-H 'Content-Type: application/json' -H 'X-API-Key: ${KEY}' -H 'X-Tenant-Slug: ${TENANT}' ` +
      `-d '{"tool":"nagios","host":"$HOSTNAME$","address":"$HOSTADDRESS$","state":"$HOSTSTATE$",` +
      `"type":"$NOTIFICATIONTYPE$","output":"$HOSTOUTPUT$"}' ${url}\n}`,
  },
  {
    id: "icinga", label: "Icinga 2",
    steps: [
      "Add this NotificationCommand, then a Notification apply rule for hosts with types Problem and Recovery.",
    ],
    config: (url) => `object NotificationCommand "caiva-host" {\n  command = [ "/usr/bin/curl", "-s", "-X", "POST",\n` +
      `    "-H", "Content-Type: application/json", "-H", "X-API-Key: ${KEY}", "-H", "X-Tenant-Slug: ${TENANT}",\n` +
      `    "-d", "{\\"tool\\":\\"icinga\\",\\"host\\":\\"$host.name$\\",\\"address\\":\\"$host.address$\\",` +
      `\\"state\\":\\"$host.state$\\",\\"type\\":\\"$notification.type$\\",\\"output\\":\\"$host.output$\\"}",\n    "${url}" ]\n}`,
  },
  {
    id: "opmanager", label: "ManageEngine OpManager",
    steps: [
      "Settings → Notifications → Notification Profiles → Add → Invoke a Web Hook.",
      "URL below, method POST, payload type JSON, custom headers X-API-Key and X-Tenant-Slug, body below.",
      "Select the device-down / not-responding criteria and also notify when the alarm is cleared.",
    ],
    config: (url) => `URL: ${url}\nX-API-Key: ${KEY}\nX-Tenant-Slug: ${TENANT}\n\n` + json({
      tool: "opmanager", device: "$displayName", ip: "$IPAddress", alarm_id: "$alarmid",
      severity: "$stringseverity", category: "$category", message: "$message",
    }),
  },
];

export function NmsSetup({ base }: { base: string }) {
  const [id, setId] = useState(TOOLS[0].id);
  const [copied, setCopied] = useState(false);
  const tool = TOOLS.find((t) => t.id === id) || TOOLS[0];
  const [slug, setSlug] = useState<string | null>(null);  // read after mount (no SSR/hydration mismatch)
  useEffect(() => setSlug(getTenantSlug()), []);
  const text = tool.config(`${base}/intake/alerts`).split(TENANT).join(slug || TENANT);
  return (
    <Section title="Network monitoring (NMS)" description="Down alerts open an incident linked to the device's CI by host name or IP; up/recovery adds a note, or resolves it when the key may “Resolve on recovery”. Repeats of the same alert are noted on the open ticket.">
      <div className="space-y-3 rounded-xl border border-[#EEF1F5] bg-white p-4">
        <div className="flex flex-wrap gap-1.5">
          {TOOLS.map((t) => (
            <button key={t.id} onClick={() => { setId(t.id); setCopied(false); }}
              className={`rounded-lg border px-3 py-1.5 text-[12.5px] font-medium ${t.id === id ? "border-[#005B96] bg-[#005B96] !text-white" : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"}`}>
              {t.label}
            </button>
          ))}
        </div>
        <ol className="m-0 list-decimal space-y-1 pl-5 text-[12.5px] text-slate-600">
          {tool.steps.map((s) => <li key={s}>{s}</li>)}
        </ol>
        <div className="relative">
          <pre className="m-0 max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] p-3 pr-24 text-[12px]">{text}</pre>
          <div className="absolute right-2 top-2">
            <Btn variant="ghost" icon={copied ? <Check size={14} /> : <Copy size={14} />}
              onClick={() => { navigator.clipboard?.writeText(text); setCopied(true); }}>{copied ? "Copied" : "Copy"}</Btn>
          </div>
        </div>
        <Note>Replace {KEY} with a key allowed to “Send alerts”.{slug ? ` Your tenant ID (${slug}) is already filled in.` : ` Replace ${TENANT} with your tenant ID.`}</Note>
      </div>
    </Section>
  );
}
