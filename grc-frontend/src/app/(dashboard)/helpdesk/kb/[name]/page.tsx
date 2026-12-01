"use client";

/**
 * Agent Console — single Knowledge base article (read).
 *
 * Reads GET /helpdesk/articles/{name} (gated helpdesk:tickets:view). Agents may
 * read Draft/Archived as well as Published. Body is author-written HTML from the
 * same tenant, rendered with prose.
 */
import { Suspense } from "react";
import { useParams } from "next/navigation";
import ReactMarkdown from "react-markdown";
import { RichView } from "@/components/editor/RichView";
import remarkGfm from "remark-gfm";
import { ArrowLeft, BookOpen, Eye, ThumbsDown, ThumbsUp } from "lucide-react";
import { Chip, ErrorBanner, Loading, useHd, authorLabel } from "../../_ui";
import { KbAttachments } from "../../_kbfiles";
import { HowThisWorks } from "../../_how";
import { BackLink } from "../../_back";
import { fmtDate as fmtDay, toDate } from "../../_dates";
import { useQueryParam } from "@/lib/useQueryParam";
import { ArticleHistory } from "./_history";
import { ReviewCard } from "./_governance";

const fmtDate = (v?: string | null) =>
  (toDate(v) ? fmtDay(v) : null);

export default function KbArticlePage() {
  return <Suspense fallback={<div className="p-6"><Loading what="the article" /></div>}><KbArticle /></Suspense>;
}

function KbArticle() {
  const params = useParams();
  const name = decodeURIComponent(String(params.name));
  const { data: a, loading, error, reload } = useHd<any>(`/helpdesk/articles/${encodeURIComponent(name)}`);
  // r18: ?view=history is the article's version history (Back keeps it)
  const [view, setView] = useQueryParam<string>("view", "article", ["article", "history"]);
  const { data: stats } = useHd<{ likes: number; dislikes: number }>(`/helpdesk/articles/${encodeURIComponent(name)}/stats`);

  if (loading) return <div className="p-6"><Loading what="the article" /></div>;
  if (!a || error) {
    return (
      <div className="w-full space-y-3">
        <BackLink fallback="/helpdesk/kb" label="Knowledge base" className="inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-700"><ArrowLeft size={15} /></BackLink>
        {error ? <ErrorBanner msg={error} /> : <div className="mt-10 text-center text-slate-500">Article not found.</div>}
      </div>
    );
  }

  return (
    <div className="flex w-full flex-col gap-3 text-[var(--color-text)]">
      <BackLink fallback="/helpdesk/kb" label="Knowledge base" className="inline-flex items-center gap-1.5 text-xs text-slate-400 hover:text-slate-600"><ArrowLeft size={13} /></BackLink>
      <div className="flex items-start justify-between gap-3">
        <div>
          {a.category_name && (
            <div className="mb-1 inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-[var(--color-base)]">
              <BookOpen size={13} /> {a.category_name}
            </div>
          )}
          <h1 className="text-xl font-semibold text-[var(--color-text)]">{a.title || `Article ${name}`}</h1>
          <p className="mt-1 text-xs text-slate-400">
            {authorLabel(a.author)}
            {fmtDate(a.modified) ? ` · updated ${fmtDate(a.modified)}` : ""}
          </p>
          <div className="mt-2 flex items-center gap-3 text-xs text-slate-400">
            <span className="inline-flex items-center gap-1"><Eye size={12} />{a.views ?? 0}</span>
            <span className="inline-flex items-center gap-1" title="Readers who found it helpful"><ThumbsUp size={12} />{stats?.likes ?? 0}</span>
            <span className="inline-flex items-center gap-1" title="Readers who did not"><ThumbsDown size={12} />{stats?.dislikes ?? 0}</span>
          </div>
        </div>
        <Chip value={a.status || "Draft"} />
      </div>
      {a.governance && <ReviewCard name={name} status={a.status || "Draft"} gov={a.governance} onChanged={reload} />}
      <div className="flex gap-1 border-b border-slate-200" role="tablist">
        {(["article", "history"] as const).map((v) => (
          <button key={v} type="button" role="tab" aria-selected={view === v} onClick={() => setView(v, { replace: true })}
            className={`border-b-2 px-3 pb-2 text-[13px] font-medium ${view === v ? "border-[var(--color-base)] text-[var(--color-base)]" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
            {v === "article" ? "Article" : `History${a.governance?.version ? ` (${a.governance.version})` : ""}`}
          </button>
        ))}
      </div>
      <HowThisWorks>
        This is the agent view of one knowledge article. Agents see Draft and Archived articles too; requesters only see
        Published ones in the portal. The eye and thumb counts are reader views and helpful / not helpful votes. To change the text,
        category or status, go back to the Knowledge base list and use Edit on this article. History lists every saved
        version: compare any two, or restore an older one (that saves it as a new version).
      </HowThisWorks>
      {view === "history" ? <ArticleHistory name={name} onRestored={reload} /> : <>
      {/* qa7 #11: no typography plugin here, so Markdown gets the editor's document styles too (numbered steps) */}
      <article className="max-w-none rounded-xl border border-slate-200 bg-white p-4">
        <RichView value={a.content} className="rte-sm"><div className="rte-content rte-sm"><ReactMarkdown remarkPlugins={[remarkGfm]}>{a.content || "_No content yet._"}</ReactMarkdown></div></RichView>
      </article>
      <KbAttachments files={a.attachments} />
      </>}
    </div>
  );
}
