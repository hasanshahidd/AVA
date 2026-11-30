"use client";

// Service Desk Admin -> Channels -> WhatsApp. Backend: /helpdesk/channels/whatsapp
// (channels.py). Requesters message the bank's WhatsApp number; a new number opens a
// ticket, a number with an open ticket replies on it, and agents' public replies go
// back to WhatsApp. Secrets are write-only: the API only says whether each is set.
import { useEffect, useState } from "react";
import { Copy, MessageSquareText, Save, Send } from "lucide-react";
import { ErrorBanner, Loading, PageHeader, timeAgo, useHd } from "../../_ui";
import { Btn, Field, FormError, Input, Note, Section, Select, Toggle, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";

const R = "/helpdesk/channels/whatsapp";

type Channel = {
  configured: boolean; provider: "meta" | "twilio"; enabled: boolean;
  phone_number_id?: string | null; sender_number?: string | null; twilio_account_sid?: string | null;
  has_app_secret?: boolean; has_access_token?: boolean; has_verify_token?: boolean; has_twilio_auth_token?: boolean;
  webhook_path: string | null; last_inbound_at?: string | null;
};
type Form = {
  provider: "meta" | "twilio"; enabled: boolean; phone_number_id: string; sender_number: string;
  twilio_account_sid: string; app_secret: string; access_token: string; verify_token: string; twilio_auth_token: string;
};

const HELP: Record<Form["provider"], string[]> = {
  meta: [
    "In Meta for Developers, create a Business app and add the WhatsApp product.",
    "Copy the Phone number ID (WhatsApp → API Setup) and create a permanent System User access token with whatsapp_business_messaging.",
    "Copy the App secret (App settings → Basic) and choose any verify token.",
    "Save here with Enabled on, then in WhatsApp → Configuration paste the webhook URL and the same verify token, click Verify and save, and subscribe to the messages field.",
  ],
  twilio: [
    "In the Twilio Console, enable a WhatsApp sender (or the sandbox) on your account.",
    "Copy the Account SID and Auth token from the Console dashboard, and the sender's WhatsApp number.",
    "Save here with Enabled on, then on the sender paste the webhook URL as \"When a message comes in\" (HTTP POST).",
  ],
};

function secretHint(set?: boolean) {
  return set ? "Saved. Leave blank to keep it." : undefined;
}

export default function ChannelsPage() {
  const { data, loading, error, reload } = useHd<Channel>(R);
  const [f, setF] = useState<Form | null>(null);
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [origin, setOrigin] = useState("");

  useEffect(() => { setOrigin(window.location.origin); }, []);
  useEffect(() => {
    if (!data) return;
    setF({
      provider: data.provider, enabled: data.enabled, phone_number_id: data.phone_number_id || "",
      sender_number: data.sender_number || "", twilio_account_sid: data.twilio_account_sid || "",
      app_secret: "", access_token: "", verify_token: "", twilio_auth_token: "",
    });
  }, [data]);

  const set = (p: Partial<Form>) => setF((x) => (x ? { ...x, ...p } : x));
  const webhook = data?.webhook_path && data.provider === f?.provider ? origin + data.webhook_path : null;

  const save = async () => {
    if (!f) return;
    setBusy("save"); setErr(null); setResult(null);
    const r = await hdCall("put", R, f);
    setBusy("");
    if (!r.ok) { setErr(r.error || "Save failed."); return; }
    reload();
  };
  const test = async () => {
    setBusy("test"); setResult(null);
    const r = await hdCall("post", `${R}/test`);
    setBusy("");
    const ok = !!(r.ok && r.data?.ok);
    setResult({ ok, text: ok ? `Connected${r.data?.number ? ` (${r.data.number})` : ""}.` : (r.data?.error || r.error || "Test failed.") });
  };

  return (
    <div className="flex flex-col gap-4 p-6 text-[#0F172A]">
      <PageHeader icon={MessageSquareText} title="Channels"
        subtitle="Let requesters raise and follow up tickets from WhatsApp." />
      <HowThisWorks>
        Requesters message your WhatsApp business number. A message from a number with no open WhatsApp ticket opens a
        new incident; a message from a number that already has one is added to it as a customer reply. When an agent sends
        a public reply on that ticket it goes back to the requester on WhatsApp; if WhatsApp refuses it (for example after
        its 24-hour reply window) the text is kept on the ticket as an internal note. To start, pick the provider you have
        an account with, fill in its IDs and secrets, <b>Save</b>, copy the webhook URL into the provider, then use
        <b> Test connection</b>. Secrets are stored encrypted and never shown again; leave a secret blank to keep it.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading || !f ? <Loading what="channels" /> : (
        <Section title="WhatsApp"
          description="A message from a new number opens an incident; a number with an open WhatsApp ticket adds a reply to it. Agents' public replies are sent back to WhatsApp.">
          <div className="grid gap-5 rounded-xl border border-[#E2E5EC] bg-white p-5 lg:grid-cols-[1fr_340px]">
            <div className="flex flex-col gap-3">
              <FormError msg={err} />
              <Toggle checked={f.enabled} onChange={(v) => set({ enabled: v })} label="Enabled" />
              <Field label="Provider">
                <Select value={f.provider} onChange={(e) => set({ provider: e.target.value as Form["provider"] })}>
                  <option value="meta">Meta WhatsApp Cloud API</option>
                  <option value="twilio">Twilio WhatsApp</option>
                </Select>
              </Field>
              {f.provider === "meta" ? (
                <>
                  <Field label="Phone number ID" required>
                    <Input value={f.phone_number_id} inputMode="numeric" onChange={(e) => set({ phone_number_id: e.target.value.trim() })} />
                  </Field>
                  <Field label="Access token" required hint={secretHint(data?.has_access_token)}>
                    <Input type="password" autoComplete="new-password" value={f.access_token} onChange={(e) => set({ access_token: e.target.value })} />
                  </Field>
                  <Field label="App secret" required hint={secretHint(data?.has_app_secret) || "Used to check that webhooks really come from Meta."}>
                    <Input type="password" autoComplete="new-password" value={f.app_secret} onChange={(e) => set({ app_secret: e.target.value })} />
                  </Field>
                  <Field label="Verify token" required hint={secretHint(data?.has_verify_token) || "Any value; enter the same one in Meta."}>
                    <Input type="password" autoComplete="new-password" value={f.verify_token} onChange={(e) => set({ verify_token: e.target.value })} />
                  </Field>
                </>
              ) : (
                <>
                  <Field label="Account SID" required>
                    <Input value={f.twilio_account_sid} placeholder="AC…" onChange={(e) => set({ twilio_account_sid: e.target.value.trim() })} />
                  </Field>
                  <Field label="Auth token" required hint={secretHint(data?.has_twilio_auth_token)}>
                    <Input type="password" autoComplete="new-password" value={f.twilio_auth_token} onChange={(e) => set({ twilio_auth_token: e.target.value })} />
                  </Field>
                  <Field label="WhatsApp sender number" required>
                    <Input value={f.sender_number} placeholder="+14155238886" onChange={(e) => set({ sender_number: e.target.value })} />
                  </Field>
                </>
              )}
              <Field label="Webhook URL" hint={webhook ? "Paste this into the provider." : "Save to get the webhook URL for this provider."}>
                <div className="flex gap-2">
                  <Input readOnly value={webhook || ""} placeholder="—" className="font-mono text-[12px]" />
                  <Btn icon={<Copy size={14} />} disabled={!webhook} onClick={() => webhook && navigator.clipboard?.writeText(webhook)}>Copy</Btn>
                </div>
              </Field>
              <div className="flex flex-wrap items-center gap-2">
                <Btn variant="primary" className="!bg-[#005B96] !text-white" icon={<Save size={14} />} busy={busy === "save"} onClick={save}>Save</Btn>
                <Btn icon={<Send size={14} />} busy={busy === "test"} disabled={!data?.configured} onClick={test}>Test connection</Btn>
                {result && <span className={`text-[12.5px] ${result.ok ? "text-emerald-700" : "text-rose-600"}`}>{result.text}</span>}
              </div>
              {data?.configured && (
                <p className="m-0 text-[12px] text-[#64748B]">
                  Last message received: {data.last_inbound_at ? timeAgo(data.last_inbound_at) : "never"}
                </p>
              )}
            </div>
            <div className="flex flex-col gap-3">
              <div className="rounded-lg border border-[#E2E5EC] bg-[#F9FAFC] p-4">
                <h3 className="m-0 mb-2 text-[13px] font-semibold">Set up {f.provider === "meta" ? "Meta" : "Twilio"}</h3>
                <ol className="m-0 flex list-decimal flex-col gap-1.5 pl-4 text-[12.5px] text-[#475569]">
                  {HELP[f.provider].map((s) => <li key={s}>{s}</li>)}
                </ol>
              </div>
              <Note>
                WhatsApp only allows free-form replies within 24 hours of the customer&apos;s last message. A reply that can&apos;t be
                delivered is added to the ticket as an internal note. Images and documents arrive as a note, not as attachments.
              </Note>
            </div>
          </div>
        </Section>
      )}
    </div>
  );
}
