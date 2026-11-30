"use client";

/**
 * The ticket's one inline AI result area (owner #27): what the header AI menu's "Summarise the thread" and
 * "Draft a reply" (knowledge base first, owner #28) return. The draft is only shown: "Use in reply" puts it in the reply
 * composer for the agent to edit and send; nothing is ever sent from here.
 *   GET  /helpdesk/ai/kb-status
 *   POST /helpdesk/tickets/{name}/ai/summary
 *   POST /helpdesk/tickets/{name}/ai/reply-draft (+ /used to audit the accept)
 */
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { BookOpen, FileText, Sparkles, X } from "lucide-react";
import { useHd } from "../../_ui";
import { Btn, hdCall } from "../../_admin";
import { markdownToHtml } from "@/components/editor/content";
import { RichView } from "@/components/editor/RichView";

type Summary = { summary: string; needs: string; done: string; next_step: string };
type Draft = { reply: string; articles: { name: string; title: string; url?: string }[]; basis?: "knowledge base" | "ai" };

// owner F3: the AI writes Markdown (numbered steps, **bold**, `code`, ``` blocks); it goes into the composer as rich
// content through the same renderer the KB uses, so lists, bold and code survive and pick up the house email style
const toHtml = (text: string) => markdownToHtml(text);

/** `trigger`: the header's AI menu asks for a summary or a reply draft (rd-ticket); `at` makes each ask new. */
export function AgentAssist({ name, onUseReply, trigger, onTriggered, basis }: {
  name: string; onUseReply: (html: string) => void; trigger?: { kind: "summary" | "reply"; at: number } | null;
  /** owner F4: what the summary reads, e.g. "description + 3 replies + 2 internal notes" */
  basis?: string;
  onTriggered?: () => void; // the ask was handled: the page drops it so a remount never asks the AI again
}) {
  const status = useHd<{ ai: boolean; note: string }>("/helpdesk/ai/kb-status");
  const id = encodeURIComponent(name);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState<"summary" | "reply" | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const run = async (kind: "summary" | "reply") => {
    setBusy(kind); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${id}/ai/${kind === "summary" ? "summary" : "reply-draft"}`);
    setBusy(null);
    if (!r.ok) return setErr(r.error || "The AI could not answer. Try again.");
    if (kind === "summary") setSummary(r.data); else setDraft(r.data);
  };
  const box = useRef<HTMLDivElement>(null);
  const ai = status.data?.ai;
  useEffect(() => {
    if (!trigger || ai === undefined) return;
    onTriggered?.();
    if (ai) run(trigger.kind); else setErr(status.data?.note || "AI is not connected: an admin can connect a provider in Settings → AI.");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trigger?.at, ai]);

  // the result area appears with the ask: bring it into view then (it isn't rendered before)
  useEffect(() => { if (busy) box.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }); }, [busy]);
  if (status.error) return null;
  const use = async () => {
    if (!draft) return;
    onUseReply(toHtml(draft.reply));
    await hdCall("post", `/helpdesk/tickets/${id}/ai/reply-draft/used`, { articles: draft.articles.map((a) => Number(a.name)) });
    setDraft(null);
  };

  // owner #27: no standing bar; this is the inline result of the header AI menu, shown only while it has something
  if (!busy && !err && !summary && !draft) return null;
  const kb = !!draft && draft.basis !== "ai" && draft.articles.length > 0;
  return (
    <div ref={box} className="rounded-xl border border-[#005B96]/15 bg-[#F5F9FC]/60 p-4" aria-live="polite">
      <div className="mb-1 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400">
        <Sparkles size={13} /> AI on this ticket
        <button onClick={() => { setSummary(null); setDraft(null); setErr(null); }} title="Close" aria-label="Close the AI result"
          className="ml-auto text-slate-400 hover:text-slate-600"><X size={14} /></button>
      </div>
      {busy && <p className="m-0 text-[12px] text-slate-500">{busy === "summary" ? "Summarising the thread…" : "Searching the knowledge base, then drafting a reply…"}</p>}
      {err && <p className="m-0 text-[12px] text-rose-600">{err}</p>}
      {summary && (
        <div className="mt-1 rounded-lg bg-white p-3 text-[12.5px] leading-relaxed text-slate-700 shadow-[0_0_0_1px_#E2E5EC]">
          <div className="mb-1 inline-flex items-center gap-1.5 text-[11.5px] font-semibold text-slate-500"><FileText size={12} /> Summary</div>
          {basis && <p className="m-0 mb-1.5 text-[11.5px] text-slate-500">Based on: {basis} (knowledge base not used).</p>}
          <p className="m-0">{summary.summary}</p>
          <p className="m-0 mt-1.5"><span className="font-semibold">What they need:</span> {summary.needs}</p>
          <p className="m-0"><span className="font-semibold">What&apos;s been done:</span> {summary.done}</p>
          <p className="m-0"><span className="font-semibold">Suggested next step:</span> {summary.next_step}</p>
        </div>
      )}
      {draft && (
        <div className="mt-2 rounded-lg border border-sky-100 bg-white p-3">
          {/* owner #28: say where the draft comes from */}
          {kb ? (
            <div className="mb-1.5 flex flex-wrap items-center gap-1.5 text-[11.5px] font-semibold text-emerald-700">
              <BookOpen size={12} /> Based on KB:
              {draft.articles.map((a) => (
                <Link key={a.name} href={`/helpdesk/kb/${encodeURIComponent(a.name)}`} className="text-[var(--color-base)] hover:underline">{a.title}</Link>
              ))}
            </div>
          ) : (
            <div className="mb-1.5 text-[11.5px]">
              <span className="text-slate-500">No knowledge base article matches this ticket.</span>{" "}
              <span className="rounded-full bg-amber-50 px-1.5 py-px font-semibold text-amber-800">AI draft (no KB article found)</span>
            </div>
          )}
          <div className="text-[12.5px] leading-relaxed text-slate-700"><RichView value={toHtml(draft.reply)} /></div>
          <div className="mt-2 flex justify-end gap-2">
            <Btn onClick={() => setDraft(null)} title="Throw this draft away">Discard</Btn>
            <Btn variant="primary" onClick={use} title="Put it in the reply box for you to edit and send">Use in reply</Btn>
          </div>
        </div>
      )}
    </div>
  );
}
