"use client";

// Evidence (screenshots / files) picked while RAISING a ticket. Files are held
// client-side and uploaded right after the ticket is created, through the same
// ticket-attachment endpoint the ticket page uses (allowlist + 10 MB enforced
// server-side; mirrored here for early feedback). Private file: not a route.
import { useRef, useState } from "react";
import { ImagePlus, Paperclip, X } from "lucide-react";
import { apiClient } from "@/lib/api";
import { KB_FILE_ACCEPT, KB_FILE_MAX_BYTES } from "./_kbfiles";

const ALLOWED_EXTS = KB_FILE_ACCEPT.split(",");

function fileProblem(f: File): string | null {
  const ext = `.${(f.name.split(".").pop() || "").toLowerCase()}`;
  if (!ALLOWED_EXTS.includes(ext)) return `${f.name}: file type not allowed`;
  if (f.size > KB_FILE_MAX_BYTES) return `${f.name}: larger than 10 MB`;
  if (!f.size) return `${f.name}: file is empty`;
  return null;
}

// Clipboard screenshots all arrive as "image.png"; give PNG/JPEG ones a distinct name. Anything
// else pasted (a copied PDF, a webp) keeps its real name so validation judges it honestly.
const SCREENSHOT_EXT: Record<string, string> = { "image/png": "png", "image/jpeg": "jpg" };
function namePasted(f: File, i: number): File {
  const ext = SCREENSHOT_EXT[f.type];
  if (!ext) return f;
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  return new File([f], `screenshot-${stamp}${i ? `-${i + 1}` : ""}.${ext}`, { type: f.type });
}

export function EvidencePicker({ files, onChange, disabled }: {
  files: File[];
  onChange: (next: File[]) => void;
  disabled?: boolean;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [note, setNote] = useState<string | null>(null);

  const add = (incoming: File[]) => {
    const problems = incoming.map(fileProblem).filter((p): p is string => !!p);
    setNote(problems.length ? `${problems.join(" · ")}. Allowed: ${KB_FILE_ACCEPT}` : null);
    onChange([...files, ...incoming.filter((f) => !fileProblem(f))]);
  };

  return (
    <div className="flex flex-col gap-2">
      {/* Paste target: click (or Tab) focuses it so Ctrl+V lands here; the chooser is its own button. */}
      <div
        tabIndex={disabled ? -1 : 0}
        aria-label="Paste a screenshot here with Ctrl+V"
        onClick={(e) => e.currentTarget.focus()}
        onPaste={(e) => {
          const pasted = Array.from(e.clipboardData.files);
          if (disabled || !pasted.length) return;
          e.preventDefault();
          add(pasted.map(namePasted));
        }}
        className={`flex items-center gap-3 rounded-lg border border-dashed border-[#CBD5E1] bg-[#F8FAFC] px-4 py-3 text-left outline-none transition-colors hover:border-[#005B96] focus:border-[#005B96] focus:bg-[#F0F8FD] focus:ring-2 focus:ring-[#005B96]/20 ${disabled ? "pointer-events-none opacity-60" : ""}`}
      >
        <ImagePlus size={18} className="shrink-0 text-[#005B96]" />
        <span className="min-w-0 flex-1 text-[12.5px] text-[#475569]">
          Click here, then paste a screenshot (Ctrl+V)
          <span className="block text-[11.5px] text-[#94A3B8]">PNG, JPG, PDF, TXT, CSV, DOCX, XLSX · up to 10 MB each</span>
        </span>
        <button type="button" disabled={disabled} onClick={(e) => { e.stopPropagation(); inputRef.current?.click(); }}
          className="shrink-0 rounded-md border border-[#CBD5E1] bg-white px-2.5 py-1 text-[12px] font-medium text-[#0F172A] hover:border-[#005B96] hover:text-[#005B96]">
          Browse files
        </button>
      </div>
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={KB_FILE_ACCEPT}
        className="hidden"
        onChange={(e) => { add(Array.from(e.target.files || [])); e.target.value = ""; }}
      />
      {files.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {files.map((f, i) => (
            <span key={`${f.name}-${i}`} className="inline-flex max-w-[18rem] items-center rounded-md border border-slate-200 bg-slate-50 text-xs text-slate-600">
              <span className="inline-flex min-w-0 items-center gap-1.5 px-2 py-1">
                <Paperclip size={12} className="shrink-0" />
                <span className="truncate" title={f.name}>{f.name}</span>
                <span className="shrink-0 text-slate-400">{Math.max(1, Math.round(f.size / 1024))} KB</span>
              </span>
              <button type="button" disabled={disabled} onClick={() => onChange(files.filter((_, j) => j !== i))}
                title={`Remove ${f.name}`} aria-label={`Remove ${f.name}`}
                className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-slate-400 hover:bg-rose-50 hover:text-rose-600">
                <X size={12} />
              </button>
            </span>
          ))}
        </div>
      )}
      {note && <div className="text-xs text-rose-600">{note}</div>}
    </div>
  );
}

export type EvidenceFailure = { file: string; error: string };

/** Upload each file to the just-created ticket; returns the ones that failed. */
export async function uploadTicketEvidence(ticketName: string, files: File[]): Promise<EvidenceFailure[]> {
  const failed: EvidenceFailure[] = [];
  for (const f of files) {
    const form = new FormData();
    form.append("file", f);
    try {
      await apiClient.post(`/helpdesk/tickets/${encodeURIComponent(ticketName)}/attachments`, form,
        { headers: { "Content-Type": "multipart/form-data" } });
    } catch (e: any) {
      const detail = e?.response?.data?.detail;
      failed.push({ file: f.name, error: typeof detail === "string" ? detail : "upload failed" });
    }
  }
  return failed;
}

export function evidenceFailureText(ticketName: string, failed: EvidenceFailure[]): string {
  const names = failed.map((x) => x.file).join(", ");
  return `#${ticketName} was created, but ${names} couldn't be attached (${failed[0].error}). Open it to add ${failed.length > 1 ? "them" : "it"} again.`;
}
