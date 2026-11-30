"use client";

/**
 * Requester portal — "My Requests".
 *
 * Lists only the current user's own requests (server-scoped to
 * raised_by == current_user via GET /helpdesk/portal/my-requests). Friendly
 * status + a plain-language "we'll respond by…" SLA line; click into own detail.
 */
import Link from "next/link";
import { Suspense, useMemo } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ListTodo, Inbox, Plus, Search } from "lucide-react";
import { Chip, ErrorBanner, Empty, Loading, PageHeader, Table, timeAgo, slaNotApplicable, slaState, useHd } from "../../_ui";
import { Btn } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { fmtDateTime } from "../../_dates";
import { Stars, canRate, starIndex, useRatingScale } from "./_rate";

// Agent statuses → requester-friendly words.
const FRIENDLY_STATUS: Record<string, string> = {
  open: "Received", new: "Received", replied: "Awaiting your reply",
  in_progress: "In progress", paused: "On hold", on_hold: "On hold",
  resolved: "Resolved", closed: "Closed", cancelled: "Cancelled",
};
const friendly = (s?: string | null) => FRIENDLY_STATUS[(s || "").toLowerCase().replace(/\s+/g, "_")] || s || "—";
const doneRe = /resolved|closed/i;

// Approval state → requester-facing label (only requests/changes that need sign-off carry one).
const APPROVAL: Record<string, { label: string; cls: string }> = {
  approved: { label: "Approved", cls: "text-emerald-600" },
  rejected: { label: "Rejected", cls: "text-red-600" },
  pending: { label: "Pending", cls: "text-amber-600" },
  draft: { label: "Pending", cls: "text-amber-600" },
};
const approval = (s?: string | null) => APPROVAL[(s || "").toLowerCase()] || null;

// Status filter buckets (?status=open|resolved|closed; none = all).
const STATUS_FILTERS = [
  { v: "", l: "All" }, { v: "open", l: "Open" }, { v: "resolved", l: "Resolved" }, { v: "closed", l: "Closed" },
];
const bucket = (s?: string | null) => (/closed|cancel/i.test(s || "") ? "closed" : /resolved/i.test(s || "") ? "resolved" : "open");

export default function MyRequestsPage() {
  return <Suspense fallback={<Loading what="your requests" />}><MyRequests /></Suspense>;
}

function MyRequests() {
  const { data, loading, error } = useHd<{ tickets: any[] }>("/helpdesk/portal/my-requests");
  const all = data?.tickets || [];
  const scale = useRatingScale();
  // filters live in the URL so Back/refresh/share keep them
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const status = params.get("status") || "";
  const q = params.get("q") || "";
  const setParam = (k: string, v: string) => {
    const p = new URLSearchParams(params.toString());
    if (v) p.set(k, v); else p.delete(k);
    router.replace(`${path}${p.toString() ? `?${p}` : ""}`, { scroll: false });
  };
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase().replace(/^#/, "");
    return all.filter((t) => (!status || bucket(t.status) === status)
      && (!needle || [t.subject, t.name].some((v) => String(v || "").toLowerCase().includes(needle))));
  }, [all, status, q]);

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-3 text-[#0F172A]">
      <PageHeader
        icon={ListTodo}
        title="My Requests"
        subtitle="Everything you've raised with us."
        actions={
          <Link href="/helpdesk/portal/report">
            <Btn variant="primary" icon={<Plus size={14} />}>Report an issue</Btn>
          </Link>
        }
      />

      <HowThisWorks>
        This list shows everything you have reported or requested, and only yours. The status tells you where each one
        is: Received means it is with the team, Awaiting your reply means we asked you something, and Resolved means we
        think it is fixed. “We'll respond” is the time the team aims to get back to you. Open a request to read our
        replies, answer us, add a file, or cancel it if you no longer need it. Once a request is resolved, press Rate in Your rating to tell us how we did (1 to 5 stars and a comment).
      </HowThisWorks>

      {error && <ErrorBanner msg={error} />}

      <div className="flex flex-wrap items-center gap-2">
        {STATUS_FILTERS.map((f) => (
          <button key={f.v || "all"} onClick={() => setParam("status", f.v)} aria-pressed={status === f.v}
            className={`rounded-full px-3 py-1 text-[12.5px] font-medium ${status === f.v ? "!bg-[#005B96] !text-white" : "bg-[#EEF1F5] text-[#475569] hover:bg-[#E2E5EC]"}`}>
            {f.l}
          </button>
        ))}
        <div className="relative ml-auto w-full max-w-xs">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
          <input value={q} onChange={(e) => setParam("q", e.target.value)} aria-label="Search my requests" placeholder="Search subject or #id…"
            className="h-8 w-full rounded-[9px] border border-[#E2E5EC] bg-white pl-9 pr-3 text-[13px] outline-none focus:border-[#005B96]" />
        </div>
      </div>

      {loading ? (
        <Loading what="your requests" />
      ) : rows.length === 0 ? (
        all.length
          ? <Empty icon={Inbox} title="No requests match" hint="Pick “All” or clear the search box to see everything you've raised." />
          : <>
              <Empty icon={Inbox} title="You haven't raised anything yet" hint="Something not working? Report an issue. Need something new? Request something." />
              <div className="flex justify-center gap-2">
                <Link href="/helpdesk/portal/report"><Btn variant="primary">Report an issue</Btn></Link>
                <Link href="/helpdesk/portal/request"><Btn>Request something</Btn></Link>
              </div>
            </>
      ) : (
        <Table head={["#", "Issue", "Status", "Approval", "We'll respond", "Your rating", "Raised"]}>
          {rows.map((t) => {
            const done = doneRe.test(t.status || "");
            const sla = slaState(t.response_by, done, false, t.agreement_status === "Failed", null, slaNotApplicable(t));
            return (
              <tr key={t.name} className="cursor-pointer hover:bg-[#F9FAFC]"
                onClick={(e) => { if (!(e.target as HTMLElement).closest("a")) router.push(`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`); }}>
                <td className="px-4 py-2 font-mono text-[11px] text-[#94A3B8]">
                  <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`} className="hover:text-[#005B96]">#{t.name}</Link>
                </td>
                <td className="px-4 py-2">
                  <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`} className="font-medium text-[#0F172A] hover:text-[#005B96]">
                    {t.subject || "(no subject)"}
                  </Link>
                  {t.ci?.name && (
                    <span className="mt-0.5 block text-[11px] text-[#94A3B8]">Asset: {t.ci.name}</span>
                  )}
                </td>
                <td className="px-4 py-2"><Chip value={friendly(t.status)} /></td>
                <td className="px-4 py-2">
                  {(() => {
                    const a = approval(t.approval_state);
                    return a
                      ? <span className={`text-xs font-medium ${a.cls}`}>{a.label}</span>
                      : <span className="text-xs text-[#94A3B8]">—</span>;
                  })()}
                </td>
                <td className="px-4 py-2">
                  {done ? <span className="text-xs font-medium text-emerald-600">Done</span>
                        : <span className={`text-xs font-medium ${sla.cls}`}>{sla.label === "—" ? "As soon as we can" : sla.label.replace(/^in /, "within ")}</span>}
                </td>
                <td className="px-4 py-2">
                  {!canRate(t) ? <span className="text-xs text-[#94A3B8]" title="You can rate a request once it is resolved">—</span>
                    : t.feedback_rating == null
                      ? <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}#rate`} title="Tell the team how we did"
                          className="inline-flex items-center rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[12px] font-semibold text-amber-800 hover:bg-amber-100">Rate</Link>
                      : <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}#rate`} title="Change your rating">
                          <Stars opts={scale} value={starIndex(scale, t.feedback_rating)} size={13} />
                        </Link>}
                </td>
                <td className="px-4 py-2 text-[11.5px] text-[#94A3B8]" title={fmtDateTime(t.created)}>{timeAgo(t.created)}</td>
              </tr>
            );
          })}
        </Table>
      )}
    </div>
  );
}
