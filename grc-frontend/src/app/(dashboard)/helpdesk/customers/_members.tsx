"use client";

// Customers → Contacts: a customer's contact people and its primary contact.
// POST /helpdesk/customers/{id}/contacts {contacts:[id]}, DELETE …/contacts/{id},
// POST …/primary-contact {contact}. Members come in the /helpdesk/customers list.
import { useState } from "react";
import Link from "next/link";
import { Star, Trash2, UserPlus } from "lucide-react";
import { useHd } from "../_ui";
import { Btn, FormError, Modal, Select, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";

type Member = { contact: string; full_name: string; email_id?: string | null; is_manager: boolean };
export type CustomerRow = { name: string; customer_name: string; primary_contact?: string | null; contacts?: Member[] };

export function CustomerContactsModal({ customer, onClose, onChanged }: {
  customer: CustomerRow; onClose: () => void; onChanged: () => void;
}) {
  const all = useHd<{ contacts: { name: string; first_name?: string; last_name?: string; email_id?: string }[] }>("/helpdesk/contacts");
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const members = customer.contacts || [];
  const memberIds = new Set(members.map((m) => m.contact));
  const choices = (all.data?.contacts || []).filter((c) => !memberIds.has(String(c.name)));
  const base = `/helpdesk/customers/${encodeURIComponent(customer.name)}`;

  const run = async (key: string, fn: () => ReturnType<typeof hdCall>) => {
    setBusy(key); setErr(null);
    const r = await fn();
    setBusy(null);
    if (r.ok) onChanged(); else setErr(r.error || "That didn't work. Please try again.");
    return r.ok;
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={`Contacts of ${customer.customer_name}`} wide
      footer={<Btn onClick={onClose} disabled={!!busy}>Done</Btn>}>
      <div className="flex flex-col gap-3.5">
        <HowThisWorks id="customers-members">
          Add the people who raise tickets for this customer. <b>Make primary</b> marks the main point of contact: their
          email and mobile are copied onto the customer record and they become a customer manager. Removing the primary
          contact clears it. Create new people in{" "}
          <Link href="/helpdesk/contacts" className="font-medium text-[#005B96] hover:underline">Contacts</Link> first.
        </HowThisWorks>
        <FormError msg={err} />
        {members.length === 0 ? (
          <p className="m-0 rounded-lg border border-dashed border-slate-300 py-6 text-center text-[13px] text-slate-500">
            No contacts yet. Add the first one below, then make them primary.
          </p>
        ) : (
          <ul className="m-0 list-none divide-y divide-slate-100 rounded-lg border border-slate-200 p-0">
            {members.map((m) => {
              const primary = customer.primary_contact === m.contact;
              return (
                <li key={m.contact} className="flex items-center gap-3 px-3.5 py-2.5">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-medium text-[#0F172A]">{m.full_name}
                      {primary && <span className="ml-2 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700">Primary</span>}
                      {!primary && m.is_manager && <span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">Manager</span>}
                    </div>
                    <div className="truncate text-xs text-slate-500">{m.email_id || "No email"}</div>
                  </div>
                  {!primary && (
                    <Btn icon={<Star size={13} />} busy={busy === `p${m.contact}`} disabled={!!busy}
                      onClick={() => run(`p${m.contact}`, () => hdCall("post", `${base}/primary-contact`, { contact: m.contact }))}>
                      Make primary
                    </Btn>
                  )}
                  <button type="button" aria-label={`Remove ${m.full_name}`} title="Remove from this customer" disabled={!!busy}
                    onClick={() => run(`r${m.contact}`, () => hdCall("delete", `${base}/contacts/${encodeURIComponent(m.contact)}`))}
                    className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                </li>
              );
            })}
          </ul>
        )}
        <div className="flex items-center gap-2">
          <Select value={pick} onChange={(e) => setPick(e.target.value)} aria-label="Contact to add" className="flex-1">
            <option value="">{all.loading ? "Loading contacts…" : choices.length ? "Choose a contact to add…" : "Every contact is already added"}</option>
            {choices.map((c) => (
              <option key={c.name} value={String(c.name)}>
                {[c.first_name, c.last_name].filter(Boolean).join(" ") || c.email_id}{c.email_id ? ` (${c.email_id})` : ""}
              </option>
            ))}
          </Select>
          <Btn variant="primary" icon={<UserPlus size={14} />} disabled={!pick || !!busy} busy={busy === "add"}
            onClick={async () => { if (await run("add", () => hdCall("post", `${base}/contacts`, { contacts: [pick] }))) setPick(""); }}>
            Add
          </Btn>
        </div>
      </div>
    </Modal>
  );
}
