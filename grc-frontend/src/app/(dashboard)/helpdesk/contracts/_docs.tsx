"use client";

// Contract document repository (Help Desk > Contracts > edit). Signed contract, addenda and
// other papers, versioned per contract and type. Backend: /contracts/{id}/documents
// (contracts/documents.py) — the same file allowlist and 10 MB cap as ticket attachments.
import { useRef, useState } from "react";
import { Download, FileText, Trash2, Upload } from "lucide-react";
import { apiClient } from "@/lib/api";
import { useHd } from "../_ui";
import { Btn, FormError, Select, hdCall, useConfirmDelete } from "../_admin";
import { fmtDate } from "../_dates";

type Doc = { id: number; doc_type: string; version: number; filename: string; size_bytes?: number | null; uploaded_by?: string | null; created_at?: string | null };
const TYPE_LABEL: Record<string, string> = { contract: "Signed contract", addendum: "Addendum", other: "Other" };

async function download(d: Doc): Promise<boolean> {
  try {
    const res = await apiClient.get(`/contracts/documents/${d.id}/download`, { responseType: "blob" });
    const url = window.URL.createObjectURL(res.data as Blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = d.filename || `document-${d.id}`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
    return true;
  } catch {
    return false;
  }
}

export function ContractDocuments({ contractId, canManage }: { contractId: number; canManage: boolean }) {
  const { data, loading, reload } = useHd<{ documents: Doc[]; allowed: string[]; max_mb: number }>(`/contracts/${contractId}/documents`);
  const [docType, setDocType] = useState("contract");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const del = useConfirmDelete();
  const docs = data?.documents || [];

  const upload = async (file: File) => {
    setBusy(true); setErr(null);
    const form = new FormData();
    form.append("file", file);
    form.append("doc_type", docType);
    try {
      await apiClient.post(`/contracts/${contractId}/documents`, form, { headers: { "Content-Type": "multipart/form-data" } });
      reload();
    } catch (e: any) {
      const msg = e?.response?.data?.detail;
      setErr(typeof msg === "string" ? msg : `Couldn't upload ${file.name}.`);
    }
    setBusy(false);
    if (input.current) input.current.value = "";
  };

  return (
    <div className="rounded-lg border border-[#E2E5EC]">
      {canManage && (
        <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] p-2">
          <div className="w-44"><Select value={docType} onChange={(e) => setDocType(e.target.value)} aria-label="Document type">
            {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </Select></div>
          <input ref={input} type="file" className="hidden" accept={(data?.allowed || []).join(",")}
            onChange={(e) => { const f = e.target.files?.[0]; if (f) upload(f); }} />
          <Btn variant="ghost" icon={<Upload size={14} />} busy={busy} onClick={() => input.current?.click()}>Upload</Btn>
          <span className="text-[12px] text-slate-400">{(data?.allowed || []).join(" ")} · max {data?.max_mb ?? 10} MB · a new upload of the same type becomes the next version</span>
        </div>
      )}
      <div className="p-1">
        {loading ? <p className="px-3 py-3 text-[12.5px] text-slate-400">Loading documents…</p>
          : docs.length === 0 ? <p className="px-3 py-3 text-[12.5px] text-slate-400">No documents yet.{canManage ? " Choose a type and Upload the signed contract." : ""}</p>
          : docs.map((d) => (
            <div key={d.id} className="flex items-center gap-2 rounded-md px-2 py-1.5 text-[13px] hover:bg-[#F6F7FB]">
              <FileText size={14} className="shrink-0 text-slate-400" />
              <span className="min-w-0 flex-1 truncate font-medium text-[#0F172A]">{d.filename}</span>
              <span className="text-[12px] text-slate-500">{TYPE_LABEL[d.doc_type] || d.doc_type} v{d.version}</span>
              <span className="hidden text-[12px] text-slate-400 sm:inline">{d.uploaded_by} · {fmtDate(d.created_at)}</span>
              <button type="button" aria-label={`Download ${d.filename}`} onClick={async () => { if (!(await download(d))) setErr("Couldn't download that document."); }}
                className="grid h-7 w-7 place-items-center rounded-lg text-[#005B96] hover:bg-[#005B96]/5"><Download size={14} /></button>
              {canManage && (
                <button type="button" aria-label={`Delete ${d.filename}`} disabled={del.pending === String(d.id)}
                  onClick={() => del.run(String(d.id), `${d.filename} v${d.version}`, () => hdCall("delete", `/contracts/${contractId}/documents/${d.id}`), reload)}
                  className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
              )}
            </div>
          ))}
      </div>
      {err && <div className="px-2 pb-2"><FormError msg={err} /></div>}
    </div>
  );
}
