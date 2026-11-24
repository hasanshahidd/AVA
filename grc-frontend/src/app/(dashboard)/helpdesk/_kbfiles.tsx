"use client";

// Knowledge-base article attachments: the download chips shown on the agent and
// portal article views and in the editor. Same chip look + download flow as
// ticket attachments; the backend gates each download on the article (a portal
// user only ever gets a Published article's files). Private file: not a route.
import { useState } from "react";
import { Download, Paperclip, X } from "lucide-react";
import { apiClient } from "@/lib/api";

export type KbFile = { id: number; filename?: string; size_bytes?: number | null };

// Mirrors the backend allowlist + 10 MB cap (attachments.py) for early feedback.
export const KB_FILE_ACCEPT = ".pdf,.png,.jpg,.jpeg,.txt,.csv,.docx,.xlsx";
export const KB_FILE_MAX_BYTES = 10 * 1024 * 1024;

export async function uploadKbFile(articleId: string, file: File): Promise<{ ok: boolean; file?: KbFile; error?: string }> {
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await apiClient.post(`/helpdesk/articles/${encodeURIComponent(articleId)}/attachments`, form,
      { headers: { "Content-Type": "multipart/form-data" } });
    return { ok: true, file: res.data?.attachment };
  } catch (e: any) {
    const msg = e?.response?.data?.detail;
    return { ok: false, error: typeof msg === "string" ? msg : `Couldn't attach ${file.name}.` };
  }
}

async function download(att: KbFile): Promise<boolean> {
  try {
    const res = await apiClient.get(`/helpdesk/attachments/${att.id}/download`, { responseType: "blob" });
    const url = window.URL.createObjectURL(res.data as Blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = att.filename || `attachment-${att.id}`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
    return true;
  } catch {
    return false;
  }
}

/** Download chips; pass `onRemove` (editor) to show a remove button per file. */
export function KbFileChips({ files, onRemove, onError }: {
  files: KbFile[]; onRemove?: (f: KbFile) => void; onError?: (msg: string) => void;
}) {
  if (!files.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {files.map((a) => (
        <span key={a.id} className="inline-flex max-w-[18rem] items-center rounded-md border border-slate-200 bg-slate-50 text-xs text-slate-600">
          <button type="button" title={`Download ${a.filename}`}
            onClick={async () => { if (!(await download(a))) onError?.("Couldn't download that attachment."); }}
            className="inline-flex min-w-0 items-center gap-1.5 rounded-md px-2 py-1 hover:bg-slate-100">
            <Paperclip size={12} className="shrink-0" />
            <span className="truncate">{a.filename}</span>
            {typeof a.size_bytes === "number" && <span className="shrink-0 text-slate-400">{Math.max(1, Math.round(a.size_bytes / 1024))} KB</span>}
            <Download size={12} className="shrink-0 text-slate-400" />
          </button>
          {onRemove && (
            <button type="button" onClick={() => onRemove(a)} title={`Remove ${a.filename}`} aria-label={`Remove ${a.filename}`}
              className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-slate-400 hover:bg-rose-50 hover:text-rose-600">
              <X size={12} />
            </button>
          )}
        </span>
      ))}
    </div>
  );
}

/** Read-only "Attachments" block for the article views. */
export function KbAttachments({ files }: { files?: KbFile[] | null }) {
  const [note, setNote] = useState<string | null>(null);
  if (!files?.length) return null;
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-400">Attachments</div>
      <KbFileChips files={files} onError={setNote} />
      {note && <div className="mt-2 text-xs text-rose-600">{note}</div>}
    </div>
  );
}
