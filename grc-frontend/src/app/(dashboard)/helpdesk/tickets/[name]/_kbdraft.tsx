"use client";

/**
 * "Create KB article" on a resolved ticket. The server drafts an article from the
 * ticket (subject, symptom/description, resolution notes) and links it to the
 * ticket (POST /helpdesk/tickets/{name}/kb-draft). KB authors land in the KB
 * editor on that draft to polish and publish it; other agents get a link — the
 * article stays Draft until a KB author publishes it.
 */
import { useState } from "react";
import { useRouter } from "next/navigation";
import { BookPlus } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { hdCall } from "../../_admin";

/** The draft-an-article action, shared by the AI menu (rd-ticket). `ready`: the ticket is resolved. */
export function useCreateKbArticle(t: any, onDone: (msg: string) => void) {
  const router = useRouter();
  const canAuthor = usePermissions().hasPermission("helpdesk:kb:author");
  const [busy, setBusy] = useState(false);
  const ready = t.status_category === "Resolved" || /resolved|closed/i.test(t.status || "");
  const create = async () => {
    setBusy(true);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(t.name)}/kb-draft`);
    setBusy(false);
    const id = r.data?.article;
    if (!r.ok || !id) return onDone(r.error || "Couldn't create the KB draft.");
    if (canAuthor) return router.push(`/helpdesk/kb?edit=${encodeURIComponent(id)}`);
    onDone(r.data?.existing ? `This ticket already has draft KB article #${id} under Knowledge. A KB author reviews and publishes it.`
      : `Draft KB article #${id} created and linked under Knowledge. A KB author reviews and publishes it.`);
  };
  return { ready, busy, create };
}

export function CreateKbArticle({ t, onDone }: { t: any; onDone: (msg: string) => void }) {
  const { ready, busy, create } = useCreateKbArticle(t, onDone);
  if (!ready) return null;
  return (
    <button onClick={create} disabled={busy}
      title="Turn this ticket's symptom and resolution into a draft knowledge-base article"
      className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[13px] text-slate-600 hover:bg-slate-50 disabled:opacity-50">
      <BookPlus size={14} /> {busy ? "Drafting…" : "Create KB article"}
    </button>
  );
}
