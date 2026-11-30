"use client";

/**
 * Knowledge Base → "Knowledge from resolved tickets" (ai-kb).
 *
 * When a ticket is resolved the AI writes a draft article from its masked thread
 * (backend kb_capture). KB authors review the drafts here: edit, publish or
 * discard; skipped tickets show why and can be captured anyway. Settings managers
 * choose Off / Draft for review / Auto-publish and the skip rules.
 *   GET  /helpdesk/kb/captured?view=review|published|skipped
 *   POST /helpdesk/kb/captured/{id}/publish|discard|retry
 *   GET|PUT /helpdesk/kb/capture-settings
 */
import Link from "next/link";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Archive, BookOpen, CheckCircle2, Loader2, Pencil, Settings2, Sparkles, Tag, Ticket, Trash2, RotateCcw } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { apiClient } from "@/lib/api";
import { Chip, Empty, ErrorBanner, Loading, PageHeader, RefreshBtn, timeAgo, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, Select, Textarea, hdCall } from "../_admin";
import { RichEditor } from "@/components/editor/RichEditor";
import { RichView } from "@/components/editor/RichView";
import { isEmptyHtml } from "@/components/editor/content";
import { HowThisWorks } from "../_how";
import { KbTabs } from "./_tabs";
import { confirmDialog } from "../_confirm";
import { useQueryParam } from "@/lib/useQueryParam";

type View = "review" | "published" | "skipped";
type Settings = { mode: string; min_agent_replies: number; skip_codes: string[]; codes: string[]; ai: boolean; ai_note: string | null };
type Item = {
  id: number; status: string; reason?: string | null; tags: string[]; created?: string; publish_requested: boolean;
  ticket: { name: string; subject?: string | null; resolution_code?: string | null };
  article: { name: string; title: string; status: string; category?: string | null; category_id?: number | null; excerpt?: string } | null;
};

const MODES: Record<string, string> = {
  publish_internal: "Publish for agents now, portal after approval (recommended)", // rd-rca-kb: the default
  draft: "Draft for review",
  auto_publish: "Auto-publish when the agent ticks “Publish”",
  off: "Off",
};
const MODE_HINT: Record<string, string> = {
  publish_internal: "The AI's article is published for agents straight away (agents only). Requesters see it on the portal once a KB author clicks “Approve for portal” under To review.",
  draft: "The AI writes a draft; nobody sees it until a KB author reviews and publishes it here.",
  auto_publish: "Same as draft, but a KB author who ticks “Publish to the knowledge base” in the Resolve dialog publishes it for everyone straight away.",
  off: "No drafts are written. Agents can still use “Create KB article” on a resolved ticket.",
};
const VIEWS: { key: View; label: string }[] = [
  { key: "review", label: "To review" }, { key: "published", label: "Published" }, { key: "skipped", label: "Skipped" },
];
const STATUS_LABEL: Record<string, string> = {
  writing: "AI is writing", review: "Draft", portal_review: "Agents only", published: "Published", skipped: "Skipped", failed: "Failed", discarded: "Discarded",
  rejected: "Rejected",
};

function SettingsModal({ s, onClose, onSaved }: { s: Settings; onClose: () => void; onSaved: () => void }) {
  const [mode, setMode] = useState(s.mode);
  const [min, setMin] = useState(String(s.min_agent_replies));
  const [skip, setSkip] = useState<string[]>(s.skip_codes);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    const n = Number(min);
    if (!Number.isInteger(n) || n < 0 || n > 20) return setErr("Minimum replies is a whole number from 0 to 20.");
    setBusy(true); setErr(null);
    const r = await hdCall("put", "/helpdesk/kb/capture-settings", { mode, min_agent_replies: n, skip_codes: skip });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't save the settings.");
    onSaved();
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title="Capture resolved tickets as knowledge"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-4">
        <Field label="When a ticket is resolved">
          <div className="flex flex-col gap-2">
            {Object.entries(MODES).map(([k, label]) => (
              <label key={k} className="flex items-start gap-2 text-[12.5px] text-[#334155]">
                <input type="radio" name="mode" checked={mode === k} onChange={() => setMode(k)} className="mt-0.5 h-4 w-4 accent-[#005B96]" />
                <span><span className="font-medium">{label}</span>
                  <span className="block text-[11.5px] text-slate-500">{MODE_HINT[k]}</span></span>
              </label>
            ))}
          </div>
        </Field>
        <Field label="Minimum agent replies or internal notes" hint="Tickets with fewer are skipped as trivial (0 = capture every resolved ticket).">
          <Input type="number" min={0} max={20} value={min} onChange={(e) => setMin(e.target.value)} className="w-24" />
        </Field>
        <Field label="Never capture these resolution codes" hint="Merged duplicates are resolved as “Duplicate”.">
          <div className="grid grid-cols-2 gap-1.5">
            {s.codes.map((c) => (
              <label key={c} className="flex items-center gap-2 text-[12.5px] text-[#334155]">
                <input type="checkbox" checked={skip.includes(c)} className="h-4 w-4 accent-[#005B96]"
                  onChange={(e) => setSkip((x) => e.target.checked ? [...x, c] : x.filter((y) => y !== c))} />
                {c}
              </label>
            ))}
          </div>
        </Field>
      </div>
    </Modal>
  );
}

/** deploy 4: turn an AI article down without deleting it: it is archived and leaves To review, with the reason. */
function RejectModal({ item, onClose, onDone }: { item: Item; onClose: () => void; onDone: (msg: string) => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/kb/captured/${item.id}/reject`, { reason: reason.trim() });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't reject the article.");
    onDone("Rejected: the article is archived and listed under Skipped.");
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title="Reject this article?"
      subtitle="It is archived, not deleted: nobody sees it, and it moves to Skipped with your reason."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" icon={<Archive size={14} />} busy={busy} onClick={go}>Reject</Btn></>}>
      <FormError msg={err} />
      <Field label="Reason" hint="Optional: e.g. already covered by another article, or the fix was specific to one user.">
        <Textarea value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} rows={3} autoFocus />
      </Field>
    </Modal>
  );
}

function ReviewModal({ item, onClose, onDone }: { item: Item; onClose: () => void; onDone: (msg: string) => void }) {
  const cats = useHd<any>("/helpdesk/kb/categories");
  const [title, setTitle] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [content, setContent] = useState("");
  const [preview, setPreview] = useState(true);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const articleId = item.article?.name || "";
  const agentsOnly = item.status === "portal_review"; // rd-rca-kb: published for agents, awaiting portal approval

  useEffect(() => {
    (async () => {
      try {
        const a = (await apiClient.get(`/helpdesk/articles/${encodeURIComponent(articleId)}`)).data || {};
        setTitle(a.title || ""); setContent(a.content || ""); setCategoryId(a.category_id ? String(a.category_id) : "");
      } catch { setErr("Couldn't load the draft."); }
      finally { setLoading(false); }
    })();
  }, [articleId]);

  const fields = () => ({ title: title.trim(), content, ...(categoryId ? { category_id: Number(categoryId) } : {}) });
  const run = async (fn: () => Promise<{ ok: boolean; error?: string }>, msg: string) => {
    if (!title.trim() || !content.trim() || isEmptyHtml(content)) return setErr("The article needs a title and content.");
    setBusy(true); setErr(null);
    const r = await fn();
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Something went wrong.");
    onDone(msg);
  };
  const discard = async () => {
    if (!(await confirmDialog({ message: "Discard this AI draft? The article is deleted; the ticket stays as it is.", confirmLabel: "Discard", danger: true }))) return;
    setBusy(true);
    const r = await hdCall("post", `/helpdesk/kb/captured/${item.id}/discard`);
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't discard the draft.");
    onDone("Draft discarded.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title={agentsOnly ? "Review for the portal" : "Review AI draft"}
      subtitle={`From ticket #${item.ticket.name}${item.ticket.subject ? ` · ${item.ticket.subject}` : ""}`}
      footer={<>
        <Btn variant="danger" icon={<Trash2 size={14} />} onClick={discard} disabled={busy || loading}>Discard</Btn>
        <span className="flex-1" />
        <Btn onClick={() => run(() => hdCall("put", `/helpdesk/articles/${encodeURIComponent(articleId)}`, { ...fields(), status: agentsOnly ? "Published" : "Draft" }),
          agentsOnly ? "Saved: still for agents only." : "Draft saved.")}
          disabled={busy || loading}>{agentsOnly ? "Save (agents only)" : "Save draft"}</Btn>
        <Btn variant="primary" icon={<CheckCircle2 size={14} />} busy={busy} disabled={loading}
          onClick={() => run(() => hdCall("post", `/helpdesk/kb/captured/${item.id}/publish`, fields()), "Published: requesters can now find it.")}>
          {agentsOnly ? "Approve for portal" : "Publish"}
        </Btn>
      </>}>
      {loading ? <Loading what="the draft" /> : (
        <div className="flex flex-col gap-4">
          <FormError msg={err} />
          <p className="rounded-lg bg-slate-50 px-3 py-2 text-[12px] text-slate-500">
            Check the steps against the ticket before publishing: the AI wrote this from the ticket&apos;s replies, notes
            and resolution, with personal details removed. <Link href={`/helpdesk/tickets/${encodeURIComponent(item.ticket.name)}`}
              className="font-medium text-[var(--color-base)] hover:underline">Open ticket #{item.ticket.name}</Link>
          </p>
          <Field label="Title" required><Input value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
          <Field label="Category" hint="The AI picked one of your categories; change it if it doesn't fit.">
            <Select value={categoryId} onChange={(e) => setCategoryId(e.target.value)}>
              <option value="">(no category)</option>
              {(cats.data?.categories || []).map((c: any) => <option key={c.name} value={c.name}>{c.category_name}</option>)}
            </Select>
          </Field>
          <Field label="Content" hint="Headings, numbered steps, bold and pictures; the AI's Markdown draft opens formatted.">
            <div className="mb-1 flex justify-end">
              <button type="button" onClick={() => setPreview((p) => !p)} className="text-xs font-medium text-[var(--color-base)] hover:underline">
                {preview ? "Edit" : "Preview"}
              </button>
            </div>
            {preview ? (
              <div className="prose prose-sm min-h-[220px] max-w-none rounded-lg border border-slate-200 bg-white p-4">
                <RichView value={content} className="rte-sm"><div className="rte-content rte-sm"><ReactMarkdown remarkPlugins={[remarkGfm]}>{content || "_Empty._"}</ReactMarkdown></div></RichView>
              </div>
            ) : <RichEditor value={content} onChange={setContent} legacy="markdown" minHeight={300} />}
          </Field>
        </div>
      )}
    </Modal>
  );
}

/** The KB page's "To review" tab (owner #22: one Knowledge base entry; /helpdesk/kb?tab=review). */
export function ReviewQueue() {
  const [view, setView] = useQueryParam<View>("view", "review", ["review", "published", "skipped"]); // ?view=: Back/reload keep it
  const { data, loading, error, reload } = useHd<{ items: Item[]; counts: Record<View, number>; settings: Settings }>(
    `/helpdesk/kb/captured?view=${view}`);
  const { hasPermission } = usePermissions();
  const canAuthor = hasPermission("helpdesk:kb:author");
  const canManage = hasPermission("helpdesk:settings:manage");
  const [editing, setEditing] = useState<Item | null>(null);
  const [rejecting, setRejecting] = useState<Item | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const items = data?.items || [];
  const s = data?.settings;

  const retry = async (it: Item) => {
    setBusyId(it.id); setNote(null);
    const r = await hdCall("post", `/helpdesk/kb/captured/${it.id}/retry`);
    setBusyId(null);
    setNote(r.ok ? "Draft written: it is now under To review." : r.error || "The AI could not write the article.");
    reload();
  };
  // rd-forms: Approve (publish as the AI wrote it) and Discard straight from the card; Edit opens the review
  const approve = async (it: Item) => {
    const portal = it.status === "portal_review";
    if (!(await confirmDialog({ message: portal
      ? `Show “${it.article?.title}” to requesters on the portal? Agents already use it; you can still edit or archive it later.`
      : `Publish “${it.article?.title}” as written? Requesters can find it straight away; you can still edit or archive it later.`,
    confirmLabel: portal ? "Approve for portal" : "Approve & publish" }))) return;
    setBusyId(it.id); setNote(null);
    const r = await hdCall("post", `/helpdesk/kb/captured/${it.id}/publish`, {});
    setBusyId(null);
    setNote(r.ok ? "Published: requesters can now find it." : r.error || "Couldn't publish the draft.");
    reload();
  };
  const discard = async (it: Item) => {
    if (!(await confirmDialog({ message: it.status === "portal_review"
      ? "Discard this AI article? Agents stop seeing it and it is deleted; the ticket stays as it is."
      : "Discard this AI draft? The article is deleted; the ticket stays as it is.", confirmLabel: "Discard", danger: true }))) return;
    setBusyId(it.id); setNote(null);
    const r = await hdCall("post", `/helpdesk/kb/captured/${it.id}/discard`);
    setBusyId(null);
    setNote(r.ok ? "Draft discarded." : r.error || "Couldn't discard the draft.");
    reload();
  };

  return (
    <div className="space-y-3">
      <PageHeader icon={BookOpen} title="Knowledge base" subtitle="To review: AI drafts written when an agent resolves a ticket"
        actions={<>
          <RefreshBtn onClick={reload} loading={loading} />
          {canManage && s && <Btn icon={<Settings2 size={14} />} onClick={() => setSettingsOpen(true)}>Settings</Btn>}
        </>} />
      <KbTabs waiting={data?.counts?.review} />
      <HowThisWorks>
        When an agent resolves a ticket, the AI reads its subject, description, replies, internal notes, resolution
        and any linked problem&apos;s root cause, and writes a draft article: symptoms, cause, step-by-step fix, one of
        your categories and tags. Emails, phone numbers and the requester&apos;s name are removed before anything is
        sent to the AI and again before the draft is saved. The draft is linked to its ticket (you see it in the
        ticket&apos;s Knowledge card). In the recommended mode it is published for agents at once (marked Agents only)
        and waits here under To review until a KB author clicks Approve for portal, so requesters never see an unchecked
        article. In Draft for review mode nobody sees it until a KB author approves it. Either way you can Edit or Discard it. Trivial tickets (no agent reply, duplicates, codes you skip) are listed under
        Skipped with the reason; &quot;Capture anyway&quot; writes one on request. First connect an AI provider in Settings →
        AI, then choose the mode with Settings on this page.
      </HowThisWorks>
      {s && !s.ai && s.mode !== "off" && s.ai_note && <p className="text-[12px] text-amber-700">{s.ai_note}</p>}
      {s && (
        <p className="text-[12px] text-slate-500">
          Capture: <span className="font-medium text-slate-700">{MODES[s.mode] || s.mode}</span>
          {s.mode !== "off" && <> · needs {s.min_agent_replies} agent repl{s.min_agent_replies === 1 ? "y" : "ies"} or notes
            {s.skip_codes.length > 0 && <> · skips {s.skip_codes.join(", ")}</>}</>}
        </p>
      )}
      <div className="flex gap-1.5">
        {VIEWS.map((v) => (
          <button key={v.key} onClick={() => setView(v.key)}
            className={`rounded-full px-3 py-1 text-[12.5px] font-medium ${view === v.key ? "bg-[var(--color-base)] text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"}`}>
            {v.label}{data?.counts ? ` (${data.counts[v.key]})` : ""}
          </button>
        ))}
      </div>
      {note && <div className="rounded-md bg-slate-50 px-3 py-1.5 text-xs text-slate-600">{note}</div>}
      {error && <ErrorBanner msg={error} />}
      {loading && !data ? <Loading what="captured knowledge" /> : items.length === 0 ? (
        <Empty icon={Sparkles}
          title={view === "review" ? "No drafts waiting for review" : view === "published" ? "Nothing published from tickets yet" : "No skipped tickets"}
          hint={view === "review"
            ? (s?.mode === "off" ? "Capture is off: a settings manager can turn on “Draft for review” with Settings." :
              "Resolve a ticket that has an agent reply: its AI draft appears here within a minute.")
            : view === "published" ? "Publish a draft from To review and it is listed here." : "Tickets the AI skipped are listed here with the reason."} />
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {items.map((it) => (
            <div key={it.id} className="flex flex-col gap-2 rounded-xl border border-slate-200 bg-white p-4">
              <div className="flex items-start gap-2">
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-[var(--color-text)]">
                    {it.article ? (it.status === "published"
                      ? <Link href={`/helpdesk/kb/${encodeURIComponent(it.article.name)}`} className="hover:underline">{it.article.title}</Link>
                      : it.article.title) : (it.ticket.subject || `Ticket #${it.ticket.name}`)}
                  </div>
                  <Link href={`/helpdesk/tickets/${encodeURIComponent(it.ticket.name)}`}
                    className="mt-0.5 inline-flex items-center gap-1 text-xs text-[var(--color-base)] hover:underline">
                    <Ticket size={12} /> From ticket #{it.ticket.name}{it.ticket.resolution_code ? ` · ${it.ticket.resolution_code}` : ""}
                  </Link>
                </div>
                {it.status === "writing"
                  ? <span className="inline-flex items-center gap-1 text-xs text-slate-500"><Loader2 size={12} className="animate-spin" /> AI is writing</span>
                  : <Chip value={STATUS_LABEL[it.status] || it.status} />}
              </div>
              {it.reason && <p className="text-[12px] text-slate-500">{it.reason}</p>}
              {it.article?.excerpt && (
                <div className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2">
                  <div className="mb-0.5 text-[10.5px] font-bold uppercase tracking-wide text-slate-400">AI-drafted article</div>
                  <p className="m-0 line-clamp-4 text-[12.5px] text-slate-600" title={it.article.excerpt}>{it.article.excerpt}</p>
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] text-slate-500">
                {it.article?.category && <span className="rounded bg-slate-100 px-1.5 py-0.5">{it.article.category}</span>}
                {it.tags.map((t) => <span key={t} className="inline-flex items-center gap-0.5 rounded bg-sky-50 px-1.5 py-0.5 text-sky-700"><Tag size={10} />{t}</span>)}
                <span className="ml-auto">{timeAgo(it.created)}</span>
              </div>
              {it.status === "portal_review" && (
                <p className="m-0 text-[11.5px] text-slate-500">Published for agents. Requesters see it on the portal once a KB author approves it.</p>
              )}
              {canAuthor && (["review", "portal_review"].includes(it.status) || ["skipped", "failed", "discarded"].includes(it.status)) && (
                <div className="flex justify-end gap-2 pt-1">
                  {["review", "portal_review"].includes(it.status) ? <>
                    <Btn variant="danger" icon={<Trash2 size={14} />} disabled={busyId === it.id} onClick={() => discard(it)}>Discard</Btn>
                    <Btn icon={<Archive size={14} />} disabled={busyId === it.id} onClick={() => setRejecting(it)}
                      title="Archive it with a reason (kept, not deleted)">Reject</Btn>
                    <Btn icon={<Pencil size={14} />} disabled={busyId === it.id} onClick={() => setEditing(it)}>Edit</Btn>
                    <Btn variant="primary" icon={<CheckCircle2 size={14} />} busy={busyId === it.id} onClick={() => approve(it)}>
                      {it.status === "portal_review" ? "Approve for portal" : "Approve"}
                    </Btn>
                  </> : <Btn icon={<RotateCcw size={14} />} busy={busyId === it.id} onClick={() => retry(it)}>Capture anyway</Btn>}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      {editing && <ReviewModal item={editing} onClose={() => setEditing(null)}
        onDone={(msg) => { setEditing(null); setNote(msg); reload(); }} />}
      {rejecting && <RejectModal item={rejecting} onClose={() => setRejecting(null)}
        onDone={(msg) => { setRejecting(null); setNote(msg); reload(); }} />}
      {settingsOpen && s && <SettingsModal s={s} onClose={() => setSettingsOpen(false)}
        onSaved={() => { setSettingsOpen(false); setNote("Settings saved."); reload(); }} />}
    </div>
  );
}
