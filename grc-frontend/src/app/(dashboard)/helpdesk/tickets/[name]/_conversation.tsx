"use client";

/** The Conversation tab: the description, the resolution, AI help (classification, similar-ticket cluster, assist),
 *  attachments, the reply / internal-note composer and the thread (replies and notes; system activity has its own
 *  tab). Moved out of page.tsx by the rd-ticket redesign, behaviour unchanged. Private file: not a route. */
import { useEffect, useMemo, useRef, useState } from "react";
import { CheckCircle2, Mail, MessageSquare, Paperclip, Send, StickyNote, XCircle } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { apiClient } from "@/lib/api";
import { RichView } from "@/components/editor/RichView";
import { toEditorHtml } from "@/components/editor/content";
import { TimelineItem, useHd } from "../../_ui";
import { RichComposer, isEmptyHtml } from "../../RichText";
import { KbFileChips } from "../../_kbfiles";
import { ClusterSuggestion } from "./_cluster";
import { AiTicketSuggestions } from "./_ai_suggest";
import { AgentAssist } from "./_assist";
import { ApplyMacro } from "./_macro";
import { isFinished } from "./_view";

// Markdown renderer for the ticket description. The default `prose` scale blew
// the finding's `#` heading up to a page-title H1 and dropped list markers
// (Tailwind preflight strips them); this maps every node to the app's own body
// scale (~13px) with real numbered steps and monospace shell commands.
const md: Components = {
  h1: ({ children }) => <div className="mb-1.5 mt-1 text-[12.5px] font-semibold text-slate-800">{children}</div>,
  h2: ({ children }) => <div className="mb-1 mt-2.5 text-[12px] font-semibold text-slate-700">{children}</div>,
  h3: ({ children }) => <div className="mb-1 mt-2 text-[12px] font-semibold text-slate-700">{children}</div>,
  p: ({ children }) => <p className="my-1.5 text-[13px] leading-relaxed text-slate-600">{children}</p>,
  ul: ({ children }) => <ul className="my-1.5 list-disc space-y-1 pl-5 text-[13px] text-slate-600 marker:text-slate-400">{children}</ul>,
  ol: ({ children }) => <ol className="my-1.5 list-decimal space-y-1 pl-5 text-[13px] text-slate-600 marker:font-medium marker:text-[var(--color-base)]">{children}</ol>,
  li: ({ children }) => <li className="pl-1 leading-relaxed">{children}</li>,
  code: ({ children }) => <code className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[12px] text-slate-800">{children}</code>,
  pre: ({ children }) => <pre className="my-1.5 overflow-x-auto rounded-lg border border-slate-200 bg-slate-50 p-2.5 font-mono text-[12px] leading-relaxed text-slate-800">{children}</pre>,
  a: ({ href, children }) => <a href={href} className="font-medium text-[var(--color-base)] underline hover:no-underline">{children}</a>,
  strong: ({ children }) => <strong className="font-semibold text-slate-800">{children}</strong>,
  hr: () => <hr className="my-2.5 border-slate-100" />,
};

/** qa7 #15: generated remediation text carries fill-in placeholders ("-KBArticleID <KB>", "<package>"); show them as
 *  plain words in brackets instead of raw angle-bracket tokens. Markdown descriptions only (HTML is sanitized). */
const PLACEHOLDER_WORDS: Record<string, string> = { kb: "KB number", package: "package name", version: "version" };
export const humanPlaceholders = (text: string) =>
  text.replace(/<([A-Za-z][A-Za-z0-9_-]{0,30})>/g, (_, w: string) => `[${PLACEHOLDER_WORDS[w.toLowerCase()] || w.replace(/[_-]+/g, " ")}]`);

export type ComposerAsk = { mode: "reply" | "comment"; at: number; html?: string };
export type AssistAsk = { kind: "summary" | "reply"; at: number };

export function Conversation({ t, data, name, base, act, onNote, reload, composerAsk, assistAsk, onAskDone }: {
  t: any; data: any; name: string; base: string;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  onNote: (msg: string) => void; reload: () => void;
  composerAsk?: ComposerAsk | null; assistAsk?: AssistAsk | null;
  onAskDone: (which: "composer" | "assist") => void; // asks are one-shot: a later remount of this tab must not replay them
}) {
  const [mode, setMode] = useState<"reply" | "comment">("reply");
  const [thread, setThread] = useState<"replies" | "comments">("replies");
  const [draft, setDraft] = useState("");
  const [composerKey, setComposerKey] = useState(0); // remount to re-seed RichComposer
  const [cc, setCc] = useState("");
  const [bcc, setBcc] = useState("");
  const [showCc, setShowCc] = useState(false);
  const [savedReply, setSavedReply] = useState("");
  const [open, setOpen] = useState(false); // on-demand reply/note composer
  const composerRef = useRef<HTMLDivElement>(null);
  const { data: canned } = useHd<any>("/helpdesk/canned-responses");
  const { data: attachData, reload: reloadAttachments } = useHd<any>(`${base}/attachments`);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const attachments: any[] = attachData?.attachments || [];
  const cannedList: any[] = canned?.responses || [];

  const { replies, comments } = useMemo(() => {
    // The opening description is its own markdown card (below), not a raw-HTML "Customer" bubble.
    const replies: any[] = [], comments: any[] = [];
    for (const m of data?.conversation || []) {
      if (/activity/i.test(m.type || "")) continue;
      if (/comment|note/i.test(m.type || "")) comments.push(m); else replies.push(m);
    }
    return { replies, comments };
  }, [data?.conversation]);
  const shown = thread === "comments" ? comments : replies;

  const resetDraft = () => { setDraft(""); setCc(""); setBcc(""); setShowCc(false); setComposerKey((k) => k + 1); };
  const startComposer = (m: "reply" | "comment", html?: string) => {
    setMode(m); setDraft(html || ""); setCc(""); setBcc(""); setShowCc(false); setComposerKey((k) => k + 1); setOpen(true);
  };
  useEffect(() => {
    if (!composerAsk) return;
    startComposer(composerAsk.mode, composerAsk.html);
    onAskDone("composer");
    setTimeout(() => composerRef.current?.scrollIntoView({ behavior: "smooth", block: "center" }), 50);
  }, [composerAsk?.at]); // eslint-disable-line react-hooks/exhaustive-deps

  const onPickFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) e.target.value = ""; // allow re-selecting the same file
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    setUploading(true);
    try {
      await apiClient.post(`${base}/attachments`, form, { headers: { "Content-Type": "multipart/form-data" } });
      onNote(`Attached ${file.name}.`);
      reloadAttachments();
    } catch (err: any) {
      const msg = err?.response?.data?.detail;
      onNote(typeof msg === "string" ? msg : "Couldn't attach that file.");
    } finally {
      setUploading(false);
    }
  };
  const send = async () => {
    const isComment = mode === "comment";
    if (isComment ? !draft.trim() : isEmptyHtml(draft)) return;
    const body: any = { content: draft, body: draft, internal: isComment };
    if (!isComment) { if (cc.trim()) body.cc = cc.trim(); if (bcc.trim()) body.bcc = bcc.trim(); }
    if (await act("reply", body, isComment ? "Note added." : "Reply logged.")) { resetDraft(); setThread(isComment ? "comments" : "replies"); }
  };
  const to = t.contact || t.raised_by || t.customer || "the requester";
  const finished = isFinished(t);

  return (
    <div className="space-y-3">
      {/* owner #27: ONE inline AI result area (the header AI menu is the only entry point); it shows only when there
          is something: the menu's summary / reply draft, the AI classification of a channel ticket, a suspected
          major incident. Empty = not rendered. */}
      <section aria-label="AI on this ticket" className="space-y-2 empty:hidden">
          <AiTicketSuggestions name={name} onChanged={reload} />
        <ClusterSuggestion name={name} block={data?.cluster_suggestion} onChanged={reload} />
      </section>

      {t.description && (
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="mb-2 flex items-center gap-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">
            <MessageSquare size={13} /> Description
            <span className="ml-auto font-normal normal-case tracking-normal text-slate-400">
              {t.source_kind === "vulnerability" ? "Raised from a vulnerability finding" : (t.contact || t.raised_by || t.customer || "Requester")}
            </span>
          </div>
          <div className="break-words text-[13px] leading-relaxed text-slate-600">
            <RichView value={t.description}><ReactMarkdown remarkPlugins={[remarkGfm]} components={md}>{humanPlaceholders(t.description)}</ReactMarkdown></RichView>
          </div>
        </div>
      )}

      {(t.resolution_code || t.resolution_details) && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4">
          <div className="mb-1.5 flex items-center gap-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-emerald-700">
            <CheckCircle2 size={13} /> Resolution{t.resolution_code ? ` · ${t.resolution_code}` : ""}
          </div>
          <RichView value={t.resolution_details}><p className="whitespace-pre-wrap break-words text-[13px] leading-relaxed text-slate-700">{t.resolution_details}</p></RichView>
        </div>
      )}

      <AgentAssist name={name} trigger={assistAsk} onTriggered={() => onAskDone("assist")} onUseReply={(html) => startComposer("reply", html)} />

      {attachments.length > 0 && (
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="mb-2 flex items-center gap-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">
            <Paperclip size={13} /> Attachments ({attachments.length})
          </div>
          <KbFileChips files={attachments} onError={onNote} />
        </div>
      )}

      {/* On-demand composer: two buttons until you reply or add a note, so the thread isn't crowded. */}
      <div ref={composerRef} className="rounded-xl border border-slate-200 bg-white">
        {!open ? (
          <div className="flex flex-wrap items-center gap-2 p-3">
            <button onClick={() => startComposer("reply")}
              className="flex items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3 py-1.5 text-sm font-medium text-white hover:opacity-90"><MessageSquare size={14} /> Reply</button>
            <button onClick={() => startComposer("comment")}
              className="flex items-center gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-sm font-medium text-amber-800 hover:bg-amber-100"><StickyNote size={14} /> Add note</button>
            <span className="ml-auto text-[11px] text-slate-400">A reply the requester sees, or an internal note they don&apos;t.</span>
          </div>
        ) : (
          <div className="p-3">
            <div className="mb-2 flex flex-wrap items-center gap-1.5">
              <button onClick={() => { if (mode !== "reply") { setMode("reply"); resetDraft(); } }} className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm ${mode === "reply" ? "bg-slate-100 text-slate-800" : "text-slate-500"}`}><MessageSquare size={14} /> Reply</button>
              <button onClick={() => { if (mode !== "comment") { setMode("comment"); resetDraft(); } }} className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm ${mode === "comment" ? "bg-amber-100 text-amber-800" : "text-slate-500"}`}><StickyNote size={14} /> Internal note</button>
              {mode === "reply" && (
                <button onClick={() => setShowCc((v) => !v)} className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm ${showCc ? "bg-slate-100 text-slate-800" : "text-slate-500"}`}><Mail size={14} /> Cc/Bcc</button>
              )}
              {mode === "reply" && cannedList.length > 0 && (
                <select value={savedReply} aria-label="Insert a canned reply" onChange={(e) => {
                  const r = cannedList.find((c) => c.name === e.target.value);
                  if (r) { const add = r.message || r.title || ""; setDraft((d) => (d && !isEmptyHtml(d) ? d : "") + toEditorHtml(add)); setComposerKey((k) => k + 1); setSavedReply(""); }
                }} className="rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-500">
                  <option value="">Insert canned reply…</option>
                  {cannedList.map((c) => <option key={c.name} value={c.name}>{c.title || c.name}</option>)}
                </select>
              )}
              {/* owner #30: macros run from the composer (a saved reply + its actions in one go) */}
              {mode === "reply" && !finished && <ApplyMacro name={name} onDone={(m) => { onNote(m); reload(); setOpen(false); resetDraft(); }} />}
              <button onClick={() => { setOpen(false); resetDraft(); }} className="ml-auto rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600" title="Close the composer" aria-label="Close the composer"><XCircle size={16} /></button>
            </div>
            <div className="mb-2 text-[11px] text-slate-400">
              {mode === "reply"
                ? <>Reply goes to <span className="font-medium text-slate-600">{to}</span>.</>
                : "Internal note: visible to agents only, not the requester."}
            </div>
            {mode === "reply" && showCc && (
              <div className="mb-2 space-y-1.5">
                <input value={cc} onChange={(e) => setCc(e.target.value)} placeholder="Cc (comma-separated)" aria-label="Cc"
                  className="w-full rounded-md border border-slate-200 px-2.5 py-1.5 text-sm focus:border-[var(--color-base)] focus:outline-none" />
                <input value={bcc} onChange={(e) => setBcc(e.target.value)} placeholder="Bcc (comma-separated)" aria-label="Bcc"
                  className="w-full rounded-md border border-slate-200 px-2.5 py-1.5 text-sm focus:border-[var(--color-base)] focus:outline-none" />
              </div>
            )}
            {mode === "reply" ? (
              <RichComposer key={composerKey} value={draft} onChange={setDraft} ticket={name} />
            ) : (
              <RichComposer key={`note-${composerKey}`} value={draft} onChange={setDraft} ticket={name} placeholder="Add an internal note…" />
            )}
            {/* attach a file (type-allowlisted, 10MB max); the list shows in the Attachments card above */}
            <div className="mt-2 flex items-center justify-between">
              <input ref={fileInputRef} type="file" className="hidden" accept=".pdf,.png,.jpg,.jpeg,.txt,.csv,.docx,.xlsx" onChange={onPickFile} />
              <button type="button" onClick={() => fileInputRef.current?.click()} disabled={uploading}
                className="flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1 text-xs text-slate-500 hover:bg-slate-50 disabled:opacity-40">
                <Paperclip size={13} /> {uploading ? "Uploading…" : "Attach file"}
              </button>
              <button onClick={send} disabled={mode === "comment" ? !draft.trim() : isEmptyHtml(draft)} className="flex items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3.5 py-1.5 text-sm font-medium text-white disabled:opacity-40"><Send size={14} /> {mode === "reply" ? "Send reply" : "Add note"}</button>
            </div>
          </div>
        )}
      </div>

      <div className="flex items-center gap-1 border-b border-slate-100" role="tablist" aria-label="Thread">
        {([["replies", "Replies", replies.length, MessageSquare], ["comments", "Internal notes", comments.length, StickyNote]] as const).map(([k, label, count, Icon]) => (
          <button key={k} role="tab" aria-selected={thread === k} onClick={() => setThread(k)}
            className={`flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm ${thread === k ? "border-[var(--color-base)] text-[var(--color-text)]" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
            <Icon size={14} /> {label} <span className="rounded-full bg-slate-100 px-1.5 text-[11px] text-slate-500">{count}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <div className="flex flex-col items-center gap-1.5 rounded-lg border border-dashed border-slate-200 bg-[#F9FAFC] py-6 text-center">
          <p className="m-0 text-[13px] font-medium text-slate-500">{thread === "replies" ? "No replies yet" : "No internal notes"}</p>
          <p className="m-0 max-w-xs text-[12px] text-slate-400">{thread === "replies" ? "Replies to the requester show here." : "Notes your team can see but the requester can't."}</p>
          <button onClick={() => startComposer(thread === "replies" ? "reply" : "comment")} className="mt-1 text-[12.5px] font-semibold text-[var(--color-base)] hover:underline">
            {thread === "replies" ? "Write a reply" : "Add a note"}
          </button>
        </div>
      ) : shown.map((m, i) => <TimelineItem key={i} m={m} />)}
    </div>
  );
}

/** The Activity tab: every status change, assignment and system event, newest last (as the thread). */
export function ActivityTab({ conversation }: { conversation: any[] }) {
  const items = (conversation || []).filter((m) => /activity/i.test(m.type || ""));
  if (!items.length) {
    return (
      <div className="flex flex-col items-center gap-1.5 rounded-lg border border-dashed border-slate-200 bg-[#F9FAFC] py-6 text-center">
        <p className="m-0 text-[13px] font-medium text-slate-500">No activity yet</p>
        <p className="m-0 max-w-xs text-[12px] text-slate-400">Status changes, assignments and escalations show up here.</p>
      </div>
    );
  }
  return <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">{items.map((m, i) => <TimelineItem key={i} m={m} />)}</div>;
}
