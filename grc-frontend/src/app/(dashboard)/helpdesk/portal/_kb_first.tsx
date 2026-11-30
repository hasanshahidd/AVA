"use client";

/**
 * Knowledge base first (rd-portal): while a requester describes a problem or a need, the best published
 * help article is shown before anything else: "This might already be solved: <title>", with Open (read it
 * here, without leaving the form) and "This solved it" (counts as helpful and ends the flow, no ticket).
 * Ranked by POST /helpdesk/portal/kb/suggest (public articles only, above a strict shared-terms floor; AI when
 * connected, else words), the page's own title match until it answers. The line under the title is the
 * article's own first sentence. Private file: not a route.
 */
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { BookOpen, CheckCircle2, ExternalLink, FileText, Lightbulb } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { RichView } from "@/components/editor/RichView";
import { useHd } from "../_ui";
import { Btn, hdCall } from "../_admin";
import { Drawer } from "../_kit";
import { matchArticles } from "../_kb_match";
import { useAiKbSuggestions } from "./_kb_suggest";

/** summary: the article's own first sentence (server-side); no AI-written line is ever shown to a requester. */
export type KbRef = { name: string; title: string; category?: string | null; summary?: string | null };

/** The best articles for `text` (published only, server-side). */
export function useKbMatches(text: string): KbRef[] {
  const kb = useHd<{ articles: KbRef[] }>("/helpdesk/portal/kb");
  const plain = text.replace(/<[^>]+>/g, " ");
  const words = useMemo(() => matchArticles(plain, Array.isArray(kb.data?.articles) ? kb.data!.articles : []), [plain, kb.data]);
  return useAiKbSuggestions<KbRef>(plain, words);
}

export function KbFirst({ matches, onSolved }: { matches: KbRef[]; onSolved: (a: KbRef) => void }) {
  const [open, setOpen] = useState<KbRef | null>(null);
  if (!matches.length) return null;
  const [top, ...more] = matches;
  return (
    <section aria-live="polite" className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4">
      <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-emerald-800">
        <Lightbulb size={13} /> This might already be solved
      </div>
      <div className="mt-1.5 flex items-start gap-2.5">
        <FileText size={18} className="mt-0.5 shrink-0 text-emerald-700" />
        <div className="min-w-0 flex-1">
          <div className="text-[14px] font-semibold text-[#0F172A]">{top.title}</div>
          {top.summary && <div className="text-[12px] text-[#475569]">{top.summary}</div>}
        </div>
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <Btn icon={<BookOpen size={14} />} onClick={() => setOpen(top)}>Open</Btn>
        <SolvedBtn article={top} onSolved={onSolved} />
      </div>
      {more.length > 0 && (
        <div className="mt-3 border-t border-emerald-200/70 pt-2">
          <div className="mb-1 text-[11px] font-semibold text-[#64748B]">Other articles</div>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {more.slice(0, 3).map((a) => (
              <li key={a.name}>
                <button type="button" onClick={() => setOpen(a)} className="text-left text-[12.5px] text-[#005B96] hover:underline">{a.title}</button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {open && <ArticleDrawer article={open} onClose={() => setOpen(null)} onSolved={(a) => { setOpen(null); onSolved(a); }} />}
    </section>
  );
}

function SolvedBtn({ article, onSolved }: { article: KbRef; onSolved: (a: KbRef) => void }) {
  const [busy, setBusy] = useState(false);
  return (
    <Btn variant="primary" busy={busy} icon={<CheckCircle2 size={14} />} title="Ends here: nothing is sent to the support team"
      onClick={async () => {
        setBusy(true);
        await hdCall("post", `/helpdesk/portal/kb/${encodeURIComponent(article.name)}/feedback`, { feedback: 1 }); // a vote; never blocks
        setBusy(false);
        onSolved(article);
      }}>
      This solved it
    </Btn>
  );
}

/** Read an article without leaving the form (the form and its answers stay underneath). */
function ArticleDrawer({ article, onClose, onSolved }: { article: KbRef; onClose: () => void; onSolved: (a: KbRef) => void }) {
  const { data, loading, error } = useHd<any>(`/helpdesk/portal/kb/${encodeURIComponent(article.name)}`);
  useEffect(() => { document.getElementById("kb-drawer-body")?.scrollTo(0, 0); }, [article.name]);
  return (
    <Drawer title={data?.title || article.title} subtitle={data?.category_name || article.category || "Help article"} onClose={onClose}
      footer={<>
        <Link href={`/helpdesk/portal/kb/${encodeURIComponent(article.name)}`} target="_blank"
          className="mr-auto inline-flex items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline">
          Open in a new tab <ExternalLink size={13} />
        </Link>
        <Btn onClick={onClose}>Back to my form</Btn>
        <SolvedBtn article={article} onSolved={onSolved} />
      </>}>
      <div id="kb-drawer-body">
        {loading ? <p className="text-[13px] text-slate-400">Loading the article…</p>
          : error || !data ? <p className="text-[13px] text-slate-500">This article can&apos;t be opened right now. Carry on with your form.</p>
          : <RichView value={data.content || ""} className="rte-sm"><div className="rte-content rte-sm"><ReactMarkdown remarkPlugins={[remarkGfm]}>{data.content || ""}</ReactMarkdown></div></RichView>}
      </div>
    </Drawer>
  );
}

/** Shown instead of the form after "This solved it". */
export function SolvedScreen({ article, again }: { article: KbRef; again: () => void }) {
  return (
    <div className="mx-auto flex max-w-lg flex-col items-center gap-4 py-16 text-center">
      <div className="grid h-14 w-14 place-items-center rounded-full bg-emerald-50 text-emerald-600"><CheckCircle2 size={30} /></div>
      <h1 className="m-0 text-xl font-semibold text-[#0F172A]">Glad that sorted it</h1>
      <p className="m-0 text-[13.5px] text-[#64748B]">
        “{article.title}” solved it, so nothing was sent to the support team. Thanks for letting us know: it helps
        other people find the same answer.
      </p>
      <div className="flex flex-wrap justify-center gap-2">
        <Link href="/helpdesk/portal"><Btn variant="primary">Back to Self-service</Btn></Link>
        <Btn onClick={again}>It came back: continue my form</Btn>
      </div>
    </div>
  );
}
