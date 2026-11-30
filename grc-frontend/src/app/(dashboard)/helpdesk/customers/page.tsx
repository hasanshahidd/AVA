"use client";

import { useMemo, useState } from "react";
import { Building2, Search, Globe, Pencil, Users } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { PageHeader, RefreshBtn, Table, Empty, ErrorBanner, Loading, useHd } from "../_ui";
import { NewBtn, hdCall } from "../_admin";
import { ConfirmDelete, EditModal, type FieldSpec } from "../_crud";
import { CustomerContactsModal } from "./_members";
import { HowThisWorks } from "../_how";
import { NoAccess } from "../_access";

// Writes are gated on helpdesk:settings:manage (people.py customer endpoints).
const FIELDS: FieldSpec[] = [
  { key: "customer_name", label: "Customer name", required: true },
  { key: "domain", label: "Domain", max: 140 },
  { key: "is_vip", label: "VIP requester", toggle: true, hint: "VIP requesters: their tickets show a VIP chip, and escalation rules can act on them with the condition Requester is VIP." },
];

const primaryName = (c: any): string | undefined =>
  (c.contacts || []).find((m: any) => m.contact === c.primary_contact)?.full_name;

export default function CustomersPage() {
  const { data, loading, error, reload, denied } = useHd<any>("/helpdesk/customers");
  const [q, setQ] = useState("");
  const [editing, setEditing] = useState<any | null | undefined>(undefined); // undefined = closed, null = new
  const [membersOf, setMembersOf] = useState<string | null>(null); // customer id whose contacts are open
  const canWrite = usePermissions().hasPermission("helpdesk:settings:manage");
  const customers: any[] = Array.isArray(data?.customers) ? data.customers : [];
  const rows = useMemo(() => {
    const s = q.toLowerCase();
    return customers.filter((c) => !s || [c.customer_name, c.name, c.domain].some((v) => (v || "").toLowerCase().includes(s)));
  }, [customers, q]);

  return (
    <div className="space-y-5 p-6">
      <PageHeader icon={Building2} title="Customers" subtitle={denied ? undefined : `${customers.length} customer${customers.length === 1 ? "" : "s"}`}
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search customers…"
              className="w-60 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          <RefreshBtn onClick={reload} loading={loading} />
          {canWrite && !denied && <NewBtn label="New customer" onClick={() => setEditing(null)} />}
        </>} />
      <HowThisWorks id="customers-page">
        Customers are the organisations you support. A ticket can be linked to a customer from its side panel, and
        contracts can be held against a customer. Open <b>manage</b> in the Contacts column to choose which contacts belong
        to the customer and who the primary contact is. Switch on <b>VIP requester</b> in the edit form to mark a key
        customer: every ticket linked to it shows a VIP chip, and an escalation rule with the condition Requester is VIP
        can notify, reassign or raise its priority. Deleting a customer keeps its tickets; they only lose the link.
      </HowThisWorks>
      {denied ? <NoAccess what="customers" perm="helpdesk:settings:manage" /> : error && <ErrorBanner msg={error} />}
      {denied ? null : loading ? <Loading what="customers" /> : rows.length === 0 ? <Empty icon={Building2} title={q ? "No customers found" : "No customers yet"} hint={q ? "Try a different search." : canWrite ? "Add your first customer, then open its contacts to set a primary contact." : undefined} /> : (
        <Table head={canWrite ? ["Customer", "Domain", "Contacts", ""] : ["Customer", "Domain", "Contacts"]}>
          {rows.map((c) => (
            <tr key={c.name} className="hover:bg-slate-50">
              <td className="px-4 py-2.5"><div className="flex items-center gap-3">
                <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-100 text-slate-500"><Building2 size={16} /></span>
                <span className="font-medium text-[var(--color-text)]">{c.customer_name || c.name}</span>
                {c.is_vip && <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800">VIP</span>}</div></td>
              <td className="px-4 py-2.5">{c.domain
                ? <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-700"><Globe size={12} />{c.domain}</span>
                : <span className="text-slate-300">—</span>}</td>
              <td className="px-4 py-2.5 text-slate-600">{canWrite ? (
                <button onClick={() => setMembersOf(c.name)} className="inline-flex items-center gap-1.5 font-medium text-[#005B96] hover:underline">
                  <Users size={14} />{c.contacts_count ?? 0} · manage
                </button>
              ) : (c.contacts_count ?? 0)}
                {primaryName(c) && <div className="text-xs text-slate-500">Primary: {primaryName(c)}</div>}
              </td>
              {canWrite && (
                <td className="px-4 py-2.5 text-right"><span className="inline-flex items-center gap-3">
                  <button onClick={() => setEditing(c)} aria-label={`Edit ${c.customer_name}`} className="text-slate-300 hover:text-[#005B96]"><Pencil size={15} /></button>
                  {/* tickets are kept; they only lose the customer link */}
                  <ConfirmDelete label={c.customer_name} run={() => hdCall("delete", `/helpdesk/customers/${encodeURIComponent(c.name)}`)} onDone={reload} />
                </span></td>
              )}
            </tr>
          ))}
        </Table>
      )}
      <EditModal ai="customer" open={editing !== undefined} title={editing ? "Edit customer" : "New customer"}
        fields={FIELDS} row={editing ?? null} onClose={() => setEditing(undefined)}
        save={(v) => (editing
          ? hdCall("post", `/helpdesk/customers/${encodeURIComponent(editing.name)}/update`, v)
          : hdCall("post", "/helpdesk/customers", { ...v, domain: v.domain || null }))}
        onSaved={() => { setEditing(undefined); reload(); }} />
      {membersOf && customers.find((c) => c.name === membersOf) && (
        <CustomerContactsModal customer={customers.find((c) => c.name === membersOf)} onClose={() => setMembersOf(null)} onChanged={reload} />
      )}
    </div>
  );
}
