"use client";

import { useMemo, useState } from "react";
import { MessageSquareText, Pencil, Search, Wand2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { PageHeader, RefreshBtn, Empty, ErrorBanner, Loading, useHd } from "../_ui";
import { NewBtn, hdCall } from "../_admin";
import { ConfirmDelete } from "../_crud";
import { MacroForm } from "./_macro_form";
import { HowThisWorks } from "../_how";

// Canned responses and macros are ONE store (saved replies): a reply with actions is a
// macro. Writes are gated on helpdesk:kb:author.
const strip = (h: string) => h.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();

export default function CannedResponsesPage() {
  const { data, loading, error, reload } = useHd<any>("/helpdesk/canned-responses");
  const [q, setQ] = useState("");
  const [editing, setEditing] = useState<any | null | undefined>(undefined); // undefined = closed, null = new
  const canWrite = usePermissions().hasPermission("helpdesk:kb:author");
  const items: any[] = Array.isArray(data?.responses) ? data.responses : [];
  const rows = useMemo(() => {
    const s = q.toLowerCase();
    return items.filter((r) => !s || [r.title, r.message].some((v) => String(v || "").toLowerCase().includes(s)));
  }, [items, q]);

  return (
    <div className="space-y-5 p-6">
      <PageHeader icon={MessageSquareText} title="Saved replies & macros" subtitle={`${items.length} saved repl${items.length === 1 ? "y" : "ies"} · inserted from the reply box on a ticket`}
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search replies…"
              className="w-60 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          <RefreshBtn onClick={reload} loading={loading} />
          {canWrite && <NewBtn label="New reply / macro" onClick={() => setEditing(null)} />}
        </>} />
      {/* owner 30 Nov: say what each one is and where it is used */}
      <HowThisWorks>
        A <b>saved reply</b> is reusable text: on a ticket, open Reply and pick it from <b>Insert saved reply</b>; it goes into
        the reply box for you to edit before sending. A <b>macro</b> is a saved reply plus actions: one click (Macro, in the
        reply box) sends the reply and sets the status, priority, team or assignee it lists, so a routine step is done in one
        go. Both live here; anyone can use them, and people with knowledge-author rights can add or change them.
      </HowThisWorks>
      <div className="rounded-xl border border-[#E2E5EC] bg-white px-4 py-3 text-[12.5px] text-[#475569]">
        <div className="mb-1 font-semibold text-[#0F172A]">How this works</div>
        A <b>canned response</b> is reply text agents insert from the ticket composer (“Insert canned reply”).
        Add <b>actions</b> and it becomes a <b>macro</b>: on a ticket, <b>Apply macro</b> previews the reply filled in for that
        ticket, sends it, then sets status / priority / team / assignee, adds or removes tags, and leaves an internal note.
        Actions whose target was later disabled or deleted are skipped, never half-applied.
        {!canWrite && <> You can use these; creating and editing needs the KB author permission.</>}
      </div>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="saved replies" /> : rows.length === 0 ? (
        <Empty icon={MessageSquareText} title={q ? "No replies match" : "No canned responses or macros yet"}
          hint={q ? "Try a different search." : canWrite ? "Use “New reply / macro” to add your first one." : "Ask a KB author to add the first one."} />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {rows.map((r) => {
            const preview = strip(String(r.message || ""));
            const acts: any[] = r.actions || [];
            return (
              <div key={r.name} className="flex flex-col rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="font-semibold text-[var(--color-text)]">{r.title || r.name}</h3>
                {preview ? <p className="mt-1 line-clamp-3 text-sm text-slate-500">{preview}</p>
                  : <p className="mt-1 text-sm italic text-slate-400">No reply text — actions only.</p>}
                {acts.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1">
                    {acts.map((a, i) => (
                      <span key={i} className="rounded bg-[#005B96]/5 px-1.5 py-0.5 text-[11px] text-[#005B96]">
                        {a.action_type}{a.value && a.action_type !== "Add Comment" ? `: ${a.value}` : ""}
                      </span>
                    ))}
                  </div>
                )}
                <div className="mt-auto flex items-center gap-2 pt-4 text-xs text-slate-500">
                  {acts.length > 0
                    ? <span className="inline-flex items-center gap-1 font-medium text-[#005B96]"><Wand2 size={13} /> Macro · {acts.length} action{acts.length === 1 ? "" : "s"}</span>
                    : <span>Canned response</span>}
                  {canWrite && (
                    <span className="ml-auto flex items-center gap-2">
                      <button onClick={() => setEditing(r)} aria-label={`Edit ${r.title}`} className="text-slate-300 hover:text-[#005B96]"><Pencil size={15} /></button>
                      <ConfirmDelete label={r.title} run={() => hdCall("delete", `/helpdesk/saved-replies/${encodeURIComponent(r.name)}`)} onDone={reload} />
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {editing !== undefined && (
        <MacroForm row={editing} onClose={() => setEditing(undefined)} onSaved={() => { setEditing(undefined); reload(); }} />
      )}
    </div>
  );
}
