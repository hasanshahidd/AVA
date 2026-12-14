"use client";

/** Help Desk Settings → Help Desk AI features: the AI suggestion switches (GET/PUT /helpdesk/ai/settings). They use
 *  the same AI connection as the root cause analysis; the provider, model and key are set in Administration (r15). */
import { useState } from "react";
import { usePermissions } from "@/hooks/usePermissions";
import { ErrorBanner, Loading, useHd } from "../_ui";
import { Btn, FormError, Note, Section, Toggle, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";
import Link from "next/link";

/** The Help Desk uses CAIVA's own AI (the server's key), like every feature; this page only switches features. */
export function AiProviderLine() {
  return (
    <p className="m-0 rounded-lg border border-[#E2E5EC] bg-[#F8FAFC] px-3 py-2 text-[12.5px] text-[#334155]">
      These features use CAIVA&apos;s own AI, the same as every other CAIVA feature. What they spent shows in{" "}
      <Link href="/admin/ai-usage" className="font-semibold text-[#005B96] hover:underline">Administration → CAIVA&apos;s own AI usage</Link>.
    </p>
  );
}

type Settings = { ai_form_suggestions: boolean; ai_email_category: boolean; ai_configured: boolean };
type Key = "ai_form_suggestions" | "ai_email_category";

const SWITCHES: [Key, string, string][] = [
  ["ai_form_suggestions", "AI form suggestions",
    "While someone types in a Help Desk form (new ticket, portal request, change plan, KB article, catalogue, templates, approval chains, custom fields, rules and the other settings forms), the AI suggests the other fields from your real options. On a ticket, the Escalate reason, worklog note, major-incident update and change review are drafted from the ticket's masked replies and notes."],
  ["ai_email_category", "AI category on channel tickets",
    "A ticket that arrives with no category by email, WhatsApp, the requester portal, the intake API or a monitoring alert gets the AI's category, type and priority as suggestions an agent applies on the ticket."],
];

export function AiAssistSettingsSection() {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:settings:manage");
  const { data, loading, error, reload } = useHd<Settings>("/helpdesk/ai/settings");
  const [draft, setDraft] = useState<Partial<Record<Key, boolean>>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const value = (k: Key) => (k in draft ? !!draft[k] : !!data?.[k]);

  const save = async () => {
    setBusy(true); setErr(null); setMsg(null);
    const r = await hdCall("put", "/helpdesk/ai/settings", draft);
    setBusy(false);
    if (r.ok) { setMsg("Settings saved."); setDraft({}); reload(); } else setErr(r.error || "Save failed.");
  };

  return (
    <Section title="AI suggestions" description="Let the AI fill in form fields from what people type, and classify tickets from every channel."
      action={canManage ? <Btn variant="primary" busy={busy} disabled={!Object.keys(draft).length} onClick={save}>Save changes</Btn> : undefined}>
      <HowThisWorks id="settings-ai-assist">
        These use the same AI connection as the root cause analysis below. When someone types a description or a name in a
        form, a small &ldquo;AI suggestions&rdquo; box under it lists values for the other fields, each with how sure the AI is
        and why. The AI may only pick from your own departments, teams, agents, categories, priorities, catalogue items and
        CIs; anything else is thrown away. Nothing changes until the person clicks Apply (or Apply all, which skips any field
        they already changed), and every applied suggestion is recorded in the audit log. Before anything is sent, passwords,
        keys, tokens, card numbers, IBANs and email addresses are masked (and IP addresses, if you turned that on for the AI
        connection); option values such as emails and ids never leave. Both switches are on by default once AI is connected.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      <FormError msg={err} />
      {msg && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{msg}</div>}
      {loading && !data ? <Loading what="settings" /> : data && (
        <div className="flex max-w-xl flex-col gap-3 rounded-xl border border-[#E2E5EC] bg-white p-4">
          {!data.ai_configured && <Note>No AI is connected yet, so forms show &ldquo;AI suggestions are off&rdquo;. Connect one in Administration → AI provider first.</Note>}
          {SWITCHES.map(([k, label, hint]) => (
            <div key={k} className="flex flex-col gap-0.5">
              {canManage
                ? <Toggle checked={value(k)} onChange={(v) => setDraft((d) => ({ ...d, [k]: v }))} label={label} />
                : <span className="text-[12.5px] text-[#334155]">{label}: <b>{value(k) ? "on" : "off"}</b></span>}
              <span className="pl-11 text-[11.5px] text-[#64748B]">{hint}</span>
            </div>
          ))}
          {!canManage && <p className="text-[11.5px] text-[#94A3B8]">Read only: changing these needs the Help Desk settings manage permission.</p>}
        </div>
      )}
    </Section>
  );
}
