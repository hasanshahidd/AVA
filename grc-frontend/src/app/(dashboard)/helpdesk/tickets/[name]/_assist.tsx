"use client";

/**
 * AI assist on the ticket page (ai-kb): "Summarise thread" and "Draft reply from
 * knowledge". The draft is only shown: "Use in reply" puts it in the reply
 * composer for the agent to edit and send; nothing is ever sent from here.
 *   GET  /helpdesk/ai/kb-status
 *   POST /helpdesk/tickets/{name}/ai/summary
 *   POST /helpdesk/tickets/{name}/ai/reply-draft (+ /used to audit the accept)
 */
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { BookOpen, FileText, MessageSquareText, Sparkles, X } from "lucide-react";
import { useHd } from "../../_ui";
import { Btn, hdCall } from "../../_admin";

type Summary = { summary: string; needs: string; done: string; next_step: string };
type Draft = { reply: string; articles: { name: string; title: string; url?: string }[] };

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
// plain text -> composer HTML: blank lines split paragraphs, single newlines become <br>
const toHtml = (text: string) => text.split(/\n{2,}/).map((p) => `<p>${esc(p).replace(/\n/g, "<br>")}</p>`).join("");

/** `trigger`: the header's AI menu asks for a summary or a reply draft (rd-ticket); `at` makes each ask new. */
export function AgentAssist({ name, onUseReply, trigger, onTriggered }: {
  name: string; onUseReply: (html: string) => void; trigger?: { kind: "summary" | "reply"; at: number } | null;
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
    box.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    if (ai) run(trigger.kind); else setErr(status.data?.note || "AI is not connected: an admin can connect a provider in Settings → AI.");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trigger?.at, ai]);

  if (status.loading || status.error) return null;
  const use = async () => {
    if (!draft) return;
    onUseReply(toHtml(draft.reply));
    await hdCall("post", `/helpdesk/tickets/${id}/ai/reply-draft/used`, { articles: draft.articles.map((a) => Number(a.name)) });
    setDraft(null);
  };

  return (
    <div ref={box} className="rounded-xl border border-[#005B96]/15 bg-[#F5F9FC]/60 p-4">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-400">
          <Sparkles size={13} /> AI assist
        </span>
        {status.data?.ai && <>
          <Btn icon={<FileText size={14} />} busy={busy === "summary"} disabled={!!busy} onClick={() => run("summary")}>Summarise thread</Btn>
          <Btn icon={<MessageSquareText size={14} />} busy={busy === "reply"} disabled={!!busy} onClick={() => run("reply")}>Draft reply from knowledge</Btn>
        </>}
      </div>
      {!status.data?.ai ? (
        <p className="text-[11.5px] text-slate-400">{status.data?.note}</p>
      ) : !summary && !draft && !err && (
        <p className="text-[11.5px] text-slate-400">
          Summarise a long thread before you pick it up, or let the AI draft a reply from your published KB articles.
          Names, emails and phone numbers are masked first. A draft goes into the reply box for you to edit and send.
        </p>
      )}
      {err && <p className="text-[12px] text-rose-600">{err}</p>}
      {summary && (
        <div className="relative mt-2 rounded-lg bg-slate-50 p-3 text-[12.5px] leading-relaxed text-slate-700">
          <button onClick={() => setSummary(null)} title="Close summary" className="absolute right-2 top-2 text-slate-400 hover:text-slate-600"><X size={14} /></button>
          <p className="pr-5">{summary.summary}</p>
          <p className="mt-1.5"><span className="font-semibold">Needs:</span> {summary.needs}</p>
          <p><span className="font-semibold">Done so far:</span> {summary.done}</p>
          <p><span className="font-semibold">Next step:</span> {summary.next_step}</p>
        </div>
      )}
      {draft && (
        <div className="mt-2 rounded-lg border border-sky-100 bg-sky-50/50 p-3">
          <p className="whitespace-pre-wrap text-[12.5px] leading-relaxed text-slate-700">{draft.reply}</p>
          {draft.articles.length > 0 ? (
            <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11.5px] text-slate-500">
              <BookOpen size={12} /> Based on:
              {draft.articles.map((a) => (
                <Link key={a.name} href={`/helpdesk/kb/${encodeURIComponent(a.name)}`} className="font-medium text-[var(--color-base)] hover:underline">{a.title}</Link>
              ))}
            </div>
          ) : <p className="mt-2 text-[11.5px] text-slate-500">No KB article matched, so this draft asks for the details needed.</p>}
          <div className="mt-2 flex justify-end gap-2">
            <Btn onClick={() => setDraft(null)}>Discard</Btn>
            <Btn variant="primary" onClick={use}>Use in reply</Btn>
          </div>
        </div>
      )}
    </div>
  );
}
