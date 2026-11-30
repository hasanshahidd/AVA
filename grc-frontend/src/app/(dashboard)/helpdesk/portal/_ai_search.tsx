"use client";

/**
 * Requester portal AI (ai-rest):
 *  - <AiKbResults q>: the Help / Knowledge base search, ranked by POST /helpdesk/portal/kb/search (AI when the
 *    tenant has it, else keyword over titles and content). Published articles only, server-side.
 *  - <SimilarResolved text>: on "Report an issue", POST /helpdesk/portal/similar-resolved: your own resolved
 *    requests and the team's known issues like what you're typing, and how they were fixed. Never anyone
 *    else's request or an internal note (the server only reads those two sources).
 * Both debounce 800 ms, cancel the call in flight on a newer keystroke and give up after 12 s.
 * Private file: not a route.
 */
import Link from "next/link";
import { useEffect, useState } from "react";
import { CheckCircle2, FileText, Lightbulb, Sparkles } from "lucide-react";
import { apiClient } from "@/lib/api";
import { timeAgo } from "../_ui";

const DEBOUNCE_MS = 800;
const TIMEOUT_MS = 12_000;
const MIN_CHARS = 4;

function usePortalAi<T>(path: string, text: string): { data: T | null; busy: boolean } {
  const [data, setData] = useState<T | null>(null);
  const [busy, setBusy] = useState(false);
  const q = text.trim().slice(0, 4000);
  useEffect(() => {
    if (q.length < MIN_CHARS) { setData(null); setBusy(false); return; }
    const ctl = new AbortController();
    const timer = setTimeout(async () => {
      setBusy(true);
      try {
        setData((await apiClient.post(path, { text: q }, { signal: ctl.signal, timeout: TIMEOUT_MS })).data as T);
      } catch { /* cancelled, slow or failed: keep what was shown */ }
      if (!ctl.signal.aborted) setBusy(false);
    }, DEBOUNCE_MS);
    return () => { clearTimeout(timer); ctl.abort(); };
  }, [path, q]);
  return { data, busy };
}

type Article = { name: string; title: string; category?: string | null; summary?: string | null };
type Search = { articles: Article[]; ai: boolean; configured: boolean; note: string };

/** Best matches for the portal KB search box (shown above the topic list while the person types). */
export function AiKbResults({ q }: { q: string }) {
  const { data, busy } = usePortalAi<Search>("/helpdesk/portal/kb/search", q);
  if (q.trim().length < MIN_CHARS) return null;
  return (
    <section className="rounded-xl border border-[#BAE0F3] bg-[#F0F8FD] p-4" aria-live="polite">
      <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-[#005B96]">
        <Sparkles size={14} /> Best matches {data?.ai ? "(ranked by AI)" : data ? "(matched by words)" : ""}
        {busy && <span className="font-normal text-slate-500">· searching…</span>}
      </div>
      {data && !data.configured && <p className="m-0 mb-2 text-[11.5px] text-[#94A3B8]">{data.note}</p>}
      {!data?.articles?.length ? (
        <p className="m-0 text-sm text-slate-600">{busy || !data ? "Looking for articles that answer this…" : "No article answers that yet. Try other words, or report an issue below."}</p>
      ) : (
        <ul className="m-0 flex list-none flex-col gap-2 p-0">
          {data.articles.map((a) => (
            <li key={a.name}>
              <Link href={`/helpdesk/portal/kb/${encodeURIComponent(a.name)}`} className="group inline-flex items-start gap-2 text-sm text-[#0F172A]">
                <FileText size={15} className="mt-0.5 shrink-0 text-[#005B96]" />
                <span>
                  <span className="font-medium group-hover:text-[#005B96] group-hover:underline">{a.title || a.name}</span>
                  {a.category && <span className="ml-1.5 text-xs text-slate-500">{a.category}</span>}
                  {a.summary && <span className="block text-xs text-slate-500">{a.summary}</span>}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

type Similar = { kind: "own" | "known"; name: string | null; subject: string; fix: string; resolved_at: string | null; reason?: string };

/** "Fixed before": your own resolved requests and known issues like the one being reported. */
export function SimilarResolved({ text }: { text: string }) {
  const { data } = usePortalAi<{ items: Similar[]; ai: boolean }>("/helpdesk/portal/similar-resolved", text);
  if (!data?.items?.length) return null;
  return (
    <div className="rounded-xl border border-emerald-200 bg-emerald-50/60 p-4" aria-live="polite">
      <div className="mb-1 inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-800">
        <CheckCircle2 size={14} /> This was fixed before{data.ai ? " (matched by AI)" : ""}
      </div>
      <p className="m-0 mb-2 text-[11.5px] text-slate-500">
        From your own resolved requests and the team&apos;s known issues. Nobody else&apos;s requests are shown.
      </p>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {data.items.map((s, i) => (
          <li key={s.name || `k${i}`} className="rounded-lg bg-white px-3 py-2 text-sm shadow-[0_0_0_1px_#E2E5EC]">
            <div className="flex flex-wrap items-center gap-x-2 text-[#0F172A]">
              {s.kind === "own" && s.name ? (
                <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(s.name)}`} className="font-medium hover:text-[#005B96] hover:underline">
                  Your request #{s.name}: {s.subject}
                </Link>
              ) : (
                <span className="inline-flex items-center gap-1 font-medium"><Lightbulb size={13} className="text-amber-600" /> Known issue: {s.subject}</span>
              )}
              {s.resolved_at && <span className="text-xs text-slate-500">resolved {timeAgo(s.resolved_at)}</span>}
            </div>
            <div className="mt-0.5 text-[12.5px] text-slate-700"><span className="text-slate-500">{s.kind === "own" ? "How it was fixed: " : "What to do: "}</span>{s.fix}</div>
            {s.reason && <div className="text-[11.5px] text-slate-500">{s.reason}</div>}
          </li>
        ))}
      </ul>
    </div>
  );
}
