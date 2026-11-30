"use client";

// Ticket reply / internal-note composer: the shared Word-style RichEditor with the
// ribbon collapsed to its tab row (click a tab to open it). Produces HTML.
// Pictures go up as ticket attachments when `ticket` is given.
import { apiClient } from "@/lib/api";
import { RichEditor } from "@/components/editor/RichEditor";

export { isEmptyHtml } from "@/components/editor/content";

/** Upload a picture as a ticket attachment and return its (cookie-authenticated) URL. */
export function ticketImageUploader(ticket: string) {
  return async (file: File): Promise<string> => {
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await apiClient.post(`/helpdesk/tickets/${encodeURIComponent(ticket)}/attachments`, form,
        { headers: { "Content-Type": "multipart/form-data" } });
      const id = res.data?.attachment?.id;
      if (!id) throw new Error("the server didn't return the file");
      return `/api/helpdesk/attachments/${id}/download`;
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      throw new Error(typeof d === "string" ? d : e?.message || "upload failed");
    }
  };
}

export function RichComposer({ value, onChange, ticket, placeholder }: {
  value: string; onChange: (html: string) => void; ticket?: string; placeholder?: string;
}) {
  return (
    <RichEditor value={value} onChange={onChange} compact minHeight={110} placeholder={placeholder || "Write your message…"}
      uploadImage={ticket ? ticketImageUploader(ticket) : undefined} />
  );
}
