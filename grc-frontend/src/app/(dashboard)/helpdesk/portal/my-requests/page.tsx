"use client";

/**
 * Requester portal — "My requests" (rd-portal redesign).
 *
 * Only the signed-in user's own requests (GET /helpdesk/portal/my-requests: raised_by is fixed server-side).
 * Count tiles that filter the list (every number = the rows it opens), status chips in plain words, the
 * priority, what the team is aiming for next (first reply, then the fix), the approval and a Rate action on
 * resolved requests. Filter and search live in the URL (?status=&q=), so Back and reload keep them.
 */
import Link from "next/link";
import { Suspense, useMemo } from "react";
import { useRouter } from "next/navigation";
import { Inbox, ListTodo, MessageSquareText, Plus, Search, X } from "lucide-react";
import { useQueryParam } from "@/lib/useQueryParam";
import { ErrorBanner, Loading, slaNotApplicable, slaState, timeAgo, useHd } from "../../_ui";
import { Btn } from "../../_admin";
import { EmptyCta, KpiStrip, KpiTile } from "../../_kit";
import { HowThisWorks } from "../../_how";
import { fmtDateTime } from "../../_dates";
import { BUCKET_LABEL, PortalPage, StatusChip, bucketOf } from "../_portal_ui";
import { Stars, canRate, starIndex, useRatingScale } from "./_rate";

const FILTERS = [
  { v: "all", l: "All" }, { v: "open", l: "Open" }, { v: "awaiting", l: BUCKET_LABEL.awaiting }, { v: "approval", l: BUCKET_LABEL.approval },
  { v: "resolved", l: "Resolved" }, { v: "torate", l: "To rate" }, { v: "closed", l: "Closed" },
] as const;
type F = (typeof FILTERS)[number]["v"];
const KEYS = FILTERS.map((f) => f.v) as readonly F[];

const isOpen = (t: any) => !["resolved", "closed"].includes(bucketOf(t));
const toRate = (t: any) => !!t.to_rate; // the server's one rule, shared with the portal home
const MATCH: Record<F, (t: any) => boolean> = {
  all: () => true, open: isOpen, awaiting: (t) => bucketOf(t) === "awaiting", approval: (t) => bucketOf(t) === "approval",
  resolved: (t) => bucketOf(t) === "resolved", torate: toRate, closed: (t) => bucketOf(t) === "closed",
};
const PRIO: Record<string, string> = { P1: "bg-red-100 text-red-700", P2: "bg-orange-100 text-orange-700", P3: "bg-amber-100 text-amber-700", P4: "bg-sky-100 text-sky-700", P5: "bg-slate-100 text-slate-600" };
const APPROVAL: Record<string, [string, string]> = {
  approved: ["Approved", "text-emerald-700"], rejected: ["Not approved", "text-rose-600"],
  pending: ["Waiting", "text-amber-700"], pending_approval: ["Waiting", "text-amber-700"], draft: ["Waiting", "text-amber-700"],
};

export default function MyRequestsPage() {
  return <Suspense fallback={<Loading what="your requests" />}><MyRequests /></Suspense>;
}

function MyRequests() {
  const { data, loading, error } = useHd<{ tickets: any[] }>("/helpdesk/portal/my-requests");
  const all = useMemo(() => data?.tickets || [], [data]);
  const scale = useRatingScale();
  const router = useRouter();
  const [status, setStatus] = useQueryParam<F>("status", "all", KEYS);
  const [q, setQ] = useQueryParam<string>("q", "", (v) => v.length <= 120);
  const n = (f: F) => all.filter(MATCH[f]).length;
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase().replace(/^#/, "");
    return all.filter((t) => MATCH[status](t) && (!needle || [t.subject, t.name].some((v) => String(v || "").toLowerCase().includes(needle))));
  }, [all, status, q]);
  const open = (t: any) => router.push(`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`);

  return (
    <PortalPage icon={ListTodo} title="My requests" subtitle="Everything you've reported or asked for, and only yours."
      actions={<>
        <Link href="/helpdesk/portal/request"><Btn icon={<Plus size={14} />}>Request something</Btn></Link>
        <Link href="/helpdesk/portal/report"><Btn variant="primary" icon={<MessageSquareText size={14} />}>Report an issue</Btn></Link>
      </>}>
      <HowThisWorks>
        This list shows only your own requests. The tiles count them by where they are; click one to show exactly
        those. Received and In progress mean the team has it; Awaiting your reply means we asked you something;
        Resolved means we think it&apos;s fixed. “Next” is what the team is aiming for: the first reply while nobody
        has answered yet, then the fix. Open a request to read replies, answer, add files or cancel it. Once it&apos;s
        resolved, press Rate to tell the team how they did; your comment goes to them.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}

      <KpiStrip>
        <KpiTile label="Open" value={loading ? "…" : n("open")} sub="not resolved yet" hint="Show every request that isn't resolved or closed" onClick={() => setStatus("open")} />
        <KpiTile label={BUCKET_LABEL.awaiting} value={loading ? "…" : n("awaiting")} tone={n("awaiting") ? "warn" : "default"} sub="the team asked you something" hint="Show the requests waiting for your answer" onClick={() => setStatus("awaiting")} />
        <KpiTile label={BUCKET_LABEL.approval} value={loading ? "…" : n("approval")} sub="before work starts" hint="Show the requests waiting for an approver" onClick={() => setStatus("approval")} />
        <KpiTile label="To rate" value={loading ? "…" : n("torate")} tone={n("torate") ? "good" : "default"} sub="resolved, not rated yet" hint="Show the resolved requests you haven't rated" onClick={() => setStatus("torate")} />
      </KpiStrip>

      <div className="rounded-xl border border-[#E2E5EC] bg-white">
        <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-2.5">
          {FILTERS.map((f) => (
            <button key={f.v} type="button" onClick={() => setStatus(f.v)} aria-pressed={status === f.v} title={`Show ${f.l.toLowerCase()} requests`}
              className={`rounded-full px-3 py-1 text-[12.5px] font-medium ${status === f.v ? "bg-[#005B96] text-white" : "bg-[#EEF1F5] text-[#475569] hover:bg-[#E2E5EC]"}`}>
              {f.l} <span className={status === f.v ? "text-white/80" : "text-[#94A3B8]"}>{n(f.v)}</span>
            </button>
          ))}
          <div className="relative ml-auto w-full sm:w-64">
            <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
            <input value={q} onChange={(e) => setQ(e.target.value || null, { replace: true })} aria-label="Search my requests" placeholder="Search title or number…"
              className="h-8 w-full rounded-[9px] border border-[#E2E5EC] bg-white pl-9 pr-7 text-[13px] outline-none focus:border-[#005B96]" />
            {q && <button type="button" onClick={() => setQ(null, { replace: true })} aria-label="Clear search" className="absolute right-2 top-1/2 -translate-y-1/2 text-[#94A3B8] hover:text-[#334155]"><X size={14} /></button>}
          </div>
        </div>

        {loading ? <Loading what="your requests" /> : rows.length === 0 ? (
          <div className="p-4">
            {all.length ? (
              <EmptyCta icon={Inbox} title="No requests match" hint="Nothing you've raised fits this filter and search."
                action={<Btn onClick={() => { setStatus("all"); setQ(null, { replace: true }); }}>Show all my requests</Btn>} />
            ) : (
              <EmptyCta icon={Inbox} title="You haven't raised anything yet" hint="Something not working? Report an issue. Need something new? Request something."
                action={<div className="flex gap-2"><Link href="/helpdesk/portal/report"><Btn variant="primary">Report an issue</Btn></Link><Link href="/helpdesk/portal/request"><Btn>Request something</Btn></Link></div>} />
            )}
          </div>
        ) : (
          <table className="w-full table-fixed text-[13px]">
            <thead className="sticky top-0 z-[1] bg-[#EEF3F8] text-left text-[11px] font-bold uppercase tracking-wider text-[#475569]">
              <tr>
                <th className="w-[72px] px-4 py-2">No.</th><th className="px-3 py-2">Request</th><th className="w-[150px] px-3 py-2">Status</th>
                <th className="w-[120px] px-3 py-2">Priority</th><th className="w-[150px] px-3 py-2">Next</th><th className="w-[120px] px-3 py-2">Your rating</th>
                <th className="w-[90px] px-3 py-2">Raised</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#EEF1F5]">
              {rows.map((t) => {
                const b = bucketOf(t);
                const done = b === "resolved" || b === "closed";
                const responded = !!t.first_responded;
                const due = responded ? t.resolution_by : t.response_by;
                const sla = slaState(due, done, false, t.agreement_status === "Failed", null, slaNotApplicable(t));
                const ap = APPROVAL[String(t.approval_state || "").toLowerCase()];
                const href = `/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`;
                return (
                  <tr key={t.name} className="cursor-pointer hover:bg-[#F9FAFC]" onClick={(e) => { if (!(e.target as HTMLElement).closest("a,button")) open(t); }}>
                    <td className="px-4 py-2.5 align-top font-mono text-[11.5px] text-[#94A3B8]"><Link href={href} className="hover:text-[#005B96]">#{t.name}</Link></td>
                    <td className="px-3 py-2.5 align-top">
                      <Link href={href} className="line-clamp-2 font-medium text-[#0F172A] hover:text-[#005B96]" title={t.subject}>{t.subject || "Untitled request"}</Link>
                      <span className="mt-0.5 block truncate text-[11.5px] text-[#94A3B8]">
                        {t.process === "service_request" ? "Request" : "Issue"}{t.ci?.name ? ` · ${t.ci.name}` : ""}{ap ? <span className={`font-semibold ${ap[1]}`}> · Approval: {ap[0]}</span> : null}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 align-top"><StatusChip status={t.status} /></td>
                    <td className="px-3 py-2.5 align-top">
                      {t.priority ? <span className={`inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${PRIO[String(t.priority).slice(0, 2)] || "bg-slate-100 text-slate-600"}`}>{t.priority}</span>
                        : <span className="text-[11.5px] text-[#94A3B8]">Being set</span>}
                    </td>
                    <td className="px-3 py-2.5 align-top text-[12px]">
                      {done ? <span className="font-medium text-emerald-700">{b === "closed" ? "Closed" : "Done"}</span>
                        : b === "approval" ? <span className="text-[#64748B]">Starts once approved</span>
                        : <span className={`font-medium ${sla.cls}`} title={due ? fmtDateTime(due) : undefined}>
                            {sla.label === "—" ? "As soon as we can" : `${responded ? "Fix" : "Reply"} ${sla.label.replace(/^in /, "within ").replace(/^Overdue/, "overdue")}`}
                          </span>}
                    </td>
                    <td className="px-3 py-2.5 align-top">
                      {!canRate(t) ? <span className="text-[11.5px] text-[#94A3B8]" title="You can rate a request once it's resolved">After it&apos;s resolved</span>
                        : t.feedback_rating == null
                          ? <Link href={`${href}#rate`} title="Tell the team how we did" className="inline-flex items-center rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[12px] font-semibold text-amber-800 hover:bg-amber-100">Rate</Link>
                          : <Link href={`${href}#rate`} title="Change your rating"><Stars opts={scale} value={starIndex(scale, t.feedback_rating)} size={13} /></Link>}
                    </td>
                    <td className="px-3 py-2.5 align-top text-[11.5px] text-[#94A3B8]" title={fmtDateTime(t.created)}>{timeAgo(t.created)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {!loading && rows.length > 0 && (
          <div className="border-t border-[#EEF1F5] px-4 py-2 text-[11.5px] text-[#94A3B8]">{rows.length} of {all.length} {all.length === 1 ? "request" : "requests"}</div>
        )}
      </div>
    </PortalPage>
  );
}
