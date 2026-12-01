"use client";

// Contract create / edit form (Help Desk > Contracts). Private file: not a route.
// Fields shown follow the contract kind: supplier = vendor details (never the ticket
// SLA); customer / internal = the party plus the Help Desk SLA that covered tickets use.
import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { Btn, Field, FormError, Input, Modal, Note, Select, Textarea, Toggle, hdCall } from "../_admin";
import { AiSuggest } from "../_ai_assist";
import { ContractDocuments } from "./_docs";
import { MAX_CONTRACT_VALUE, contractFormError } from "./_validate";
import { RichEditor } from "@/components/editor/RichEditor";

export type Opt = { id: number; name: string };
export type Options = {
  kinds: string[]; contract_types: string[];
  customers: Opt[]; departments: Opt[];
  slas: (Opt & { enabled: boolean })[];
  owners: (Opt & { email?: string })[];
  teams: Opt[];
  relations: string[];
  assets: (Opt & { ip?: string | null })[];
};

export const KIND_LABEL: Record<string, string> = {
  supplier: "Supplier (vendor)", customer: "Customer SLA", internal: "Internal OLA",
};
export const RELATION_LABEL: Record<string, string> = { addendum: "Addendum to", renewal: "Renewal of" };
const OWNER_TYPES: Record<string, string> = { user: "User", team: "Team", department: "Department" };
const CONTACT = { name: "", email: "", phone: "", role: "" };
type Contact = typeof CONTACT;

export const TYPE_LABEL: Record<string, string> = {
  support: "Support", maintenance: "Maintenance", managed_service: "Managed service",
  warranty: "Warranty", license: "Licence", other: "Other",
};

const EMPTY = {
  reference: "", title: "", kind: "supplier", contract_type: "support", status: "active",
  customer_id: "", department_id: "", sla_id: "",
  supplier_name: "", supplier_contact: "", supplier_email: "", supplier_phone: "",
  support_reference: "", supplier_terms: "", po_number: "", po_date: "",
  start_date: "", end_date: "", auto_renew: false, notice_days: "30",
  value: "", currency: "USD", notes: "", asset_ids: [] as number[],
  parent_id: "", relation: "addendum", alert_days: "90,60,30",
  hours_total: "", hours_period: "monthly", hours_rollover: false,
  uc_response_minutes: "", uc_resolve_minutes: "", uc_calendar_sla_id: "",
  accountable_type: "", accountable_id: "", responsible_type: "", responsible_id: "",
  primary_contact: CONTACT as Contact, secondary_contact: CONTACT as Contact,
};
type Form = typeof EMPTY;

const day = (iso?: string | null) => (iso ? iso.slice(0, 10) : "");

function fromRow(c: any): Form {
  const s = (v: any) => (v === null || v === undefined ? "" : String(v));
  return {
    ...EMPTY,
    ...Object.fromEntries(Object.keys(EMPTY).map((k) => [k, s(c[k])])),
    auto_renew: !!c.auto_renew,
    hours_rollover: !!c.hours_rollover, hours_period: c.hours_period || "monthly",
    relation: c.relation || "addendum",
    primary_contact: { ...CONTACT, ...(c.primary_contact || {}) },
    secondary_contact: { ...CONTACT, ...(c.secondary_contact || {}) },
    start_date: day(c.start_date), end_date: day(c.end_date), po_date: day(c.po_date),
    asset_ids: (c.assets || []).map((a: any) => a.id),
  } as Form;
}

export function ContractForm({ open, contract, options, contracts, canManage, onClose, onSaved }: {
  open: boolean; contract?: any; options: Options | null; contracts: any[]; canManage: boolean;
  onClose: () => void; onSaved: () => void;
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
    const bad = contractFormError(f);
    if (bad) { setErr(bad); return; }
    setErr(null); setBusy(true);
    const body: Record<string, any> = { ...f, notice_days: f.notice_days || "30" };
    if (isSupplier) { body.customer_id = null; body.department_id = null; body.sla_id = null; body.hours_total = null; }
    else { body.supplier_name = null; body.uc_response_minutes = null; body.uc_resolve_minutes = null; body.uc_calendar_sla_id = null; }
    if (f.kind !== "customer") body.customer_id = null;
    if (f.kind !== "internal") body.department_id = null;
    for (const k of Object.keys(body)) if (body[k] === "") body[k] = null;
    for (const r of ["accountable", "responsible"]) if (!body[`${r}_type`]) body[`${r}_id`] = null;
    if (!body.parent_id) body.relation = null;
    const r = contract ? await hdCall("put", `/contracts/${contract.id}`, body) : await hdCall("post", "/contracts", body);
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };

  return (
    <Modal open={open} onClose={onClose} wide fullscreen
      title={contract ? `Contract — ${contract.title || contract.reference}` : "New contract"}
      subtitle="Supplier contracts record what a vendor owes you. Customer and internal contracts set the SLA for the tickets they cover."
      footer={<>
        <Btn variant="ghost" onClick={onClose}>{canManage ? "Cancel" : "Close"}</Btn>
        {canManage && <Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} onClick={save}>{contract ? "Save changes" : "Create contract"}</Btn>}
      </>}>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Contract number" required><Input value={f.reference} onChange={(e) => set("reference", e.target.value)} placeholder="e.g. CISCO-SNT-2026-014" /></Field>
        <Field label="Title" required><Input value={f.title} onChange={(e) => set("title", e.target.value)} placeholder="e.g. Core network SmartNet 24x7" /></Field>
        <div className="sm:col-span-2"><AiSuggest form="contract" text={{ title: f.title, reference: f.reference, notes: f.notes }} obj={f} keys={["kind", "contract_type", "supplier_name", "supplier_terms"]} patch={(p) => setF((x) => ({ ...x, ...p }))} /></div>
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

        <Field label="Parent contract" hint="Make this an addendum or renewal of a master contract. Blank party and dates are taken from the parent.">
          <Select value={f.parent_id} onChange={(e) => {
            const p = contracts.find((c) => String(c.id) === e.target.value);
            setF((x) => ({ ...x, parent_id: e.target.value, ...(p && !contract ? { kind: p.kind } : {}) }));
          }}>
            <option value="">None (a master contract)</option>
            {contracts.filter((c) => c.id !== contract?.id).map((c) => <option key={c.id} value={c.id}>{c.reference} · {c.title}</option>)}
          </Select>
        </Field>
        {f.parent_id ? (
          <Field label="Relation to parent">
            <Select value={f.relation} onChange={(e) => set("relation", e.target.value)}>
              {(options?.relations || ["addendum", "renewal"]).map((r) => <option key={r} value={r}>{r === "renewal" ? "Renewal" : "Addendum"}</option>)}
            </Select>
          </Field>
        ) : <div className="hidden sm:block" />}

        {isSupplier ? (<>
          <Field label="Supplier" required={!f.parent_id}><Input value={f.supplier_name} onChange={(e) => set("supplier_name", e.target.value)} placeholder="e.g. Cisco Systems" /></Field>
          <Field label="Supplier support ID" hint="Your customer / support number with the vendor."><Input value={f.support_reference} onChange={(e) => set("support_reference", e.target.value)} /></Field>
          <Field label="Support contact"><Input value={f.supplier_contact} onChange={(e) => set("supplier_contact", e.target.value)} /></Field>
          <Field label="Support phone"><Input value={f.supplier_phone} onChange={(e) => set("supplier_phone", e.target.value)} /></Field>
          <Field label="Support email"><Input type="email" value={f.supplier_email} onChange={(e) => set("supplier_email", e.target.value)} /></Field>
          <Field label="Vendor commitment" hint="Shown to agents on covered tickets, e.g. “4h on-site, 24x7”."><Input value={f.supplier_terms} onChange={(e) => set("supplier_terms", e.target.value)} /></Field>
          <Field label="Supplier responds within (minutes)" hint="Underpinning contract: covered tickets run this supplier clock. Blank = not timed.">
            <Input type="number" min={1} max={525600} value={f.uc_response_minutes} onChange={(e) => set("uc_response_minutes", e.target.value)} placeholder="e.g. 60" />
          </Field>
          <Field label="Supplier resolves within (minutes)">
            <Input type="number" min={1} max={525600} value={f.uc_resolve_minutes} onChange={(e) => set("uc_resolve_minutes", e.target.value)} placeholder="e.g. 480" />
          </Field>
          {(f.uc_response_minutes || f.uc_resolve_minutes) ? (
            <Field label="Supplier working hours" hint="The working days, hours and holidays of this SLA policy.">
              <Select value={f.uc_calendar_sla_id} onChange={(e) => set("uc_calendar_sla_id", e.target.value)}>
                <option value="">Round the clock (24×7)</option>
                {(options?.slas || []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </Select>
            </Field>
          ) : <div className="hidden sm:block" />}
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
          <Field label="Pre-paid hours" hint="Billable time logged on covered tickets is taken from this bank. Blank = no hours bank.">
            <Input type="number" min={0} step="0.5" value={f.hours_total} onChange={(e) => set("hours_total", e.target.value)} placeholder="e.g. 40" />
          </Field>
          {f.hours_total ? (
            <div className="grid grid-cols-2 gap-3">
              <Field label="Hours per">
                <Select value={f.hours_period} onChange={(e) => set("hours_period", e.target.value)}>
                  <option value="monthly">Month</option><option value="yearly">Year</option><option value="one_off">Whole contract (one-off)</option>
                </Select>
              </Field>
              <div className="flex items-end pb-2">{f.hours_period !== "one_off" && <Toggle checked={f.hours_rollover} onChange={(v) => set("hours_rollover", v)} label="Roll over unused hours" />}</div>
            </div>
          ) : <div className="hidden sm:block" />}
        </>)}

        <Field label="Start date"><Input type="date" value={f.start_date} onChange={(e) => set("start_date", e.target.value)} /></Field>
        <Field label="End date" hint="Blank = open-ended."><Input type="date" min={f.start_date || undefined} value={f.end_date} onChange={(e) => set("end_date", e.target.value)} /></Field>
        <Field label="Renewal alert (days before end)"><Input type="number" min={0} max={3650} value={f.notice_days} onChange={(e) => set("notice_days", e.target.value)} /></Field>
        <Field label="Expiry email alerts (days before end)" hint="Each window emails the accountable and responsible owners once, e.g. 90,60,30.">
          <Input value={f.alert_days} maxLength={40} onChange={(e) => set("alert_days", e.target.value)} placeholder="90,60,30" />
        </Field>
        <Field label="PO number" hint="The purchase order this contract was bought under."><Input value={f.po_number} maxLength={120} onChange={(e) => set("po_number", e.target.value)} placeholder="e.g. PO-2026-0417" /></Field>
        <Field label="PO date"><Input type="date" value={f.po_date} onChange={(e) => set("po_date", e.target.value)} /></Field>
        <Field label="Value"><Input type="number" min={0} max={MAX_CONTRACT_VALUE} step="0.01" value={f.value} onChange={(e) => set("value", e.target.value)} /></Field>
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
      <div className="mt-5 grid gap-4 sm:grid-cols-2">
        <OwnerPick label="Accountable owner" hint="Answers for the contract; gets the expiry emails." role="accountable" f={f} setF={setF} options={options} />
        <OwnerPick label="Responsible owner" hint="Manages it day to day; also gets the expiry emails." role="responsible" f={f} setF={setF} options={options} />
        <ContactFields label="Primary contact" value={f.primary_contact} onChange={(v) => set("primary_contact", v)} />
        <ContactFields label="Secondary contact" value={f.secondary_contact} onChange={(v) => set("secondary_contact", v)} />
      </div>
      {contract && (
        <div className="mt-5"><Field label="Documents" hint="The signed contract and its addenda, kept per version.">
          <ContractDocuments contractId={contract.id} canManage={canManage} />
        </Field></div>
      )}
      <div className="mt-4"><Field label="Notes"><RichEditor value={f.notes || ""} onChange={(v) => set("notes", v)} minHeight={90} placeholder="Renewal terms, contacts, anything worth remembering…" /></Field></div>
      {!isSupplier && !f.sla_id && <div className="mt-3"><Note>Without an SLA this contract is listed on covered tickets but does not change their deadlines.</Note></div>}
      {!canManage && <div className="mt-3"><Note>You can view this contract. A Help Desk administrator can change it.</Note></div>}
      <div className="mt-3"><FormError msg={err} /></div>
    </Modal>
  );
}

function OwnerPick({ label, hint, role, f, setF, options }: {
  label: string; hint: string; role: "accountable" | "responsible"; f: Form;
  setF: React.Dispatch<React.SetStateAction<Form>>; options: Options | null;
}) {
  const tk = `${role}_type` as const, ik = `${role}_id` as const;
  const type = f[tk];
  const list: Opt[] = type === "user" ? options?.owners || [] : type === "team" ? options?.teams || []
    : type === "department" ? options?.departments || [] : [];
  return (
    <Field label={label} hint={hint}>
      <div className="flex gap-2">
        <div className="w-36 shrink-0"><Select aria-label={`${label} type`} value={type}
          onChange={(e) => setF((p) => ({ ...p, [tk]: e.target.value, [ik]: "" }))}>
          <option value="">Nobody</option>
          {Object.entries(OWNER_TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </Select></div>
        {type && <Select aria-label={label} value={f[ik]} onChange={(e) => setF((p) => ({ ...p, [ik]: e.target.value }))}>
          <option value="">Choose…</option>
          {list.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </Select>}
      </div>
    </Field>
  );
}

function ContactFields({ label, value, onChange }: { label: string; value: Contact; onChange: (v: Contact) => void }) {
  const put = (k: keyof Contact, v: string) => onChange({ ...value, [k]: v });
  return (
    <Field label={label}>
      <div className="grid grid-cols-2 gap-2">
        <Input aria-label={`${label} name`} placeholder="Name" maxLength={255} value={value.name} onChange={(e) => put("name", e.target.value)} />
        <Input aria-label={`${label} role`} placeholder="Role" maxLength={255} value={value.role} onChange={(e) => put("role", e.target.value)} />
        <Input aria-label={`${label} email`} type="email" placeholder="Email" maxLength={255} value={value.email} onChange={(e) => put("email", e.target.value)} />
        <Input aria-label={`${label} phone`} placeholder="Phone" maxLength={255} value={value.phone} onChange={(e) => put("phone", e.target.value)} />
      </div>
    </Field>
  );
}
