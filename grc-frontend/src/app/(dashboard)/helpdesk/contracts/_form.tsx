"use client";

// Contract create / edit form (Help Desk > Contracts). Private file: not a route.
// Fields shown follow the contract kind: supplier = vendor details (never the ticket
// SLA); customer / internal = the party plus the Help Desk SLA that covered tickets use.
import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { Btn, Field, FormError, Input, Modal, Note, Select, Textarea, Toggle, hdCall } from "../_admin";

export type Opt = { id: number; name: string };
export type Options = {
  kinds: string[]; contract_types: string[];
  customers: Opt[]; departments: Opt[];
  slas: (Opt & { enabled: boolean })[];
  owners: (Opt & { email?: string })[];
  assets: (Opt & { ip?: string | null })[];
};

export const KIND_LABEL: Record<string, string> = {
  supplier: "Supplier (vendor)", customer: "Customer SLA", internal: "Internal OLA",
};
export const TYPE_LABEL: Record<string, string> = {
  support: "Support", maintenance: "Maintenance", managed_service: "Managed service",
  warranty: "Warranty", license: "Licence", other: "Other",
};

const EMPTY = {
  reference: "", title: "", kind: "supplier", contract_type: "support", status: "active",
  customer_id: "", department_id: "", sla_id: "",
  supplier_name: "", supplier_contact: "", supplier_email: "", supplier_phone: "",
  support_reference: "", supplier_terms: "",
  start_date: "", end_date: "", auto_renew: false, notice_days: "30",
  value: "", currency: "USD", owner_user_id: "", notes: "", asset_ids: [] as number[],
};
type Form = typeof EMPTY;

const day = (iso?: string | null) => (iso ? iso.slice(0, 10) : "");

function fromRow(c: any): Form {
  const s = (v: any) => (v === null || v === undefined ? "" : String(v));
  return {
    ...EMPTY,
    ...Object.fromEntries(Object.keys(EMPTY).map((k) => [k, s(c[k])])),
    auto_renew: !!c.auto_renew,
    start_date: day(c.start_date), end_date: day(c.end_date),
    asset_ids: (c.assets || []).map((a: any) => a.id),
  } as Form;
}

export function ContractForm({ open, contract, options, onClose, onSaved }: {
  open: boolean; contract?: any; options: Options | null; onClose: () => void; onSaved: () => void;
}) {
  const [f, setF] = useState<Form>(() => (contract ? fromRow(contract) : EMPTY));
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [aq, setAq] = useState("");
  const set = (k: keyof Form, v: any) => setF((p) => ({ ...p, [k]: v }));
  const isSupplier = f.kind === "supplier";

  const assets = options?.assets || [];
  const shownAssets = useMemo(() => {
    const s = aq.trim().toLowerCase();
    const picked = new Set(f.asset_ids);
    return assets
      .filter((a) => !s || a.name.toLowerCase().includes(s) || (a.ip || "").includes(s))
      .sort((a, b) => Number(picked.has(b.id)) - Number(picked.has(a.id)))
      .slice(0, 200);
  }, [assets, aq, f.asset_ids]);

  const toggleAsset = (id: number) =>
    set("asset_ids", f.asset_ids.includes(id) ? f.asset_ids.filter((x) => x !== id) : [...f.asset_ids, id]);

  const save = async () => {
    setErr(null); setBusy(true);
    const body: Record<string, any> = { ...f, notice_days: f.notice_days || "30" };
    if (isSupplier) { body.customer_id = null; body.department_id = null; body.sla_id = null; }
    else { body.supplier_name = null; }
    if (f.kind !== "customer") body.customer_id = null;
    if (f.kind !== "internal") body.department_id = null;
    for (const k of Object.keys(body)) if (body[k] === "") body[k] = null;
    const r = contract ? await hdCall("put", `/contracts/${contract.id}`, body) : await hdCall("post", "/contracts", body);
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };

  return (
    <Modal open={open} onClose={onClose} wide fullscreen
      title={contract ? `Edit contract ${contract.reference}` : "New contract"}
      subtitle="Supplier contracts record what a vendor owes you. Customer and internal contracts set the SLA for the tickets they cover."
      footer={<>
        <Btn variant="ghost" onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={busy} onClick={save}>{contract ? "Save changes" : "Create contract"}</Btn>
      </>}>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Contract number" required><Input value={f.reference} onChange={(e) => set("reference", e.target.value)} placeholder="e.g. CISCO-SNT-2026-014" /></Field>
        <Field label="Title" required><Input value={f.title} onChange={(e) => set("title", e.target.value)} placeholder="e.g. Core network SmartNet 24x7" /></Field>
        <Field label="Kind" required hint="Supplier = vendor contract. Customer / internal = your service commitment.">
          <Select value={f.kind} onChange={(e) => set("kind", e.target.value)}>
            {(options?.kinds || ["supplier", "customer", "internal"]).map((k) => <option key={k} value={k}>{KIND_LABEL[k] || k}</option>)}
          </Select>
        </Field>
        <Field label="Type">
          <Select value={f.contract_type} onChange={(e) => set("contract_type", e.target.value)}>
            {(options?.contract_types || Object.keys(TYPE_LABEL)).map((k) => <option key={k} value={k}>{TYPE_LABEL[k] || k}</option>)}
          </Select>
        </Field>

        {isSupplier ? (<>
          <Field label="Supplier" required><Input value={f.supplier_name} onChange={(e) => set("supplier_name", e.target.value)} placeholder="e.g. Cisco Systems" /></Field>
          <Field label="Supplier support ID" hint="Your customer / support number with the vendor."><Input value={f.support_reference} onChange={(e) => set("support_reference", e.target.value)} /></Field>
          <Field label="Support contact"><Input value={f.supplier_contact} onChange={(e) => set("supplier_contact", e.target.value)} /></Field>
          <Field label="Support phone"><Input value={f.supplier_phone} onChange={(e) => set("supplier_phone", e.target.value)} /></Field>
          <Field label="Support email"><Input type="email" value={f.supplier_email} onChange={(e) => set("supplier_email", e.target.value)} /></Field>
          <Field label="Vendor commitment" hint="Shown to agents on covered tickets, e.g. “4h on-site, 24x7”."><Input value={f.supplier_terms} onChange={(e) => set("supplier_terms", e.target.value)} /></Field>
        </>) : (<>
          {f.kind === "customer" ? (
            <Field label="Customer" required>
              <Select value={f.customer_id} onChange={(e) => set("customer_id", e.target.value)}>
                <option value="">Choose a customer…</option>
                {(options?.customers || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </Select>
            </Field>
          ) : (
            <Field label="Department" required>
              <Select value={f.department_id} onChange={(e) => set("department_id", e.target.value)}>
                <option value="">Choose a department…</option>
                {(options?.departments || []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
              </Select>
            </Field>
          )}
          <Field label="SLA for covered tickets" hint="Its business hours and holidays are the coverage hours. Blank = the normal SLA applies.">
            <Select value={f.sla_id} onChange={(e) => set("sla_id", e.target.value)}>
              <option value="">Normal SLA rules</option>
              {(options?.slas || []).map((s) => <option key={s.id} value={s.id}>{s.name}{s.enabled ? "" : " (disabled)"}</option>)}
            </Select>
          </Field>
        </>)}

        <Field label="Start date"><Input type="date" value={f.start_date} onChange={(e) => set("start_date", e.target.value)} /></Field>
        <Field label="End date" hint="Blank = open-ended."><Input type="date" value={f.end_date} onChange={(e) => set("end_date", e.target.value)} /></Field>
        <Field label="Renewal alert (days before end)"><Input type="number" min={0} value={f.notice_days} onChange={(e) => set("notice_days", e.target.value)} /></Field>
        <Field label="Alert goes to">
          <Select value={f.owner_user_id} onChange={(e) => set("owner_user_id", e.target.value)}>
            <option value="">Nobody</option>
            {(options?.owners || []).map((u) => <option key={u.id} value={u.id}>{u.name}{u.email ? ` (${u.email})` : ""}</option>)}
          </Select>
        </Field>
        <Field label="Value"><Input type="number" min={0} step="0.01" value={f.value} onChange={(e) => set("value", e.target.value)} /></Field>
        <Field label="Currency"><Input value={f.currency} maxLength={8} onChange={(e) => set("currency", e.target.value.toUpperCase())} /></Field>
        <Field label="Status" hint="Expired and expiring are worked out from the dates.">
          <Select value={f.status} onChange={(e) => set("status", e.target.value)}>
            <option value="active">Active</option><option value="draft">Draft</option><option value="terminated">Terminated</option>
          </Select>
        </Field>
        <div className="flex items-end pb-2"><Toggle checked={f.auto_renew} onChange={(v) => set("auto_renew", v)} label="Renews automatically" /></div>
      </div>

      <div className="mt-5">
        <Field label={`Covered assets (${f.asset_ids.length})`} hint="Tickets on these assets show this contract; for customer / internal contracts its SLA applies first.">
          <div className="rounded-lg border border-[#E2E5EC]">
            <div className="relative border-b border-[#EEF1F5]">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
              <input value={aq} onChange={(e) => setAq(e.target.value)} placeholder="Search assets by name or IP…" aria-label="Search assets"
                className="w-full rounded-t-lg py-2 pl-8 pr-3 text-[13px] outline-none" />
            </div>
            <div className="max-h-56 overflow-y-auto p-1">
              {shownAssets.length === 0 ? <p className="px-3 py-3 text-[12.5px] text-slate-400">No assets match.</p> : shownAssets.map((a) => (
                <label key={a.id} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] hover:bg-[#F6F7FB]">
                  <input type="checkbox" checked={f.asset_ids.includes(a.id)} onChange={() => toggleAsset(a.id)} />
                  <span className="font-medium text-[#0F172A]">{a.name}</span>
                  {a.ip && <span className="text-[12px] text-slate-400">{a.ip}</span>}
                </label>
              ))}
            </div>
          </div>
        </Field>
      </div>
      <div className="mt-4"><Field label="Notes"><Textarea rows={3} value={f.notes} onChange={(e) => set("notes", e.target.value)} /></Field></div>
      {!isSupplier && !f.sla_id && <div className="mt-3"><Note>Without an SLA this contract is listed on covered tickets but does not change their deadlines.</Note></div>}
      <div className="mt-3"><FormError msg={err} /></div>
    </Modal>
  );
}
