"use client";

/** The Conversation tab: the description (first lines, "Show more"), the resolution, AI help, attachments, the
 *  reply / internal-note composer (files go with the reply; the draft survives a reload) and the thread. r14 (owner,
 *  prod #82): messages and notes by default; system events fold into ONE line, repeated team moves into one group.
 *  Private file: not a route. */
import { useEffect, useMemo, useRef, useState } from "react";
import { CheckCircle2, ChevronDown, Mail, MessageSquare, Paperclip, Send, Sparkles, StickyNote, X, XCircle } from "lucide-react";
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
import { LinkedIncidents } from "./_linked_incidents";
import { UnderProblem } from "./_under_problem";
import { useMyEmail } from "../../_me";
import { useQueryParam } from "@/lib/useQueryParam";
import { useSessionDraft } from "../../_use_draft";
import { draftHasContent, loadDraft } from "../../_draft";
import { foldSystem, systemSummary } from "./_timeline";
import { RequestDetails } from "./_request_details"; // r18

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

/** r14: the timeline's filters; system events are not a filter but ONE folded line (foldSystem, _timeline.ts). */
type Chip = "all" | "requester" | "notes" | "activity";
const CHIPS: [Chip, string, string][] = [
  ["all", "Messages & notes", "Replies and internal notes, oldest first"],
  ["requester", "With requester", "What the requester wrote and the replies emailed to them"],
  ["notes", "Internal notes", "Notes only agents see"],
];
const EMPTY: Record<Chip, [string, string]> = {
  all: ["No messages yet", "Replies and internal notes show here."],
  requester: ["No messages yet", "What the requester writes and the replies emailed to them show here."],
  notes: ["No internal notes", "Notes your team can see but the requester can't."],
  activity: ["No activity yet", "Status changes, assignments and escalations show here."],
};
const kindOf = (m: any): Exclude<Chip, "all"> =>
  /activity/i.test(m.type || "") ? "activity" : /comment|note/i.test(m.type || "") ? "notes" : "requester";

type Upload = { id: number; filename: string };
const DRAFT_KEYS = ["draft", "files"] as const;

export type ComposerAsk = { mode: "reply" | "comment"; at: number; html?: string };
export type AssistAsk = { kind: "summary" | "reply"; at: number };

export function Conversation({ t, data, name, base, act, onNote, reload, composerAsk, assistAsk, onAskDone, onAskAi }: {
  t: any; data: any; name: string; base: string;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  onNote: (msg: string) => void; reload: () => void;
  composerAsk?: ComposerAsk | null; assistAsk?: AssistAsk | null;
  onAskDone: (which: "composer" | "assist") => void; // asks are one-shot: a later remount of this tab must not replay them
  onAskAi?: () => void; // the composer's "AI draft" (the same KB-first reply draft as the AI menu)
}) {
  // owner G2: a problem has no requester to reply to: its conversation is internal notes (and its incidents)
  const isProblem = t.process === "problem";
  const [mode, setMode] = useState<"reply" | "comment">(isProblem ? "comment" : "reply");
  // owner #32: ONE timeline with filter chips (in the URL, so Back is exact)
  const [thread, setThreadParam] = useQueryParam<Chip>("thread", "all", CHIPS.map((c) => c[0]));
  const [showSystem, setShowSystem] = useState(false);
  const [descOpen, setDescOpen] = useState(false);
  const [descLong, setDescLong] = useState(false);
  const descRef = useRef<HTMLDivElement>(null);
  useEffect(() => { const el = descRef.current; if (el) setDescLong(el.scrollHeight > el.clientHeight + 4); }, [t.description]);
  const setThread = (c: Chip) => setThreadParam(c === "all" ? null : c);
  const [draft, setDraft] = useState("");
  const [composerKey, setComposerKey] = useState(0); // remount to re-seed RichComposer
  const [cc, setCc] = useState("");
  const [bcc, setBcc] = useState("");
  const [showCc, setShowCc] = useState(false);
  const [savedReply, setSavedReply] = useState("");
  const draftKey = `reply:${name}`;
  // a saved draft (text or files) reopens the composer after a reload or Back
  const [open, setOpen] = useState(() => typeof window !== "undefined" && draftHasContent(loadDraft(draftKey), DRAFT_KEYS));
  const [files, setFiles] = useState<Upload[]>([]);
  const saved = useSessionDraft(draftKey, open, { mode, draft, cc, bcc, files }, DRAFT_KEYS, (d) => {
    setMode(isProblem ? "comment" : (d.mode === "comment" ? "comment" : "reply")); setDraft(String(d.draft || ""));
    setCc(String(d.cc || "")); setBcc(String(d.bcc || "")); setFiles(Array.isArray(d.files) ? d.files as Upload[] : []);
    setComposerKey((k) => k + 1);
  });
  const composerRef = useRef<HTMLDivElement>(null);
  const { data: canned } = useHd<any>("/helpdesk/canned-responses");
  const { data: attachData, reload: reloadAttachments } = useHd<any>(`${base}/attachments`);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const sendingRef = useRef(false); // prod verify5: repeat clicks while the save was in flight posted the same note 3 times
  const [sending, setSending] = useState(false);
  // qa5: a file waiting in the composer is not on the ticket yet; it joins the list when the reply / note is sent
  const attachments: any[] = (attachData?.attachments || []).filter((a: any) => !files.some((f) => f.id === Number(a.id)));
  const cannedList: any[] = canned?.responses || [];

  const groups = useMemo(() => {
    // The opening description is its own markdown card (below), not a raw-HTML "Customer" bubble.
    const g: Record<Chip, any[]> = { all: [], requester: [], notes: [], activity: [] };
    for (const m of data?.conversation || []) {
      const k = kindOf(m);
      if (k !== "activity") g.all.push(m);
      g[k].push(m);
    }
    return g;
  }, [data?.conversation]);
  const shown = groups[thread];

  const resetDraft = () => { setDraft(""); setCc(""); setBcc(""); setShowCc(false); setFiles([]); saved.clear(); setComposerKey((k) => k + 1); };
  const startComposer = (m: "reply" | "comment", html?: string) => {
    if (isProblem) m = "comment";
    if (open && !html && draftHasContent({ draft, files }, DRAFT_KEYS)) { setMode(m); setOpen(true); return; } // keep what is typed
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
    form.append("draft", "true"); // qa5: kept off the ticket's Attachments until the reply / note is sent
    setUploading(true);
    try {
      const r = await apiClient.post(`${base}/attachments`, form, { headers: { "Content-Type": "multipart/form-data" } });
      const a = r?.data?.attachment;
      if (a?.id) setFiles((f) => [...f, { id: Number(a.id), filename: String(a.filename || file.name) }]); // goes with this reply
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
    if ((isComment ? !draft.trim() : isEmptyHtml(draft)) && !files.length) return;
    if (sendingRef.current) return;
    sendingRef.current = true; setSending(true);
    try {
    const body: any = { content: draft, body: draft, internal: isComment, attachments: files.map((f) => f.id) };
    if (!isComment) { if (cc.trim()) body.cc = cc.trim(); if (bcc.trim()) body.bcc = bcc.trim(); }
    if (await act("reply", body, isComment ? "Note added." : "Reply logged.")) { resetDraft(); if (thread !== "all") setThread(isComment ? "notes" : "requester"); }
    } finally { sendingRef.current = false; setSending(false); }
  };
  const to = t.contact || t.raised_by || t.customer || "the requester";
  const finished = isFinished(t);
  const me = useMyEmail();
  const selfRaised = !!me && [t.raised_by, t.contact].some((e) => (e || "").toLowerCase() === me);

  return (
    <div className="space-y-3">
      {/* owner #27: ONE inline AI result area (the header AI menu is the only entry point); it shows only when there
          is something: the menu's summary / reply draft, the AI classification of a channel ticket, a suspected
          major incident. Empty = not rendered. */}
      <section aria-label="AI on this ticket" className="space-y-2 empty:hidden">
          <AiTicketSuggestions name={name} onChanged={reload} />
        <ClusterSuggestion name={name} block={data?.cluster_suggestion} onChanged={reload} />
      </section>

      {isProblem ? <LinkedIncidents related={data?.related} name={name} onDone={(m) => { onNote(m); reload(); }} />
        : <UnderProblem name={name} canReply={!finished} onUse={(html) => {
          startComposer("reply", html);
          setTimeout(() => composerRef.current?.scrollIntoView({ behavior: "smooth", block: "center" }), 50);
        }} />}

      {t.description && (
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="mb-2 flex items-center gap-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">
            <MessageSquare size={13} /> Description
            <span className="ml-auto font-normal normal-case tracking-normal text-slate-400">
              {t.source_kind === "vulnerability" ? "Raised from a vulnerability finding" : (t.contact || t.raised_by || t.customer || "Requester")}
            </span>
          </div>
          <div ref={descRef} className={`relative break-words text-[13px] leading-relaxed text-slate-600 ${descOpen ? "" : "max-h-[6.6em] overflow-hidden"}`}>
            <RichView value={t.description}><ReactMarkdown remarkPlugins={[remarkGfm]} components={md}>{humanPlaceholders(t.description)}</ReactMarkdown></RichView>
            {!descOpen && descLong && <span aria-hidden className="pointer-events-none absolute inset-x-0 bottom-0 h-6 bg-gradient-to-t from-white" />}
          </div>
          {(descLong || descOpen) && (
            <button type="button" onClick={() => setDescOpen((v) => !v)} aria-expanded={descOpen}
              className="mt-1 text-[12px] font-semibold text-[var(--color-base)] hover:underline">{descOpen ? "Show less" : "Show more"}</button>
          )}
        </div>
      )}

      <RequestDetails name={name} block={data?.request_form} onChanged={reload} />

      {(t.resolution_code || t.resolution_details) && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4">
          <div className="mb-1.5 flex items-center gap-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-emerald-700">
            <CheckCircle2 size={13} /> Resolution{t.resolution_code ? ` · ${t.resolution_code}` : ""}
          </div>
          <RichView value={t.resolution_details}><p className="whitespace-pre-wrap break-words text-[13px] leading-relaxed text-slate-700">{t.resolution_details}</p></RichView>
        </div>
      )}

      <AgentAssist name={name} trigger={assistAsk} onTriggered={() => onAskDone("assist")} onUseReply={(html) => startComposer("reply", html)}
        basis={isProblem ? `this problem, ${groups.notes.length} internal note${groups.notes.length === 1 ? "" : "s"} and the linked incidents' threads`
          : `description + ${groups.requester.length} repl${groups.requester.length === 1 ? "y" : "ies"} + ${groups.notes.length} internal note${groups.notes.length === 1 ? "" : "s"}`} />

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
            {!isProblem && <button onClick={() => startComposer("reply")}
              className="flex items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3 py-1.5 text-sm font-medium text-white hover:opacity-90"><MessageSquare size={14} /> Reply</button>}
            <button onClick={() => startComposer("comment")}
              className="flex items-center gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-sm font-medium text-amber-800 hover:bg-amber-100"><StickyNote size={14} /> Add note</button>
            <span className="ml-auto text-[11px] text-slate-400">{isProblem ? "Problem work is recorded as internal notes; the incidents' requesters are updated on their own tickets." : "A reply the requester sees, or an internal note they don't."}</span>
          </div>
        ) : (
          <div className="p-3">
            <div className="mb-2 flex flex-wrap items-center gap-1.5">
              {!isProblem && <button onClick={() => { if (mode !== "reply") { setMode("reply"); resetDraft(); } }} className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm ${mode === "reply" ? "bg-slate-100 text-slate-800" : "text-slate-500"}`}><MessageSquare size={14} /> Reply</button>}
              <button onClick={() => { if (mode !== "comment") { setMode("comment"); resetDraft(); } }} className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm ${mode === "comment" ? "bg-amber-100 text-amber-800" : "text-slate-500"}`}><StickyNote size={14} /> Internal note</button>
              {mode === "reply" && cannedList.length > 0 && (
                <select value={savedReply} aria-label="Insert a saved reply" onChange={(e) => {
                  const r = cannedList.find((c) => c.name === e.target.value);
                  if (r) { const add = r.message || r.title || ""; setDraft((d) => (d && !isEmptyHtml(d) ? d : "") + toEditorHtml(add)); setComposerKey((k) => k + 1); setSavedReply(""); }
                }} className="rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-500">
                  <option value="">Insert saved reply…</option>
                  {cannedList.map((c) => <option key={c.name} value={c.name}>{c.title || c.name}</option>)}
                </select>
              )}
              {mode === "reply" && onAskAi && (
                <button onClick={onAskAi} title="Knowledge base first: a draft from the best matching article, or an AI draft when none matches. It goes into this box for you to edit."
                  className="flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm text-[#005B96] hover:bg-[#005B96]/10"><Sparkles size={14} /> AI draft</button>
              )}
              {/* owner #30: macros run from the composer (a saved reply + its actions in one go) */}
              {mode === "reply" && !finished && <ApplyMacro name={name} onDone={(m) => { onNote(m); reload(); setOpen(false); resetDraft(); }} />}
              <button onClick={() => { setOpen(false); resetDraft(); }} className="ml-auto rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600" title="Close the composer" aria-label="Close the composer"><XCircle size={16} /></button>
            </div>
            {mode === "reply" ? (
              <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border border-slate-200 bg-slate-50/60 px-2.5 py-1.5 text-[12.5px]">
                <Mail size={13} className="text-slate-400" />
                <span className="text-slate-500">To:</span> <span className="font-medium text-slate-700">{to}</span>
                <button onClick={() => setShowCc((v) => !v)} aria-expanded={showCc} title="Copy others on the reply email"
                  className={`ml-auto rounded px-1.5 text-[12px] font-semibold ${showCc ? "bg-[var(--color-base)]/10 text-[var(--color-base)]" : "text-[var(--color-base)] hover:underline"}`}>Cc</button>
                <button onClick={() => setShowCc((v) => !v)} aria-expanded={showCc} title="Blind-copy others on the reply email"
                  className={`rounded px-1.5 text-[12px] font-semibold ${showCc ? "bg-[var(--color-base)]/10 text-[var(--color-base)]" : "text-[var(--color-base)] hover:underline"}`}>Bcc</button>
                <span className="basis-full text-[11px] text-slate-400">Emailed to the requester and shown on their portal.
                  {selfRaised && <span className="ml-1 font-medium text-amber-700">You raised this ticket, so a reply goes to you.</span>}</span>
              </div>
            ) : <div className="mb-2 text-[11px] text-slate-400">Internal note: only agents see it; nothing is emailed.</div>}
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
            {files.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Files going with this message">
                {files.map((f) => (
                  <span key={f.id} className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-[11.5px] text-slate-700">
                    <Paperclip size={11} /> {f.filename}
                    <button type="button" onClick={() => setFiles((x) => x.filter((y) => y.id !== f.id))} aria-label={`Don't send ${f.filename}`} className="text-slate-400 hover:text-slate-600"><X size={11} /></button>
                  </span>
                ))}
              </div>
            )}
            {/* attach a file (type-allowlisted, 10MB max): it goes with this reply or note */}
            <div className="mt-2 flex items-center justify-between">
              <input ref={fileInputRef} type="file" className="hidden" accept=".pdf,.png,.jpg,.jpeg,.txt,.csv,.docx,.xlsx" onChange={onPickFile} />
              <button type="button" onClick={() => fileInputRef.current?.click()} disabled={uploading}
                className="flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1 text-xs text-slate-500 hover:bg-slate-50 disabled:opacity-40">
                <Paperclip size={13} /> {uploading ? "Uploading…" : "Attach file"}
              </button>
              <button onClick={send} disabled={sending || ((mode === "comment" ? !draft.trim() : isEmptyHtml(draft)) && !files.length)} className="flex items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3.5 py-1.5 text-sm font-medium text-white disabled:opacity-40"><Send size={14} /> {sending ? "Saving…" : mode === "reply" ? "Send reply" : "Add note"}</button>
            </div>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Show in the timeline">
        {CHIPS.map(([k, label, hint]) => (
          <button key={k} aria-pressed={thread === k} onClick={() => setThread(k)} title={hint}
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12.5px] font-medium ${thread === k
              ? "border-[var(--color-base)] bg-[var(--color-base)]/10 text-[var(--color-base)]" : "border-slate-200 bg-white text-slate-600 hover:border-slate-300"}`}>
            {label} <span className="rounded-full bg-slate-100 px-1.5 text-[11px] text-slate-500">{groups[k].length}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <div className="flex flex-col items-center gap-1.5 rounded-lg border border-dashed border-slate-200 bg-[#F9FAFC] py-6 text-center">
          <p className="m-0 text-[13px] font-medium text-slate-500">{EMPTY[thread][0]}</p>
          <p className="m-0 max-w-xs text-[12px] text-slate-400">{EMPTY[thread][1]}</p>
          {thread !== "activity" && (
            <button onClick={() => startComposer(thread === "notes" ? "comment" : "reply")} className="mt-1 text-[12.5px] font-semibold text-[var(--color-base)] hover:underline">
              {thread === "notes" ? "Add a note" : "Write a reply"}
            </button>
          )}
        </div>
      ) : <div className="space-y-2">{shown.map((m, i) => <TimelineItem key={i} m={m} />)}</div>}
      {thread === "all" && groups.activity.length > 0 && (
        <SystemEvents items={groups.activity} open={showSystem} onToggle={() => setShowSystem((v) => !v)} />
      )}
    </div>
  );
}

/** ONE folded line for every system event; opened, repeated team moves are one group ("Team changed 9 times"). */
function SystemEvents({ items, open, onToggle }: { items: any[]; open: boolean; onToggle: () => void }) {
  const [openGroup, setOpenGroup] = useState<number | null>(null);
  const rows = foldSystem(items.map((m) => String(m.content || "")));
  return (
    <div className="rounded-lg border border-dashed border-slate-200 bg-[#F9FAFC] px-3 py-2">
      <button type="button" onClick={onToggle} aria-expanded={open} className="flex w-full items-center gap-1.5 text-left text-[12px] text-slate-500 hover:text-slate-700">
        <ChevronDown size={13} className={`transition-transform ${open ? "rotate-180" : ""}`} />
        {systemSummary(items.map((m) => String(m.content || "")))} · <span className="font-semibold text-[var(--color-base)]">{open ? "hide" : "show"}</span>
      </button>
      {open && (
        <div className="mt-2 space-y-1.5">
          {rows.map((r, i) => r.kind === "one" ? <TimelineItem key={i} m={items[r.index]} /> : (
            <div key={i} className="pl-11 text-xs text-slate-500">
              <button type="button" onClick={() => setOpenGroup(openGroup === i ? null : i)} className="hover:text-slate-700">
                Team changed {r.indexes.length} times · <span className="font-semibold text-[var(--color-base)]">{openGroup === i ? "hide" : "show"}</span>
              </button>
              {openGroup === i && <div className="mt-1 space-y-1">{r.indexes.map((k) => <TimelineItem key={k} m={items[k]} />)}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
