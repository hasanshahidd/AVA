"use client";

/**
 * Known issues on the requester portal (r18): problems the support team has confirmed and published, each with
 * its affected service, the workaround and when it was last updated. They leave the portal when the problem is
 * fixed. The home page lists them; the report form shows a matching one before the requester submits.
 *   GET  /helpdesk/portal/known-issues
 *   POST /helpdesk/portal/known-issues/match {text}
 * Private file: not a route.
 */
import { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { RichView } from "@/components/editor/RichView";
import { apiClient } from "@/lib/api";
import { timeAgo, useHd } from "../_ui";

export type KnownIssue = { id: number; title: string; service?: string | null; workaround: string; updated?: string | null };

const DEBOUNCE_MS = 600;

function Issue({ i }: { i: KnownIssue }) {
  return (
    <li className="rounded-lg border border-amber-200 bg-white px-3 py-2">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="text-[13.5px] font-semibold text-[#0F172A]">{i.title}</span>
        {i.service && <span className="text-[11.5px] text-[#64748B]">{i.service}</span>}
        {i.updated && <span className="ml-auto text-[11px] text-[#94A3B8]">Updated {timeAgo(i.updated)}</span>}
      </div>
      <div className="mt-1 text-[12.5px] text-[#334155]">
        <div className="text-[11px] font-semibold text-[#64748B]">Workaround</div>
        <RichView value={i.workaround} className="rte-sm"><div className="rte-content rte-sm"><ReactMarkdown remarkPlugins={[remarkGfm]}>{i.workaround}</ReactMarkdown></div></RichView>
      </div>
    </li>
  );
}

function IssueBox({ title, sub, issues }: { title: string; sub: string; issues: KnownIssue[] }) {
  return (
    <section aria-live="polite" className="rounded-xl border border-amber-200 bg-amber-50/60 p-3">
      <div className="mb-2 flex items-center gap-1.5 text-[12px] font-bold uppercase tracking-wider text-amber-800"><AlertTriangle size={14} /> {title}</div>
      <p className="m-0 mb-2 text-[12px] text-amber-900/80">{sub}</p>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">{issues.map((i) => <Issue key={i.id} i={i} />)}</ul>
    </section>
  );
}

/** Portal home: every active known issue (nothing when there are none). */
export function KnownIssuesPanel() {
  const { data } = useHd<{ issues: KnownIssue[] }>("/helpdesk/portal/known-issues");
  const issues = data?.issues || [];
  if (!issues.length) return null;
  return <IssueBox title="Known issues" sub="The support team is already working on these. Try the workaround while you wait." issues={issues} />;
}

/** Report form: the known issues that match what the requester is typing. */
export function KnownIssueMatch({ text }: { text: string }) {
  const [hits, setHits] = useState<KnownIssue[]>([]);
  const q = text.replace(/<[^>]+>/g, " ").trim().slice(0, 4000);
  useEffect(() => {
    if (q.length < 4) { setHits([]); return; }
    const ctl = new AbortController();
    const timer = setTimeout(() => {
      apiClient.post("/helpdesk/portal/known-issues/match", { text: q }, { signal: ctl.signal })
        .then((r) => setHits(Array.isArray(r.data?.issues) ? r.data.issues : []))
        .catch(() => { /* cancelled or failed: nothing extra is shown */ });
    }, DEBOUNCE_MS);
    return () => { clearTimeout(timer); ctl.abort(); };
  }, [q]);
  if (!hits.length) return null;
  return <IssueBox title="This may be a known issue" sub="We already know about this and are fixing it. You can still report it below if it isn't the same."
    issues={hits} />;
}
