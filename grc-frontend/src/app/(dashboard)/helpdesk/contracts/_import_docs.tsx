"use client";

// Contracts > Import > Signed documents: migrate an existing repository's files in one ZIP.
// Mapping by file name (= contract number) or a manifest CSV (reference, file, kind).
// "Check" runs the server's dry run (nothing saved); "Upload" attaches; each file gets a result.
import { useState } from "react";
import { Download, FileArchive, FileSpreadsheet } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, FormError, Note } from "../_admin";
import { HowThisWorks } from "../_how";

type FileResult = { file: string; reference?: string | null; kind?: string | null; status: string; reason?: string | null };
type BulkResult = {
  dry_run: boolean; mode: "manifest" | "filename"; attached: number; ready: number; no_contract: number;
  rejected: number; skipped: number; files: FileResult[];
};

const MAX_ZIP_MB = 200;
const STATUS: Record<string, { label: string; cls: string }> = {
  attached: { label: "Attached", cls: "text-emerald-700" },
  ready: { label: "Ready to attach", cls: "text-emerald-700" },
  no_contract: { label: "No matching contract", cls: "text-amber-700" },
  rejected: { label: "Rejected", cls: "text-rose-600" },
  skipped: { label: "Skipped", cls: "text-slate-500" },
};
const KIND: Record<string, string> = { contract: "Signed contract", addendum: "Addendum", other: "Other" };

const errOf = (e: any, fallback: string) => {
  const d = e?.response?.data?.detail;
  if (e?.response?.status === 413 && typeof d !== "string") return `The upload is too large (max ${MAX_ZIP_MB} MB). Split it into smaller ZIPs.`;
  return typeof d === "string" ? d : fallback;
};

async function downloadManifest() {
  const res = await apiClient.get("/contracts/import/documents/template", { responseType: "blob" });
  const url = window.URL.createObjectURL(res.data as Blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "contract-documents-manifest.csv";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.URL.revokeObjectURL(url);
}

export function DocumentBulkUpload({ onDone }: { onDone: () => void }) {
  const [zip, setZip] = useState<File | null>(null);
  const [manifest, setManifest] = useState<File | null>(null);
  const [res, setRes] = useState<BulkResult | null>(null);
  const [busy, setBusy] = useState<"check" | "upload" | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const pickZip = (f: File) => {
    setRes(null); setErr(null);
    if (!f.name.toLowerCase().endsWith(".zip")) return setErr("Choose a .zip file of the signed documents.");
    if (f.size > MAX_ZIP_MB * 1024 * 1024) return setErr(`That ZIP is larger than ${MAX_ZIP_MB} MB. Split it into smaller ZIPs.`);
    setZip(f);
  };
  const pickManifest = (f: File) => {
    setRes(null); setErr(null);
    if (!f.name.toLowerCase().endsWith(".csv")) return setErr("The manifest must be a .csv file.");
    if (f.size > 1024 * 1024) return setErr("The manifest is larger than 1 MB.");
    setManifest(f);
  };

  const send = async (dry: boolean) => {
    if (!zip) return setErr("Choose a ZIP first.");
    setBusy(dry ? "check" : "upload"); setErr(null);
    const form = new FormData();
    form.append("file", zip);
    if (manifest) form.append("manifest", manifest);
    form.append("dry_run", dry ? "true" : "false");
    try {
      const r = await apiClient.post("/contracts/import/documents", form, { headers: { "Content-Type": "multipart/form-data" } });
      setRes(r.data);
      if (!dry && r.data.attached > 0) onDone();
    } catch (e) { setErr(errOf(e, dry ? "Couldn't check that ZIP." : "The upload failed; nothing was attached.")); }
    setBusy(null);
  };

  const toAttach = res ? (res.dry_run ? res.ready : res.attached) : 0;
  return (
    <div className="space-y-4">
      <HowThisWorks id="hd-contract-docs-bulk">
        Put the signed documents in one <b>.zip</b>. Either name each file after its contract number
        (<code>MSA-2024-001.pdf</code> goes to contract MSA-2024-001 as its signed contract), or add a manifest CSV with
        the columns <b>reference</b>, <b>file</b> (the file&apos;s name or path inside the ZIP) and <b>kind</b>
        (contract, addendum or other). Add the manifest below or put it in the ZIP as <code>manifest.csv</code>. Import the
        contract records first, then press <b>Check</b>: it shows what will happen to every file without saving anything.
        <b> Upload</b> attaches each matching file as a new document version; files with no matching contract or of a type
        that isn&apos;t allowed are listed and left out. Allowed: PDF, Word, Excel, CSV, text and images, up to 10 MB a
        file, {MAX_ZIP_MB} MB and 500 files per ZIP.
      </HowThisWorks>
      <div className="flex flex-wrap items-center gap-3">
        <label className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
          <FileArchive size={14} /> {zip ? zip.name : "Choose .zip of documents"}
          <input type="file" accept=".zip,application/zip" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f) pickZip(f); e.target.value = ""; }} />
        </label>
        <label className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
          <FileSpreadsheet size={14} /> {manifest ? manifest.name : "Manifest .csv (optional)"}
          <input type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f) pickManifest(f); e.target.value = ""; }} />
        </label>
        {manifest && <Btn variant="subtle" onClick={() => { setManifest(null); setRes(null); }}>Remove manifest</Btn>}
        <Btn variant="subtle" icon={<Download size={14} />} onClick={() => downloadManifest().catch(() => setErr("Couldn't download the manifest template."))}>Download manifest template</Btn>
      </div>
      <div className="flex items-center gap-2">
        <Btn variant="ghost" busy={busy === "check"} disabled={!zip || !!busy} onClick={() => send(true)}>Check</Btn>
        <Btn variant="primary" busy={busy === "upload"} disabled={!zip || !!busy || (!!res && res.dry_run && res.ready === 0)} onClick={() => send(false)}>Upload</Btn>
      </div>
      <FormError msg={err} />

      {res && (
        <div>
          <Note>
            {res.dry_run ? `Check only, nothing saved: ${toAttach} file${toAttach === 1 ? "" : "s"} will be attached` : `${toAttach} file${toAttach === 1 ? "" : "s"} attached`}
            {res.no_contract ? `, ${res.no_contract} with no matching contract` : ""}{res.rejected ? `, ${res.rejected} rejected` : ""}
            {res.skipped ? `, ${res.skipped} not in the manifest` : ""}. Matched by {res.mode === "manifest" ? "the manifest" : "file name"}.
          </Note>
          <div className="mt-3 max-h-[45vh] overflow-y-auto rounded-xl border border-slate-200 bg-white">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-slate-50 text-left text-[12px] text-slate-500">
                <tr><th className="px-3 py-2">File</th><th className="px-3 py-2">Contract</th><th className="px-3 py-2">Kind</th><th className="px-3 py-2">Result</th></tr>
              </thead>
              <tbody>
                {res.files.map((f, i) => {
                  const st = STATUS[f.status] || { label: f.status, cls: "" };
                  return (
                    <tr key={`${f.file}-${i}`} className="border-t border-slate-100">
                      <td className="max-w-[260px] truncate px-3 py-1.5" title={f.file}>{f.file}</td>
                      <td className="px-3 py-1.5 text-slate-600">{f.reference || "—"}</td>
                      <td className="px-3 py-1.5 text-slate-600">{f.kind ? KIND[f.kind] || f.kind : "—"}</td>
                      <td className={`px-3 py-1.5 ${st.cls}`}>{st.label}{f.reason ? `: ${f.reason}` : ""}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
