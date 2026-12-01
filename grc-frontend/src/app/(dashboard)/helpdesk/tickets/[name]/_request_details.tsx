"use client";

/** "Request details" (r18): the answers to the catalogue item's request form, read as label → value (a person
 *  and a CI are links), with what the requester still owes. Agents with edit rights change them in place
 *  (PUT /helpdesk/tickets/{id}/custom-fields: checked per type, audited). Nothing when the item has no form.
 *  Private file: not a route. */
import { useState } from "react";
import Link from "next/link";
import { ClipboardList } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, FormError, hdCall } from "../../_admin";
import { FormFields, answersFromBlock, answersPayload, type FormAnswers, type RequestFormBlock } from "../../_request_form";
import { fmtDate } from "../../_dates";
import { Card } from "./_kit";

export function RequestDetails({ name, block, onChanged }: { name: string; block?: RequestFormBlock | null; onChanged: () => void }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const [draft, setDraft] = useState<FormAnswers | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!block) return null;

  const save = async () => {
    if (!draft) return;
    const next = answersPayload(block.questions, draft);
    // only what changed (a cleared answer goes as null): a still-unanswered required question doesn't block the save
    const values = Object.fromEntries(block.questions.map((q) => String(q.id))
      .filter((k) => JSON.stringify(next[k] ?? null) !== JSON.stringify(block.answers[k] ?? null)).map((k) => [k, next[k] ?? null]));
    if (!Object.keys(values).length) { setDraft(null); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/helpdesk/tickets/${encodeURIComponent(name)}/custom-fields`, { values });
    setBusy(false);
    if (r.ok) { setDraft(null); onChanged(); } else setErr(r.error || "Couldn't save the answers.");
  };

  return (
    <Card title="Request details" icon={<ClipboardList size={14} className="text-[#64748B]" />}
      sub={block.missing.length ? <span className="text-amber-700">Waiting on the requester for {block.missing.join(", ")}.</span> : undefined}
      actions={canEdit && !draft ? <Btn variant="subtle" onClick={() => { setDraft(answersFromBlock(block)); setErr(null); }}>Edit</Btn> : undefined}>
      {draft ? (
        <div className="space-y-3">
          <FormError msg={err} />
          <FormFields questions={block.questions} answers={draft} onChange={setDraft} ci="agent" />
          <div className="flex justify-end gap-2">
            <Btn onClick={() => setDraft(null)} disabled={busy}>Cancel</Btn>
            <Btn variant="primary" onClick={save} busy={busy}>Save</Btn>
          </div>
        </div>
      ) : (
        <dl className="m-0 grid gap-x-6 gap-y-2.5 sm:grid-cols-2">
          {block.rows.map((r) => (
            <div key={r.id} className={`min-w-0 ${r.type === "textarea" ? "sm:col-span-2" : ""}`}>
              <dt className="text-[11px] font-medium text-[#94A3B8]">{r.label}</dt>
              <dd className="m-0 whitespace-pre-wrap break-words text-[13px] text-[#0F172A]">
                {r.text == null ? <span className="text-slate-300">Not answered</span>
                  : r.email ? <a href={`mailto:${r.email}`} className="font-medium text-[var(--color-base)] hover:underline">{r.text}</a>
                    : r.ci_id != null ? <Link href={`/helpdesk/admin/cmdb?tab=cis&open=${r.ci_id}`} className="font-medium text-[var(--color-base)] hover:underline">{r.text}</Link>
                      : r.type === "date" ? fmtDate(r.text, r.text)
                        : r.text}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </Card>
  );
}
