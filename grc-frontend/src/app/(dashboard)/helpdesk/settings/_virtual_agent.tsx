"use client";

/**
 * Settings → Portal → Virtual agent and Website widget (r18).
 *   GET/PUT /helpdesk/settings/virtual-agent   chat on/off, retention, widget origins, Teams bot (+ 30-day figures)
 */
import { useEffect, useState } from "react";
import { Copy } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { ErrorBanner, Loading, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Section, Textarea, Toggle, hdCall } from "../_admin";
import { KpiStrip, KpiTile } from "../_kit";
import { HowThisWorks } from "../_how";

type VA = {
  va_enabled: boolean; va_retention_days: number; widget_origins: string[]; teams_bot_enabled: boolean;
  teams_app_id: string | null; teams_state: string; stats: { conversations: number; deflections: number; raised: number };
};

function useVA() {
  const { hasPermission } = usePermissions();
  const q = useHd<VA>("/helpdesk/settings/virtual-agent");
  const [form, setForm] = useState<VA | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => { if (q.data) setForm(q.data); }, [q.data]);
  const save = async (next: VA) => {
    setBusy(true); setErr(null); setSaved(false);
    const r = await hdCall("put", "/helpdesk/settings/virtual-agent", {
      va_enabled: next.va_enabled, va_retention_days: Number(next.va_retention_days), widget_origins: next.widget_origins,
      teams_bot_enabled: next.teams_bot_enabled, teams_app_id: next.teams_app_id || null });
    setBusy(false);
    if (r.ok) { setSaved(true); q.reload(); } else setErr(r.error || "The settings were not saved.");
  };
  return { q, form, setForm, busy, err, saved, save, canManage: hasPermission("helpdesk:settings:manage") };
}

export function VirtualAgentSection() {
  const { q, form, setForm, busy, err, saved, save, canManage } = useVA();
  if (q.error) return <ErrorBanner msg={q.error} />;
  if (!form) return <Loading what="virtual agent settings" />;
  const s = form.stats;
  return (
    <div className="flex flex-col gap-4">
      <Section title="Virtual agent" description="The Get help chat on the portal home and in the website widget."
        action={canManage ? <Btn variant="primary" busy={busy} onClick={() => save(form)}>Save</Btn> : undefined}>
        <HowThisWorks id="hd-virtual-agent">
          The virtual agent answers a requester&apos;s question from published help articles that requesters can see,
          and links the articles it used. With an AI provider connected it writes the answer from those articles only;
          everything sent to the AI is masked first (passwords, card numbers, emails, phone numbers). If no article
          fits it says so. It can list the requester&apos;s own open requests and raise a request from the chat after
          the requester checks and confirms it. AI runs only when a requester sends a message. A &ldquo;Yes&rdquo; to
          &ldquo;Was this helpful?&rdquo; counts as a deflection. Conversations older than the retention period are
          deleted.
        </HowThisWorks>
        <FormError msg={err} />
        {saved && <p className="m-0 text-[12.5px] text-emerald-700">Saved.</p>}
        <KpiStrip>
          <KpiTile label="Conversations" value={s.conversations} sub="last 30 days" hint="Chats started on the portal, the widget or Teams" />
          <KpiTile label="Deflections" value={s.deflections} sub="said it helped" tone="good" hint="Chats where the requester answered Yes to Was this helpful?" />
          <KpiTile label="Requests raised" value={s.raised} sub="from a chat" hint="Chats the requester turned into a request" />
          <KpiTile label="Deflection rate" value={s.conversations ? `${Math.round((100 * s.deflections) / s.conversations)}%` : "–"} sub="of conversations" hint="Deflections divided by conversations" />
        </KpiStrip>
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <Toggle checked={form.va_enabled} onChange={(v) => setForm({ ...form, va_enabled: v })} label="Virtual agent on" />
          <Field label="Keep conversations for (days)" required>
            <Input type="number" min={1} max={3650} value={form.va_retention_days} disabled={!canManage}
              onChange={(e) => setForm({ ...form, va_retention_days: Number(e.target.value) })} />
          </Field>
        </div>
      </Section>

      <Section title="Microsoft Teams bot" description={`The same virtual agent as a Teams bot. Status: ${form.teams_state}.`}
        action={canManage ? <Btn variant="primary" busy={busy} onClick={() => save(form)}>Save</Btn> : undefined}>
        <HowThisWorks id="hd-va-teams">
          To connect: (1) in the Azure portal create an Azure Bot (single tenant) and copy its Microsoft App ID;
          (2) set its messaging endpoint to https://&lt;your workspace address&gt;/api/helpdesk/teams/messages;
          (3) add the Microsoft Teams channel to the bot and publish the Teams app to your users from the Teams admin
          centre; (4) paste the App ID here and switch the bot on. Every message must carry a token signed by the Bot
          Framework for this App ID, or it is refused. The bot answers from help articles only; Teams users are sent
          to the portal to see or raise requests. Replies are returned to the Bot Framework call; nothing is posted to
          Teams on its own.
        </HowThisWorks>
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Microsoft App ID">
            <Input value={form.teams_app_id || ""} disabled={!canManage} placeholder="00000000-0000-0000-0000-000000000000"
              onChange={(e) => setForm({ ...form, teams_app_id: e.target.value })} />
          </Field>
          <Toggle checked={form.teams_bot_enabled} onChange={(v) => setForm({ ...form, teams_bot_enabled: v })} label="Teams bot on" />
        </div>
      </Section>
    </div>
  );
}

export function WidgetSection() {
  const { q, form, busy, err, saved, save, canManage } = useVA();
  const [copied, setCopied] = useState(false);
  const [originsText, setOriginsText] = useState<string | null>(null); // raw text, so Enter starts a new line
  if (q.error) return <ErrorBanner msg={q.error} />;
  if (!form) return <Loading what="widget settings" />;
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const snippet = `<script src="${origin}/helpdesk-widget.js" async></script>`;
  const copy = async () => {
    try { await navigator.clipboard.writeText(snippet); setCopied(true); } catch { setCopied(false); }
  };
  return (
    <Section title="Website widget" description="Put the virtual agent on an intranet page with one line of code."
      action={canManage ? <Btn variant="primary" busy={busy}
        onClick={() => save({ ...form, widget_origins: (originsText ?? form.widget_origins.join("\n")).split(/\s+/).filter(Boolean) })}>Save</Btn> : undefined}>
      <HowThisWorks id="hd-va-widget">
        Paste the snippet into the intranet page, just before &lt;/body&gt;. It adds a Get help button that opens the
        portal&apos;s virtual agent in a frame. Only the websites listed below may show it: the portal refuses to be
        framed by any other site. People use their portal sign-in; someone who is not signed in is asked to sign in to
        the portal first, and nobody can raise a request without signing in. The widget is off while the list is empty
        or the virtual agent is switched off. Some browsers block a signed-in session inside a frame from another
        domain; the widget then offers to sign in, which opens the portal in a new tab.
      </HowThisWorks>
      <FormError msg={err} />
      {saved && <p className="m-0 text-[12.5px] text-emerald-700">Saved.</p>}
      <div className="flex flex-col gap-3">
        <Field label="Websites allowed to show the widget" hint="One address per line, like https://intranet.example.com">
          <Textarea rows={4} disabled={!canManage} value={originsText ?? form.widget_origins.join("\n")}
            onChange={(e) => setOriginsText(e.target.value)} />
        </Field>
        <Field label="Snippet">
          <div className="flex items-start gap-2">
            <code className="min-w-0 flex-1 break-all rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] px-3 py-2 text-[12px]">{snippet}</code>
            <Btn icon={<Copy size={13} />} onClick={copy}>{copied ? "Copied" : "Copy"}</Btn>
          </div>
        </Field>
      </div>
    </Section>
  );
}
