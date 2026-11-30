"use client";

// Help Desk > Contracts: supplier contracts (what vendors owe you), customer SLAs and
// internal OLAs (what the service desk owes). Every figure comes from /contracts;
// expired / expiring are worked out on the server from the dates.
import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Clock, FileSignature, FileUp, Pencil, Search, Trash2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, NewBtn, hdCall, useConfirmDelete } from "../_admin";
import { Empty, ErrorBanner, Loading, PageHeader, RefreshBtn, Table, useHd } from "../_ui";
import { ContractForm, KIND_LABEL, RELATION_LABEL, TYPE_LABEL, type Options } from "./_form";
import { ContractImport } from "./_import";
import { ContractHours, PERIOD_LABEL } from "./_hours";
import { HowThisWorks } from "../_how";
import { ExportButtons } from "../_export";
import { useOpenRecord, useQueryParam } from "@/lib/useQueryParam";
import { fmtDate } from "../_dates";

const STATUS: Record<string, { label: string; cls: string }> = {
  active: { label: "Active", cls: "bg-emerald-50 text-emerald-700" },
  expiring_soon: { label: "Expiring soon", cls: "bg-amber-50 text-amber-700" },
  expired: { label: "Expired", cls: "bg-rose-50 text-rose-700" },
  pending: { label: "Not started", cls: "bg-sky-50 text-sky-700" },
  draft: { label: "Draft", cls: "bg-slate-100 text-slate-600" },
  terminated: { label: "Terminated", cls: "bg-slate-100 text-slate-500" },
};
const KIND_CHIP: Record<string, string> = {
  supplier: "bg-violet-50 text-violet-700", customer: "bg-blue-50 text-blue-700", internal: "bg-teal-50 text-teal-700",
};
const TILES = [
  { key: "active", label: "Active" }, { key: "expiring_soon", label: "Expiring soon" },
  { key: "expired", label: "Expired" }, { key: "", label: "All contracts" },
] as const;

const fmtDay = (iso?: string | null) =>
  fmtDate(iso, "Open-ended");

export default function ContractsPage() {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:settings:manage");
  const list = useHd<any[]>("/contracts");
  const opts = useHd<Options>("/contracts/options");
  const del = useConfirmDelete();
  // search is in the URL too (?q=), written debounced with replace so typing adds no Back steps
  const [qParam, setQParam] = useQueryParam<string>("q", "", (v) => v.length <= 200);
  const [q, setQ] = useState(qParam);
  useEffect(() => {
    const t = setTimeout(() => setQParam(q.trim() ? q : null, { replace: true }), 300);
    return () => clearTimeout(t);
  }, [q, setQParam]);
  // filters in the URL (?kind=&status=) so Back from a contract and reload keep them
  const [kind, setKindParam] = useQueryParam<string>("kind", "", (v) => v in KIND_LABEL);
  const [status, setStatusParam] = useQueryParam<string>("status", "", (v) => TILES.some((t) => t.key === v));
  const setKind = (v: string) => setKindParam(v, { replace: true });
  const setStatus = (v: string) => setStatusParam(v, { replace: true });
  const [importing, setImporting] = useState(false);
  const [hoursFor, setHoursFor] = useState<any>(null);
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());

  const reload = () => { list.reload(); };
  const rows: any[] = Array.isArray(list.data) ? list.data : [];
  // the open contract is in the URL (?open=<id> / ?open=new): Back closes it and keeps the list as it was
  const openP = useOpenRecord(Array.isArray(list.data) ? list.data : undefined);
  // undefined = no dialog; null = the New form (managers only); a row = that contract (once the list has it)
  const editing: any | null | undefined = openP.isNew ? (canManage ? null : undefined) : openP.row;
  const o = opts.data;
  const nameOf = (arr: { id: number; name: string }[] | undefined, id: any) => arr?.find((x) => x.id === id)?.name;
  const party = (c: any) =>
    c.kind === "supplier" ? c.supplier_name
      : c.kind === "customer" ? nameOf(o?.customers, c.customer_id) || "Customer"
        : nameOf(o?.departments, c.department_id) || "Department";
  // what the contract covers, by the same rule the ticket lookup uses (asset, customer, department)
  const covers = (c: any): string[] => [
    (c.assets || []).length ? `${c.assets.length} asset${c.assets.length === 1 ? "" : "s"}` : "",
    c.customer_id ? `All ${nameOf(o?.customers, c.customer_id) || "customer"} tickets` : "",
    c.department_id ? `All ${nameOf(o?.departments, c.department_id) || "department"} tickets` : "",
  ].filter(Boolean);

  // tiles count the same rows the list shows (kind + search applied), so a tile equals the list it opens
  const matching = useMemo(() => {
    const s = q.trim().toLowerCase();
    return rows.filter((c) => (!kind || c.kind === kind) &&
      (!s || [c.reference, c.title, c.supplier_name, c.support_reference, c.po_number].some((v) => (v || "").toLowerCase().includes(s))));
  }, [rows, q, kind]);
  const tileCount = (key: string) => (key ? matching.filter((c) => c.effective_status === key).length : matching.length);
  const shown = useMemo(() => matching.filter((c) => !status || c.effective_status === status), [matching, status]);

  // Tree: a contract whose parent is filtered out shows as a top-level row.
  const byId = useMemo(() => new Map(rows.map((c) => [c.id, c])), [rows]);
  const { roots, kids } = useMemo(() => {
    const ids = new Set(shown.map((c) => c.id));
    const kids = new Map<number, any[]>();
    const roots: any[] = [];
    for (const c of shown) {
      if (c.parent_id && ids.has(c.parent_id)) kids.set(c.parent_id, [...(kids.get(c.parent_id) || []), c]);
      else roots.push(c);
    }
    return { roots, kids };
  }, [shown]);
  const toggle = (id: number) => setCollapsed((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  const renderRow = (c: any, depth: number, seen: Set<number>): JSX.Element[] => {
    if (seen.has(c.id)) return [];   // corrupt data can't loop the render
    seen.add(c.id);
    const st = STATUS[c.effective_status] || STATUS.active;
    const children = kids.get(c.id) || [];
    const open = !collapsed.has(c.id);
    const parent = c.parent_id ? byId.get(c.parent_id) : null;
    const row = (
      <tr key={c.id} className="hover:bg-slate-50">
        <td className="px-4 py-2.5">
          <div className="flex items-start gap-1" style={{ paddingLeft: depth * 22 }}>
            {children.length ? (
              <button onClick={() => toggle(c.id)} aria-expanded={open} aria-label={`${open ? "Collapse" : "Expand"} ${c.reference}`}
                className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded text-slate-500 hover:bg-slate-100">
                {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              </button>
            ) : <span className="w-5 shrink-0" />}
            <div className="min-w-0">
              <button type="button" onClick={() => openP.open(c.id)} className="text-left font-medium text-[var(--color-text)] hover:text-[#005B96] hover:underline">{c.title}</button>
              <div className="text-[12px] text-slate-500">{c.reference} · {TYPE_LABEL[c.contract_type] || c.contract_type}
                {children.length > 0 && ` · ${children.length} linked`}</div>
              {c.po_number && <div className="text-[12px] text-slate-500">PO {c.po_number}{c.po_date ? ` · ${fmtDay(c.po_date)}` : ""}</div>}
              {parent && <div className="text-[12px] text-[#005B96]">{RELATION_LABEL[c.relation] || "Addendum to"} {parent.reference}</div>}
            </div>
          </div>
        </td>
        <td className="px-4 py-2.5 text-slate-700">{party(c) || "—"}
          {c.kind !== "supplier" && c.sla_id && <div className="text-[12px] text-slate-500">SLA: {nameOf(o?.slas, c.sla_id) || c.sla_id}</div>}
        </td>
        <td className="px-4 py-2.5"><span className={`rounded-full px-2 py-0.5 text-xs font-medium ${KIND_CHIP[c.kind] || ""}`}>{KIND_LABEL[c.kind] || c.kind}</span></td>
        <td className="px-4 py-2.5 text-slate-600" title={(c.assets || []).map((a: any) => a.name).join(", ")}>
          {covers(c).length ? covers(c).map((x) => <div key={x}>{x}</div>)
            : <span className="text-slate-400" title="Link assets, a customer or a department in Edit so tickets pick this contract up">Not linked</span>}
          {c.hours_total && <div className="text-[12px] text-slate-500">{c.hours_total} h {(PERIOD_LABEL[c.hours_period] || "").toLowerCase()}</div>}
        </td>
        <td className="px-4 py-2.5 text-slate-600">
          {fmtDay(c.next_end_date)}
          {c.days_left !== null && c.days_left >= 0 && <div className="text-[12px] text-slate-500">{c.days_left} day{c.days_left === 1 ? "" : "s"}{c.auto_renew ? " · auto-renews" : ""}</div>}
        </td>
        <td className="px-4 py-2.5"><span className={`rounded-full px-2 py-0.5 text-xs font-medium ${st.cls}`}>{st.label}</span></td>
        <td className="px-4 py-2.5 text-right">
          <div className="flex justify-end gap-1">
            {c.kind !== "supplier" && <Btn variant="subtle" icon={<Clock size={14} />} aria-label={`Hours bank of ${c.reference}`} onClick={() => setHoursFor(c)}>Hours</Btn>}
          {canManage && <>
            <Btn variant="subtle" icon={<Pencil size={14} />} aria-label={`Edit ${c.reference}`} onClick={() => openP.open(c.id)}>Edit</Btn>
            <Btn variant="danger" icon={<Trash2 size={14} />} aria-label={`Delete ${c.reference}`} busy={del.pending === String(c.id)}
              onClick={() => del.run(String(c.id), c.reference, () => hdCall("delete", `/contracts/${c.id}`), reload)}>Delete</Btn>
          </>}
          </div>
        </td>
      </tr>
    );
    return [row, ...(open ? children.flatMap((k) => renderRow(k, depth + 1, seen)) : [])];
  };

  return (
    <div className="space-y-5 p-6">
      <PageHeader icon={FileSignature} title="Contracts"
        subtitle="Supplier contracts, customer SLAs and internal OLAs, with the assets they cover and any pre-paid hours bank"
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value)} maxLength={200} placeholder="Search contracts…" aria-label="Search contracts"
              className="w-56 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Filter by kind"
            className="h-8 rounded-lg border border-slate-200 bg-white px-2 text-sm">
            <option value="">All kinds</option>
            {Object.entries(KIND_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <RefreshBtn onClick={reload} loading={list.loading} />
          <ExportButtons name="contracts" rows={shown} cols={[["Contract number", (c) => c.reference], ["Title", (c) => c.title], ["Kind", (c) => KIND_LABEL[c.kind] || c.kind], ["Type", (c) => TYPE_LABEL[c.contract_type] || c.contract_type], ["Party", (c) => party(c)], ["Status", (c) => (STATUS[c.effective_status] || STATUS.active).label], ["Start", (c) => fmtDate(c.start_date, "")], ["End", (c) => fmtDate(c.end_date, "Open-ended")], ["Days left", (c) => c.days_left ?? ""], ["PO number", (c) => c.po_number], ["PO date", (c) => fmtDate(c.po_date, "")], ["Value", (c) => c.value], ["Currency", (c) => c.currency], ["Supplier support ID", (c) => c.support_reference], ["Assets", (c) => (c.assets || []).length], ["Parent", (c) => (c.parent_id ? byId.get(c.parent_id)?.reference : "")]]} />
          {canManage && <Btn variant="ghost" icon={<FileUp size={14} />} onClick={() => setImporting(true)}>Import</Btn>}
          {canManage && <NewBtn label="New contract" onClick={() => openP.open("new")} />}
        </>} />

      <HowThisWorks id="contracts-page">
        A contract covers a ticket when it lists the ticket&apos;s asset, its customer or its department (most specific
        wins), and only while it is Active or Expiring soon. A covering customer or internal contract with an SLA sets
        that ticket&apos;s SLA clock; supplier contracts are shown to the agent but never drive the clock. The owners you
        set get a bell and email as the end date crosses each notice window. Start with <b>New contract</b>, or{" "}
        <b>Import</b> a spreadsheet of existing ones; use <b>Hours</b> to add a pre-paid hours bank. Record the
        purchase order on the contract (PO number and date): search finds a contract by its PO number, and{" "}
        <b>CSV</b> / <b>Excel</b> download the contracts shown, PO included.
      </HowThisWorks>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {TILES.map((t) => {
          const n = tileCount(t.key);
          const on = status === t.key;
          return (
            <button key={t.label} onClick={() => setStatus(t.key)} aria-pressed={on}
              className={`rounded-xl border bg-white px-4 py-3 text-left transition hover:border-[#005B96]/40 ${on ? "border-[#005B96] ring-1 ring-[#005B96]/30" : "border-[#EEF1F5]"}`}>
              <div className="text-[12px] font-medium text-slate-500">{t.label}</div>
              <div className="mt-1 text-[22px] font-semibold tabular-nums text-[#0F172A]">{list.loading && !rows.length ? "…" : n.toLocaleString()}</div>
            </button>
          );
        })}
      </div>

      {!list.loading && rows.length > 0 && (
        <p className="m-0 text-[13px] text-[#334155]"><b className="text-[15px] font-semibold text-[#0F172A]">{shown.length.toLocaleString()}</b> {shown.length === 1 ? "contract" : "contracts"}
          {status ? ` · ${(STATUS[status] || STATUS.active).label}` : ""}{kind ? ` · ${KIND_LABEL[kind]}` : ""}{q.trim() ? " · search applied" : ""}</p>
      )}
      {list.error && <ErrorBanner msg={list.error} />}
      {list.loading ? <Loading what="contracts" /> : shown.length === 0 ? (
        <Empty icon={FileSignature} title={rows.length ? "No contracts match" : "No contracts yet"}
          hint={rows.length ? "Change the search or filters." : canManage ? "Add your first supplier contract or customer SLA with “New contract”, or use Import." : "Ask a Help Desk admin to add the first contract."} />
      ) : (
        <Table head={["Contract / PO", "Party", "Kind", "Covers", "Ends", "Status", ""]}>
          {(() => { const seen = new Set<number>(); return roots.flatMap((c) => renderRow(c, 0, seen)); })()}
        </Table>
      )}

      {editing !== undefined && (
        <ContractForm key={openP.id} open contract={editing ?? undefined} options={o} contracts={rows} canManage={canManage}
          onClose={openP.close} onSaved={() => { openP.close(); reload(); }} />
      )}
      {importing && <ContractImport onClose={() => setImporting(false)} onDone={reload} />}
      {hoursFor && <ContractHours contract={hoursFor} onClose={() => setHoursFor(null)} />}
    </div>
  );
}
