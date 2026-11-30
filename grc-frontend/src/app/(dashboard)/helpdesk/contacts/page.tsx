"use client";

import { useMemo, useState } from "react";
import { Contact, Pencil, Search } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Avatar, PageHeader, RefreshBtn, Table, Empty, ErrorBanner, Loading, useHd } from "../_ui";
import { NewBtn, hdCall } from "../_admin";
import { ConfirmDelete, EditModal, type FieldSpec } from "../_crud";
import { HowThisWorks } from "../_how";
import { NoAccess } from "../_access";

// Writes are gated on helpdesk:settings:manage (contacts.py).
const FIELDS: FieldSpec[] = [
  { key: "first_name", label: "First name", required: true, max: 140 },
  { key: "last_name", label: "Last name", max: 140 },
  { key: "email_id", label: "Email", type: "email", required: true },
  { key: "phone", label: "Phone", max: 40 },
  { key: "company_name", label: "Company" },
  { key: "is_vip", label: "VIP requester", toggle: true, hint: "VIP requesters: their tickets show a VIP chip, and escalation rules can act on them with the condition Requester is VIP." },
];
const full = (c: any) => [c.first_name, c.last_name].filter(Boolean).join(" ") || c.name || "";

export default function ContactsPage() {
  const { data, loading, error, reload, denied } = useHd<any>("/helpdesk/contacts");
  const [q, setQ] = useState("");
  const [editing, setEditing] = useState<any | null | undefined>(undefined); // undefined = closed, null = new
  const canWrite = usePermissions().hasPermission("helpdesk:settings:manage");
  const contacts: any[] = Array.isArray(data?.contacts) ? data.contacts : [];
  const rows = useMemo(() => {
    const s = q.toLowerCase();
    return contacts.filter((c) => !s || [full(c), c.email_id, c.phone, c.company_name].some((v) => (v || "").toLowerCase().includes(s)));
  }, [contacts, q]);

  return (
    <div className="space-y-5 p-6">
      <PageHeader icon={Contact} title="Contacts" subtitle={denied ? undefined : `${contacts.length} contact${contacts.length === 1 ? "" : "s"}`}
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search contacts…"
              className="w-60 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          <RefreshBtn onClick={reload} loading={loading} />
          {canWrite && !denied && <NewBtn label="New contact" onClick={() => setEditing(null)} />}
        </>} />
      <HowThisWorks>
        Contacts are the people who raise tickets, usually outside your own staff. A ticket can name a contact in its
        side panel, and a customer&apos;s contact list (Customers → manage) is picked from here, so create the person here
        first. Switch on <b>VIP requester</b> in the edit form for a key person: tickets they raise or are the contact
        on show a VIP chip, and an escalation rule with the condition Requester is VIP can act on them. Deleting a
        contact keeps their tickets; the tickets only lose the contact link. Adding and editing needs the Help Desk
        settings permission.
      </HowThisWorks>
      {denied ? <NoAccess what="contacts" perm="helpdesk:settings:manage" /> : error && <ErrorBanner msg={error} />}
      {denied ? null : loading ? <Loading what="contacts" /> : rows.length === 0 ? <Empty icon={Contact} title={q ? "No contacts found" : "No contacts yet"} hint={q ? "Try a different search." : canWrite ? "Add your first contact with New contact." : "Ask a Help Desk admin to add contacts."} /> : (
        <Table head={canWrite ? ["Name", "Email", "Phone", "Company", ""] : ["Name", "Email", "Phone", "Company"]}>
          {rows.map((c) => (
            <tr key={c.name} className="hover:bg-slate-50">
              <td className="px-4 py-2.5"><div className="flex items-center gap-3"><Avatar name={full(c)} size={32} /><span className="font-medium text-[var(--color-text)]">{full(c) || "—"}</span>{c.is_vip && <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800">VIP</span>}</div></td>
              <td className="px-4 py-2.5 text-slate-600">{c.email_id || "—"}</td>
              <td className="px-4 py-2.5 text-slate-600">{c.phone || "—"}</td>
              <td className="px-4 py-2.5 text-slate-600">{c.company_name || "—"}</td>
              {canWrite && (
                <td className="px-4 py-2.5 text-right"><span className="inline-flex items-center gap-3">
                  <button onClick={() => setEditing(c)} aria-label={`Edit ${full(c)}`} className="text-slate-300 hover:text-[#005B96]"><Pencil size={15} /></button>
                  {/* tickets are kept; they only lose the contact link */}
                  <ConfirmDelete label={full(c)} run={() => hdCall("delete", `/helpdesk/contacts/${encodeURIComponent(c.name)}`)} onDone={reload} />
                </span></td>
              )}
            </tr>
          ))}
        </Table>
      )}
      <EditModal ai="contact" open={editing !== undefined} title={editing ? "Edit contact" : "New contact"}
        fields={FIELDS} row={editing ?? null} onClose={() => setEditing(undefined)}
        save={(v) => (editing
          ? hdCall("post", `/helpdesk/contacts/${encodeURIComponent(editing.name)}`, v)
          : hdCall("post", "/helpdesk/contacts", { ...v, email: v.email_id }))}
        onSaved={() => { setEditing(undefined); reload(); }} />
    </div>
  );
}
