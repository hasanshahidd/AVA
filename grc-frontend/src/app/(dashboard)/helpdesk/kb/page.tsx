"use client";

/**
 * Agent Console — Knowledge base (list + authoring).
 *
 * Agents with helpdesk:kb:author can create/edit articles here (the list used to
 * be read-only — there was no authoring UI, so KB could only be filled via the
 * API). Content is Markdown (stored as-is, rendered with react-markdown on the
 * detail pages), so the editor is a Markdown textarea with a live preview — NOT
 * the HTML RichComposer used for ticket replies.
 */
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { useScrollRestore } from "../_scroll";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { BookOpen, Search, FileText, Eye, ThumbsUp, ThumbsDown, Pencil, Paperclip, X, FolderInput, FolderCog, ShieldCheck, CalendarClock } from "lucide-react";
import { Chip, PageHeader, RefreshBtn, Empty, ErrorBanner, Loading, timeAgo, useHd, authorLabel } from "../_ui";
import { Modal, Field, Input, Textarea, Select, Btn, NewBtn, hdCall } from "../_admin";
import { apiClient } from "@/lib/api";
import { KB_FILE_ACCEPT, KB_FILE_MAX_BYTES, KbFileChips, type KbFile, uploadKbFile } from "../_kbfiles";
import { MoveArticlesModal } from "./_move";
import { ManageCategoriesModal } from "./_categories";
import { HowThisWorks } from "../_how";
import { AiSuggest } from "../_ai_assist";
import { KbTabs } from "./_tabs";
import { ReviewQueue } from "./_review";
import { RichEditor } from "@/components/editor/RichEditor";
import { RichView } from "@/components/editor/RichView";
import { useOpenParam, useQueryParam } from "@/lib/useQueryParam";
import { usePermissions } from "@/hooks/usePermissions";

const STATUSES = ["Draft", "Published", "Archived"];

type Cat = { id: string; name: string };

function ComposeModal({ articleId, categories, onClose, onSaved }: {
  articleId: string | null; // null = new article
  categories: Cat[];
  onClose: () => void;
  onSaved: () => void;
}) {
  // id of the saved article — starts as the edited one; set after a create so
  // queued files can be uploaded and a retry saves (PUT) instead of re-creating.
  const [savedId, setSavedId] = useState<string | null>(articleId);
  const editing = !!savedId;
  const [title, setTitle] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [status, setStatus] = useState("Draft");
  const [content, setContent] = useState("");
  const [cats, setCats] = useState<Cat[]>(categories);
  const [newCat, setNewCat] = useState("");
  const [preview, setPreview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(!!articleId);
  const [err, setErr] = useState<string | null>(null);
  const [files, setFiles] = useState<KbFile[]>([]);     // stored on the article
  const [pending, setPending] = useState<File[]>([]);   // picked before the first save
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!articleId) return;
    (async () => {
      try {
        const res = await apiClient.get(`/helpdesk/articles/${encodeURIComponent(articleId!)}`);
        const a = res.data || {};
        setTitle(a.title || "");
        setContent(a.content || "");
        setStatus(a.status || "Draft");
        setCategoryId(a.category_id ? String(a.category_id) : "");
        setFiles(Array.isArray(a.attachments) ? a.attachments : []);
      } catch {
        setErr("Couldn't load the article to edit.");
      } finally {
        setLoading(false);
      }
    })();
  }, [articleId]);

  const addCategory = async () => {
    const name = newCat.trim();
    if (!name) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/kb/categories", { title: name });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Couldn't create the category."); return; }
    const id = String(r.data?.category || "");
    setCats((c) => [...c, { id, name }]);
    setCategoryId(id);
    setNewCat("");
  };

  const onPickFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-selecting the same file
    if (!file) return;
    const ext = file.name.toLowerCase().slice(file.name.lastIndexOf("."));
    if (!KB_FILE_ACCEPT.split(",").includes(ext)) { setErr(`File type not allowed. Permitted: ${KB_FILE_ACCEPT}`); return; }
    if (file.size > KB_FILE_MAX_BYTES) { setErr("File exceeds the 10 MB limit."); return; }
    setErr(null);
    if (!savedId) { setPending((p) => [...p, file]); return; } // uploaded right after Create
    setUploading(true);
    const r = await uploadKbFile(savedId, file);
    setUploading(false);
    if (r.ok && r.file) setFiles((f) => [...f, r.file!]); else setErr(r.error || "Couldn't attach that file.");
  };

  const removeFile = async (f: KbFile) => {
    if (!savedId) return;
    setErr(null);
    const r = await hdCall("delete", `/helpdesk/articles/${encodeURIComponent(savedId)}/attachments/${f.id}`);
    if (r.ok) setFiles((list) => list.filter((x) => x.id !== f.id));
    else setErr(r.error || "Couldn't remove that file.");
  };

  // An article created here (but kept open by a failed upload) must still refresh the list.
  const close = () => (savedId && savedId !== articleId ? onSaved() : onClose());

  const save = async () => {
    if (!title.trim()) { setErr("Give the article a title."); return; }
    if (status === "Published" && !content.trim()) { setErr("Published articles need content."); return; }
    setBusy(true); setErr(null);
    const body: any = { title: title.trim(), status, content };
    if (categoryId) body.category_id = Number(categoryId);
    const r = editing
      ? await hdCall("put", `/helpdesk/articles/${encodeURIComponent(savedId!)}`, body)
      : await hdCall("post", "/helpdesk/articles", body);
    if (!r.ok) { setBusy(false); setErr(r.error || "Couldn't save the article."); return; }
    const id = savedId || String(r.data?.article || "");
    setSavedId(id);
    // Upload files queued before the article existed; keep the dialog open on a failure.
    const failed: string[] = [];
    for (const file of pending) {
      const u = await uploadKbFile(id, file);
      if (u.ok && u.file) setFiles((f) => [...f, u.file!]); else failed.push(u.error || file.name);
    }
    setPending([]);
    setBusy(false);
    if (failed.length) { setErr(`Article saved, but some files weren't attached: ${failed.join("; ")}`); return; }
    onSaved();
  };

  return (
    <Modal open wide onClose={() => !busy && close()} title={editing ? "Edit article" : "New article"}
      footer={<>
        <Btn variant="ghost" onClick={close} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" onClick={save} busy={busy} disabled={loading}>{editing ? "Save" : "Create"}</Btn>
      </>}>
      {loading ? <Loading what="the article" /> : (
        <div className="flex flex-col gap-4">
          {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}
          <Field label="Title" required>
            <Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. How to reset your password" autoFocus />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Category" hint="Optional">
              <Select value={categoryId} onChange={(e) => setCategoryId(e.target.value)}>
                <option value="">(no category)</option>
                {cats.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </Select>
            </Field>
            <Field label="Status">
              <Select value={status} onChange={(e) => setStatus(e.target.value)}>
                {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
              </Select>
            </Field>
          </div>
          <div className="flex items-end gap-2">
            <div className="flex-1">
              <Field label="New category" hint="Creates it and selects it above">
                <Input value={newCat} onChange={(e) => setNewCat(e.target.value)} placeholder="Category name" />
              </Field>
            </div>
            <Btn variant="ghost" onClick={addCategory} disabled={busy || !newCat.trim()}>Add</Btn>
          </div>
          <AiSuggest form="kb_article" text={{ title, content }} fields={{ title: [title, setTitle], category: [categoryId, setCategoryId] }} />
          <Field label="Content" hint="Format with the ribbon: styles, lists, tables, pictures, links. Older Markdown articles open already formatted.">
            <div className="mb-1 flex justify-end">
              <button type="button" onClick={() => setPreview((p) => !p)} className="text-xs font-medium text-[var(--color-base)] hover:underline">
                {preview ? "Edit" : "Preview"}
              </button>
            </div>
            {preview ? (
              <div className="prose prose-sm max-w-none min-h-[220px] rounded-lg border border-slate-200 bg-white p-4">
                <RichView value={content} className="rte-sm"><div className="rte-content rte-sm"><ReactMarkdown remarkPlugins={[remarkGfm]}>{content || "_Nothing to preview yet._"}</ReactMarkdown></div></RichView>
              </div>
            ) : (
              <RichEditor value={content} onChange={setContent} legacy="markdown" minHeight={260} placeholder="Symptom, cause, then the step-by-step resolution…"
                uploadImage={savedId ? async (f) => { const r = await uploadKbFile(savedId, f); if (!r.ok || !r.file) throw new Error(r.error || "upload failed"); return `/api/helpdesk/attachments/${r.file.id}/download`; } : undefined} />
            )}
          </Field>
          {/* not <Field>: it is a <label>, and clicking its caption would fire the first file chip */}
          <div>
            <span className="mb-1 block text-[11.5px] font-semibold text-[#475569]">Attachments</span>
            <div className="flex flex-col gap-2">
              <KbFileChips files={files} onRemove={removeFile} onError={setErr} />
              {pending.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {pending.map((f, i) => (
                    <span key={`${f.name}-${i}`} className="inline-flex max-w-[18rem] items-center gap-1.5 rounded-md border border-dashed border-slate-300 bg-white px-2 py-1 text-xs text-slate-600">
                      <Paperclip size={12} className="shrink-0" />
                      <span className="truncate">{f.name}</span>
                      <span className="shrink-0 text-slate-400">uploads on save</span>
                      <button type="button" onClick={() => setPending((p) => p.filter((_, j) => j !== i))} aria-label={`Remove ${f.name}`}
                        className="grid h-5 w-5 shrink-0 place-items-center rounded text-slate-400 hover:bg-rose-50 hover:text-rose-600"><X size={12} /></button>
                    </span>
                  ))}
                </div>
              )}
              <div>
                <input ref={fileRef} type="file" className="hidden" accept={KB_FILE_ACCEPT} onChange={onPickFile} />
                <button type="button" onClick={() => fileRef.current?.click()} disabled={uploading || busy}
                  className="flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1 text-xs text-slate-500 hover:bg-slate-50 disabled:opacity-40">
                  <Paperclip size={13} /> {uploading ? "Uploading…" : "Attach file"}
                </button>
              </div>
            </div>
            <span className="mt-1 block text-[11px] text-[#94A3B8]">PDF, image, text, CSV, Word or Excel · 10 MB max each</span>
          </div>
        </div>
      )}
    </Modal>
  );
}

/** One Knowledge base page (owner #22): ?tab=review is the queue of AI drafts from resolved tickets. */
export default function KnowledgeBase() {
  const { hasPermission } = usePermissions();
  const [tab] = useQueryParam<string>("tab", "articles", ["articles", "review"]);
  return tab === "review" && hasPermission("helpdesk:kb:author") ? <ReviewQueue /> : <KnowledgeBasePage />;
}

function KnowledgeBasePage() {
  const { data, loading, error, reload } = useHd<any>("/helpdesk/articles");
  const catsRes = useHd<any>("/helpdesk/kb/categories");
  // the search is in the URL (?q=), like the other lists: Back from an article keeps it
  const [q, setQParam] = useQueryParam<string>("q", "");
  const setQ = (v: string) => setQParam(v || null, { replace: true });
  // r18: ?filter=due — controlled documents waiting for their reviewer or past their review date
  const [filter, setFilter] = useQueryParam<string>("filter", "all", ["all", "due"]);
  // the article being written is in the URL (?edit=<name> / ?edit=new; a ticket's
  // "Create KB article" lands on ?edit=<name>): Back closes the editor, reload reopens it
  const composeP = useOpenParam("edit");
  const compose = composeP.id ? { id: composeP.id === "new" ? null : composeP.id } : null;
  const [moving, setMoving] = useState(false);
  const [managing, setManaging] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, !loading); // Back from an article lands where the list was scrolled

  const allArticles: any[] = Array.isArray(data?.articles) ? data.articles : [];
  const dueCount = allArticles.filter((a) => a.due_for_review).length;
  const articles = filter === "due" ? allArticles.filter((a) => a.due_for_review) : allArticles;
  const categories: Cat[] = useMemo(
    () => (Array.isArray(catsRes.data?.categories) ? catsRes.data.categories : [])
      .map((c: any) => ({ id: String(c.name), name: c.category_name })),
    [catsRes.data],
  );

  const groups = useMemo(() => {
    const s = q.toLowerCase();
    const m = new Map<string, any[]>();
    articles.filter((a) => !s || [a.title, a.category, a.author].some((v) => (v || "").toLowerCase().includes(s)))
      .forEach((a) => { const c = a.category || "Uncategorized"; m.set(c, [...(m.get(c) || []), a]); });
    return Array.from(m.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  }, [articles, q]);

  const onSaved = () => { composeP.close(); reload(); catsRes.reload(); };

  return (
    <div ref={rootRef} className="space-y-3">
      <PageHeader icon={BookOpen} title="Knowledge base" subtitle={`${articles.length} article${articles.length === 1 ? "" : "s"}`}
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search articles…"
              className="w-72 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          {(dueCount > 0 || filter === "due") && (
            <button type="button" aria-pressed={filter === "due"} onClick={() => setFilter(filter === "due" ? null : "due", { replace: true })}
              title="Controlled documents waiting for their reviewer or past their review date"
              className={`inline-flex h-8 items-center gap-1.5 rounded-[9px] border px-3 text-[12.5px] font-semibold ${filter === "due"
                ? "border-amber-300 bg-amber-50 text-amber-800" : "border-[#E2E5EC] bg-white text-[#334155] hover:bg-[#F6F7FB]"}`}>
              <CalendarClock size={14} /> Due for review <span className="rounded-full bg-amber-100 px-1.5 text-[11px] text-amber-800">{dueCount}</span>
            </button>
          )}
          <RefreshBtn onClick={reload} loading={loading} />
          {allArticles.length > 1 && <Btn icon={<FolderInput size={14} />} onClick={() => setMoving(true)}>Move articles</Btn>}
          <Btn icon={<FolderCog size={14} />} onClick={() => setManaging(true)}>Categories</Btn>
          <NewBtn label="New article" onClick={() => composeP.open("new")} />
        </>} />
      <KbTabs />
      <HowThisWorks>
        Articles are grouped by category. Only Published articles reach requesters: they show in the portal Help
        articles page and as suggestions while someone types a new issue, so start with &quot;New article&quot;, write
        the fix in Markdown and set the status to Published. Draft keeps an article to agents; Archived retires it
        and drops its category. Use the pencil on a card to edit, &quot;Move articles&quot; to re-file several at once, and
        &quot;Categories&quot; to merge or delete categories.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="articles" /> : groups.length === 0 ? (
        filter === "due" && !q ? <Empty icon={CalendarClock} title="Nothing is due for review" hint="Controlled documents show here while they wait for their reviewer or once their review date has passed." /> :
        <Empty icon={BookOpen} title={q ? "No articles match this search" : "No articles yet"}
          hint={q ? "Try other words, or clear the search box." : 'Write your first one with "New article" and set it to Published so requesters can find it.'} />
      ) : (
        <div className="space-y-4">
          {groups.map(([cat, list]) => (
            <section key={cat}>
              <div className="mb-2 flex items-center gap-2">
                <h2 className="text-base font-semibold text-[var(--color-text)]">{cat}</h2>
                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500">{list.length}</span>
              </div>
              <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                {list.map((a) => (
                  <div key={a.name} className="relative rounded-xl border border-slate-200 bg-white transition hover:border-[var(--color-base)] hover:shadow-sm">
                    <Link href={`/helpdesk/kb/${encodeURIComponent(a.name)}`} className="block p-4">
                      <div className="flex items-start gap-3">
                        <FileText size={18} className="mt-0.5 shrink-0 text-slate-400" />
                        <div className="min-w-0 flex-1">
                          <div className="truncate pr-8 font-medium text-[var(--color-text)]">{a.title || a.name}</div>
                          <div className="mt-1 text-xs text-slate-500">{authorLabel(a.author)} · updated {timeAgo(a.modified)}</div>
                          <div className="mt-2 flex items-center gap-3 text-xs text-slate-400">
                            <span className="inline-flex items-center gap-1"><Eye size={12} />{a.views ?? 0}</span>
                            {(a.helpful > 0 || a.not_helpful > 0) && <>
                              <span className="inline-flex items-center gap-1 text-emerald-600"><ThumbsUp size={12} />{a.helpful}</span>
                              <span className="inline-flex items-center gap-1 text-slate-400"><ThumbsDown size={12} />{a.not_helpful}</span>
                            </>}
                            <Chip value={a.status || "Draft"} />
                            {a.controlled && <span title={a.review_state === "pending" ? "Controlled document: waiting for its reviewer" : "Controlled document: published only with its reviewer's approval"}
                              className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${a.due_for_review ? "bg-amber-50 text-amber-700" : "bg-[#005B96]/10 text-[#005B96]"}`}>
                              <ShieldCheck size={11} />{a.review_state === "pending" ? "In review" : a.due_for_review ? "Review due" : "Controlled"}</span>}
                            {a.visibility === "internal" && <span title="Requesters don't see it on the portal until a KB author approves it" className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-700">Agents only</span>}
                          </div>
                        </div>
                      </div>
                    </Link>
                    <button type="button" onClick={() => composeP.open(String(a.name))} title="Edit article"
                      className="absolute right-2 top-2 grid h-7 w-7 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-[var(--color-base)]">
                      <Pencil size={14} />
                    </button>
                  </div>
                ))}
              </div>
            </section>
          ))}
        </div>
      )}
      {compose && <ComposeModal key={composeP.id} articleId={compose.id} categories={categories} onClose={composeP.close} onSaved={onSaved} />}
      {managing && <ManageCategoriesModal onClose={() => setManaging(false)} onChanged={() => { reload(); catsRes.reload(); }} />}
      {moving && <MoveArticlesModal articles={allArticles} onClose={() => setMoving(false)} onMoved={() => { setMoving(false); reload(); catsRes.reload(); }} />}
    </div>
  );
}
