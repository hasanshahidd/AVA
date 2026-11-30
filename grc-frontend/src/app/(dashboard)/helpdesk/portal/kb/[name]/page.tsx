"use client";

/**
 * Requester portal — single Knowledge Base article (read).
 *
 * Reads the requester-safe GET /helpdesk/portal/kb/{name} (gated
 * helpdesk:requests:view_own; get_article's non-agent gate means a requester
 * only ever reads a Published article's body — Draft/Archived -> 403, cross-tenant
 * -> 404). Body is author-written HTML from the same tenant, rendered with prose.
 */
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import { RichView } from "@/components/editor/RichView";
import remarkGfm from "remark-gfm";
import { ArrowLeft, BookOpen, ThumbsDown, ThumbsUp } from "lucide-react";
import { ErrorBanner, Loading, useHd } from "../../../_ui";
import { KbAttachments } from "../../../_kbfiles";
import { hdCall } from "../../../_admin";
import { HowThisWorks } from "../../../_how";
import { BackLink } from "../../../_back";
import { fmtDate as fmtDay, toDate } from "../../../_dates";

const fmtDate = (v?: string | null) =>
  (toDate(v) ? fmtDay(v) : null);

export default function PortalKbArticle() {
  const params = useParams();
  const name = decodeURIComponent(String(params.name));
  const { data: a, loading, error } = useHd<any>(`/helpdesk/portal/kb/${encodeURIComponent(name)}`);

  if (loading) return <div className="p-6"><Loading what="the article" /></div>;
  if (!a || error) {
    return (
      <div className="w-full space-y-3">
        <BackLink fallback="/helpdesk/portal/kb" label="Knowledge Base" className="inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-700"><ArrowLeft size={15} /></BackLink>
        {error ? <ErrorBanner msg={error} /> : <div className="mt-10 text-center text-slate-500">We couldn't find that article.</div>}
      </div>
    );
  }

  return (
    <div className="flex w-full flex-col gap-3 text-[#0F172A]">
      <BackLink fallback="/helpdesk/portal/kb" label="Knowledge Base" className="inline-flex items-center gap-1.5 text-xs text-slate-400 hover:text-slate-600"><ArrowLeft size={13} /></BackLink>
      <div>
        {a.category_name && (
          <div className="mb-1 inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-[#005B96]">
            <BookOpen size={13} /> {a.category_name}
          </div>
        )}
        <h1 className="text-xl font-semibold text-[#0F172A]">{a.title || `Article ${name}`}</h1>
        {fmtDate(a.modified) && <p className="mt-1 text-xs text-slate-400">Updated {fmtDate(a.modified)}</p>}
      </div>
      <HowThisWorks id="portal-kb-article">
        Follow the steps in this article in order. Files the team attached are listed below it. When you are done, tell
        us whether it helped with Yes or No; the team sees these votes and uses them to improve the article. If it
        didn't solve your problem, use Report an issue at the bottom.
      </HowThisWorks>
      {/* r13: no typography plugin, so Markdown ("## Purpose", "**Remediation**") gets the editor's document styles */}
      <article className="rounded-xl border border-[#EEF1F5] bg-white p-4">
        <RichView value={a.content} className="rte-sm"><div className="rte-content rte-sm"><ReactMarkdown remarkPlugins={[remarkGfm]}>{a.content || "_No content yet._"}</ReactMarkdown></div></RichView>
      </article>
      <KbAttachments files={a.attachments} />
      <Helpful name={name} initial={a.feedback || 0} />
      <div className="flex items-center justify-between rounded-xl border border-slate-200 bg-[#F9FAFC] p-4">
        <span className="text-sm text-slate-600">Didn't solve it?</span>
        <Link href="/helpdesk/portal/report" className="text-sm font-medium text-[#005B96] hover:underline">Report an issue</Link>
      </div>
    </div>
  );
}

/** "Was this helpful?" — 1 = yes, 2 = no (HDArticleFeedback); clicking again clears it. */
function Helpful({ name, initial }: { name: string; initial: number }) {
  const [vote, setVote] = useState(initial);
  const [err, setErr] = useState(false);
  useEffect(() => setVote(initial), [initial]);
  const send = async (v: number) => {
    const next = vote === v ? 0 : v;
    const r = await hdCall("post", `/helpdesk/portal/kb/${encodeURIComponent(name)}/feedback`, { feedback: next });
    setErr(!r.ok);
    if (r.ok) setVote(next);
  };
  const btn = (v: number, label: string, Icon: typeof ThumbsUp) => (
    <button onClick={() => send(v)} aria-pressed={vote === v}
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs ${vote === v ? "border-[#005B96] bg-[#005B96]/10 text-[#005B96]" : "border-slate-200 text-slate-600 hover:border-[#005B96]/50"}`}>
      <Icon size={13} /> {label}
    </button>
  );
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-4 text-sm text-slate-600">
      <span className="mr-1">{vote ? "Thanks for the feedback." : "Was this article helpful?"}</span>
      {btn(1, "Yes", ThumbsUp)}
      {btn(2, "No", ThumbsDown)}
      {err && <span className="text-xs text-rose-600">Couldn't save that, please try again.</span>}
    </div>
  );
}
