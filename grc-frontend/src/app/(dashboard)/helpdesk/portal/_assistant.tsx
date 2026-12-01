"use client";

/**
 * r18 virtual agent: the "Get help" chat. One component for the portal home (in a dialog) and the website widget
 * (/helpdesk-widget, in an iframe on an intranet page).
 *   POST /helpdesk/portal/assistant/messages        one turn: the answer, its help-article citations, your open requests
 *   POST /helpdesk/portal/assistant/{id}/feedback   "Was this helpful?"
 *   POST /helpdesk/portal/assistant/{id}/raise      the draft first; the request is raised only on "Raise request"
 */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Bot, ClipboardList, FileText, MessageSquareText, Send, ThumbsDown, ThumbsUp } from "lucide-react";
import { Btn, Field, FormError, Input, Modal, Textarea, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";
import { StatusChip } from "./_portal_ui";

type Cite = { name: string; title: string; summary: string; url: string };
type Ticket = { name: string; subject: string; status: string | null };
type Reply = { text: string; citations: Cite[]; tickets: Ticket[]; offer: { raise: boolean; item: { id: number; name: string } | null } | null };
type Msg = { role: "user"; text: string } | { role: "agent"; reply: Reply };
type Draft = { subject: string; description: string; item: { id: number; name: string } | null };

export const NOT_SIGNED_IN = "Not authenticated";

export function AssistantPanel({ channel = "portal", external = false }: { channel?: "portal" | "widget"; external?: boolean }) {
  const [cid, setCid] = useState<number | null>(null);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [rated, setRated] = useState<boolean | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [raised, setRaised] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const target = external ? "_blank" : undefined; // the widget opens portal links outside the intranet page
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [msgs, draft, raised]);

  const send = async () => {
    const q = text.trim();
    if (!q || busy) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/portal/assistant/messages", { text: q, conversation_id: cid, channel });
    setBusy(false);
    if (!r.ok) {
      setErr(r.error === NOT_SIGNED_IN ? "Please sign in to the portal first, then try again." : r.error || "The virtual agent did not answer.");
      return;
    }
    setCid(r.data.conversation_id);
    setMsgs((m) => [...m, { role: "user", text: q }, { role: "agent", reply: r.data.reply }]);
    setText("");
  };
  const rate = async (helpful: boolean) => {
    if (cid == null) return;
    const r = await hdCall("post", `/helpdesk/portal/assistant/${cid}/feedback`, { helpful });
    if (r.ok) setRated(helpful); else setErr(r.error || "Your answer was not saved.");
  };
  const prepare = async (itemId?: number) => {
    if (cid == null) return;
    const r = await hdCall("post", `/helpdesk/portal/assistant/${cid}/raise`, { item_id: itemId ?? null });
    if (r.ok) setDraft(r.data.draft); else setErr(r.error || "Could not prepare the request.");
  };
  const confirm = async () => {
    if (cid == null || !draft) return;
    setBusy(true);
    const r = await hdCall("post", `/helpdesk/portal/assistant/${cid}/raise`, {
      item_id: draft.item?.id ?? null, subject: draft.subject, description: draft.description, confirm: true });
    setBusy(false);
    if (r.ok) { setRaised(r.data.name); setDraft(null); } else setErr(r.error || "The request was not raised.");
  };

  const last = msgs.length - 1;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto pr-1" aria-live="polite">
        {msgs.length === 0 && (
          <div className="flex items-start gap-2 text-[13px] text-[#475569]">
            <Bot size={18} className="mt-0.5 shrink-0 text-[#005B96]" />
            <span>Hi, I&apos;m the virtual agent. Ask me how to fix something, or ask about your requests
              (&ldquo;what&apos;s happening with my laptop request?&rdquo;).</span>
          </div>
        )}
        {msgs.map((m, i) => m.role === "user" ? (
          <div key={i} className="ml-auto max-w-[85%] whitespace-pre-wrap rounded-xl rounded-br-sm bg-[#005B96] px-3 py-2 text-[13px] text-white">{m.text}</div>
        ) : (
          <div key={i} className="flex max-w-[92%] items-start gap-2">
            <Bot size={18} className="mt-1 shrink-0 text-[#005B96]" />
            <div className="min-w-0 rounded-xl rounded-tl-sm border border-[#E2E5EC] bg-white px-3 py-2 text-[13px] text-[#0F172A]">
              <p className="m-0 whitespace-pre-wrap">{m.reply.text}</p>
              {m.reply.citations.length > 0 && (
                <ul className="m-0 mt-2 flex list-none flex-col gap-1 p-0">
                  {m.reply.citations.map((c) => (
                    <li key={c.name}><Link href={c.url} target={target} className="flex items-start gap-1.5 text-[12.5px] font-medium text-[#005B96] hover:underline">
                      <FileText size={13} className="mt-0.5 shrink-0" />{c.title}</Link></li>
                  ))}
                </ul>
              )}
              {m.reply.tickets.length > 0 && (
                <ul className="m-0 mt-2 flex list-none flex-col gap-1 p-0">
                  {m.reply.tickets.map((t) => (
                    <li key={t.name}><Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`} target={target}
                      className="flex items-center gap-2 rounded-lg px-1 py-1 hover:bg-[#FAFBFD]">
                      <span className="font-mono text-[11px] text-[#94A3B8]">#{t.name}</span>
                      <span className="min-w-0 flex-1 truncate text-[12.5px] font-medium">{t.subject || "Untitled request"}</span>
                      <StatusChip status={t.status} /></Link></li>
                  ))}
                </ul>
              )}
              {i === last && m.reply.offer && !raised && !draft && (
                <div className="mt-2 flex flex-wrap gap-1.5 border-t border-[#EEF1F5] pt-2">
                  {m.reply.offer.item && <Btn icon={<ClipboardList size={13} />} onClick={() => prepare(m.reply.offer!.item!.id)}>Request {m.reply.offer.item.name}</Btn>}
                  <Btn icon={<MessageSquareText size={13} />} onClick={() => prepare()}>Raise a request</Btn>
                </div>
              )}
              {i === last && m.reply.citations.length > 0 && (
                <div className="mt-2 flex items-center gap-1.5 border-t border-[#EEF1F5] pt-2 text-[12px] text-[#64748B]">
                  {rated === null ? (<>
                    Was this helpful?
                    <Btn variant="subtle" icon={<ThumbsUp size={13} />} onClick={() => rate(true)}>Yes</Btn>
                    <Btn variant="subtle" icon={<ThumbsDown size={13} />} onClick={() => rate(false)}>No</Btn>
                  </>) : rated ? "Thanks, glad it helped." : "Thanks. You can raise a request and the team will help."}
                </div>
              )}
            </div>
          </div>
        ))}
        {draft && (
          <div className="rounded-xl border border-[#005B96]/30 bg-[#005B96]/5 p-3">
            <p className="m-0 mb-2 text-[12.5px] font-semibold text-[#0F172A]">
              Check your request{draft.item ? ` for ${draft.item.name}` : ""}. Nothing is sent until you press Raise request.</p>
            <div className="flex flex-col gap-2">
              <Field label="Subject" required><Input value={draft.subject} maxLength={200} onChange={(e) => setDraft({ ...draft, subject: e.target.value })} /></Field>
              <Field label="Details"><Textarea rows={5} value={draft.description} maxLength={8000} onChange={(e) => setDraft({ ...draft, description: e.target.value })} /></Field>
              <div className="flex justify-end gap-1.5">
                <Btn onClick={() => setDraft(null)} disabled={busy}>Cancel</Btn>
                <Btn variant="primary" busy={busy} disabled={!draft.subject.trim()} onClick={confirm}>Raise request</Btn>
              </div>
            </div>
          </div>
        )}
        {raised && (
          <p className="m-0 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-800">
            Request <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(raised)}`} target={target} className="font-semibold underline">#{raised}</Link> is raised. The team will be in touch.</p>
        )}
        <div ref={end} />
      </div>
      <FormError msg={err} />
      <form className="mt-2 flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <Textarea rows={2} value={text} maxLength={2000} aria-label="Your question" placeholder="Type your question…" className="flex-1 !min-h-[44px]"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); } }} />
        <Btn variant="primary" type="submit" busy={busy} disabled={!text.trim()} icon={<Send size={14} />}>Send</Btn>
      </form>
    </div>
  );
}

/** The portal home's "Get help" button and its chat dialog. */
export function AssistantButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 rounded-lg bg-white/15 px-3 py-1.5 text-[12.5px] font-semibold text-white hover:bg-white/25">
        <Bot size={15} /> Get help
      </button>
      {open && (
        <Modal open onClose={() => setOpen(false)} title="Get help" subtitle="Ask the virtual agent" wide>
          <div className="mb-1 flex justify-end">
            <HowThisWorks compact>
              The virtual agent answers from the published help articles and links the ones it used; if no article
              covers your question it says so rather than guessing. It can show the status of your own requests, and
              it can raise a request for you with the chat filled in: you check it first and nothing is sent until you
              press Raise request. Your chat is kept for a limited time set by the service desk.
            </HowThisWorks>
          </div>
          <div className="h-[min(56vh,440px)]"><AssistantPanel /></div>
        </Modal>
      )}
    </>
  );
}
