"use client";

// Bulk contract import / repository migration (Help Desk > Contracts > Import).
// 1 choose a CSV/XLSX (template downloadable) -> 2 map columns (auto-suggested) ->
// 3 preview: every row validated by the server in a rolled-back run -> 4 import (all-or-nothing).
// A parent_reference column links addenda/renewals to their master, in the file or already saved.
import { useState } from "react";
import { Download, FileUp } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, Field, FormError, Modal, Note, Select } from "../_admin";
import { DocumentBulkUpload } from "./_import_docs";

type Analysis = {
  columns: string[]; row_count: number; suggested_mapping: Record<string, string | null>;
  fields: { key: string; label: string; required: boolean }[];
};
type RowResult = { row: number; reference?: string; title?: string; parent_reference?: string; ok: boolean; error?: string | null };
type RunResult = { total: number; valid: number; errors: number; committed: boolean; created: number; rows: RowResult[] };

const errOf = (e: any, fallback: string) => {
  const d = e?.response?.data?.detail;
  return typeof d === "string" ? d : fallback;
};

async function downloadTemplate() {
  const res = await apiClient.get("/contracts/import/template", { responseType: "blob" });
  const url = window.URL.createObjectURL(res.data as Blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "contracts-import-template.csv";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.URL.revokeObjectURL(url);
}

export function ContractImport({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [an, setAn] = useState<Analysis | null>(null);
  const [map, setMap] = useState<Record<string, string>>({});
  const [res, setRes] = useState<RunResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [mode, setMode] = useState<"records" | "documents">("records");
  const docs = mode === "documents";

  const analyze = async (f: File) => {
    setFile(f); setAn(null); setRes(null); setErr(null); setBusy(true);
    const form = new FormData();
    form.append("file", f);
    try {
      const r = await apiClient.post("/contracts/import/analyze", form, { headers: { "Content-Type": "multipart/form-data" } });
      setAn(r.data);
      setMap(Object.fromEntries(Object.entries(r.data.suggested_mapping as Record<string, string | null>).map(([k, v]) => [k, v || ""])));
    } catch (e) { setErr(errOf(e, "Couldn't read that file.")); }
    setBusy(false);
  };

  const run = async (commit: boolean) => {
    if (!file) return;
    setErr(null); setBusy(true);
    const form = new FormData();
    form.append("file", file);
    form.append("mapping", JSON.stringify(Object.fromEntries(Object.entries(map).filter(([, v]) => v))));
    try {
      const r = await apiClient.post(`/contracts/import/${commit ? "commit" : "preview"}`, form, { headers: { "Content-Type": "multipart/form-data" } });
      setRes(r.data);
      if (r.data.committed) onDone();
    } catch (e) { setErr(errOf(e, "Import failed.")); }
    setBusy(false);
  };

  const remap = (col: string, field: string) => { setMap((m) => ({ ...m, [col]: field })); setRes(null); };

  return (
    <Modal open onClose={() => !busy && onClose()} wide fullscreen title="Import contracts"
      subtitle="Migrate an existing contract repository: the records from Excel or CSV, then the signed documents as a ZIP."
      footer={<>
        <Btn variant="ghost" onClick={onClose} disabled={busy}>{res?.committed || docs ? "Close" : "Cancel"}</Btn>
        {!docs && an && !res?.committed && <Btn variant="ghost" busy={busy} onClick={() => run(false)}>Preview</Btn>}
        {!docs && res && !res.committed && <Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy}
          disabled={res.errors > 0} onClick={() => run(true)}>Import {res.total} contract{res.total === 1 ? "" : "s"}</Btn>}
      </>}>
      <div role="tablist" aria-label="What to import" className="mb-4 inline-flex rounded-[9px] border border-[#E2E5EC] bg-[#F6F7FB] p-0.5">
        {([["records", "Contract records (CSV / XLSX)"], ["documents", "Signed documents (ZIP)"]] as const).map(([k, label]) => (
          <button key={k} type="button" role="tab" aria-selected={mode === k} disabled={busy}
            onClick={() => setMode(k)}
            className={`h-7 rounded-[7px] px-3 text-[12.5px] font-semibold ${mode === k ? "bg-white text-[#0F172A] shadow-sm" : "text-slate-500 hover:text-[#334155]"}`}>
            {label}
          </button>
        ))}
      </div>
      {docs ? <DocumentBulkUpload onDone={onDone} /> : <>
      <div className="flex flex-wrap items-center gap-3">
        <label className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
          <FileUp size={14} /> {file ? file.name : "Choose .csv or .xlsx"}
          <input type="file" accept=".csv,.xlsx" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f) analyze(f); e.target.value = ""; }} />
        </label>
        <Btn variant="subtle" icon={<Download size={14} />} onClick={() => downloadTemplate().catch(() => setErr("Couldn't download the template."))}>Download template</Btn>
        {an && <span className="text-[12.5px] text-slate-500">{an.row_count} data row{an.row_count === 1 ? "" : "s"}</span>}
      </div>
      <div className="mt-3"><FormError msg={err} /></div>

      {an && (
        <div className="mt-4">
          <Field label="Column mapping" hint="Suggested from your headers; change any column, or leave it unmapped to skip it.">
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {an.columns.map((col) => (
                <div key={col} className="flex items-center gap-2 rounded-lg border border-[#EEF1F5] px-2 py-1.5">
                  <span className="w-36 shrink-0 truncate text-[13px] font-medium" title={col}>{col}</span>
                  <Select aria-label={`Map column ${col}`} value={map[col] || ""} onChange={(e) => remap(col, e.target.value)}>
                    <option value="">Skip</option>
                    {an.fields.map((fd) => <option key={fd.key} value={fd.key}>{fd.label}{fd.required ? " *" : ""}</option>)}
                  </Select>
                </div>
              ))}
            </div>
          </Field>
        </div>
      )}

      {res && (
        <div className="mt-5">
          {res.committed
            ? <Note>Imported {res.created} contract{res.created === 1 ? "" : "s"}.</Note>
            : <Note>{res.valid} of {res.total} rows are valid{res.errors ? `; fix the ${res.errors} row${res.errors === 1 ? "" : "s"} below and choose the file again (nothing is imported until every row passes)` : ". Nothing is saved yet"}.</Note>}
          <div className="mt-3 max-h-[45vh] overflow-y-auto rounded-xl border border-slate-200 bg-white">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-slate-50 text-left text-[12px] text-slate-500">
                <tr><th className="px-3 py-2">Row</th><th className="px-3 py-2">Contract</th><th className="px-3 py-2">Parent</th><th className="px-3 py-2">Result</th></tr>
              </thead>
              <tbody>
                {res.rows.map((r) => (
                  <tr key={r.row} className="border-t border-slate-100">
                    <td className="px-3 py-1.5 text-slate-500">{r.row}</td>
                    <td className="px-3 py-1.5"><span className="font-medium">{r.reference || "—"}</span> <span className="text-slate-500">{r.title}</span></td>
                    <td className="px-3 py-1.5 text-slate-600">{r.parent_reference || "—"}</td>
                    <td className={`px-3 py-1.5 ${r.ok ? "text-emerald-700" : "text-rose-600"}`}>{r.ok ? "OK" : r.error}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      </>}
    </Modal>
  );
}
