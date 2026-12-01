"use client";

/** A change's work, one numbered sub-page per step in the order it happens (owner 30 Nov): ① Plan → ② Risk →
 *  ③ Approve (CAB) → ④ Schedule → ⑤ Implement → ⑥ Review (PIR) → ⑦ Close. What moved here from the right rail: the
 *  implementation plan, the impacted CIs, the AI risk assessment, the CAB approval and the release. The step buttons
 *  themselves are on the flow bar above (one place to act); each sub-page shows its records. Private file. */
import Link from "next/link";
import { CalendarDays } from "lucide-react";
import { PropRow } from "../../_ui";
import { ChangeActions, ApprovalBadge } from "../../changes/_actions";
import { ChangePlan, ChangeReview, TextBlock } from "../../changes/_detail";
import { AiRiskCard } from "../../changes/_ai_risk";
import { ImpactBlock } from "../../_impact";
import { ApprovalPanel } from "../../changes/_approval";
import { fmtDateTime } from "../../_dates";
import { ApprovalStages } from "./_stages";
import { ChangeRelease } from "./_release";
import { FindRootCauseButton } from "./_find_root_cause";
import { Card, Empty } from "./_kit";
import { StepPages } from "./_steps";
import { humanize } from "@/lib/hdFormat";

const ORDER = ["draft", "pending_approval", "approved", "scheduled", "in_progress", "review", "closed"];
// the sub-page a change opens on: where its work is now
const STEP_OF: Record<string, string> = {
  draft: "plan", pending_approval: "approve", approved: "schedule", scheduled: "implement", in_progress: "implement",
  review: "review", closed: "close", rejected: "approve", cancelled: "plan",
};

export function ChangeSteps({ t, data, id, canFind, onChanged, onNote, goTab }: {
  t: any; data: any; id: string; canFind: boolean; onChanged: () => void; onNote: (m: string) => void; goTab: (tab: string) => void;
}) {
  const state = String(t.approval_state || "draft").toLowerCase();
  const at = ORDER.indexOf(state);
  const past = (s: string) => at > ORDER.indexOf(s);
  const ap = data?.approval;
  const steps = [
    { key: "plan", label: "Plan", done: !!(t.implementation_plan || "").trim(),
      sub: "What will change and how: the implementation, test and backout plan, and the configuration items it touches.",
      body: (
        <div className="space-y-3">
          <Card title="Implementation plan" sub="Edit it until the change is finished." actions={<ChangeActions change={t} onChanged={onChanged} />}>
            <div className="grid gap-x-6 sm:grid-cols-3">
              <PropRow label="Change type">{humanize(t.change_type) || "Not set"}</PropRow>
              <PropRow label="Risk">{humanize(t.change_risk) || "Not assessed"}</PropRow>
              <PropRow label="Approval"><ApprovalBadge state={t.approval_state} /></PropRow>
            </div>
            <div className="mt-2 space-y-3"><ChangePlan t={t} onChanged={onChanged} /></div>
          </Card>
          <p className="m-0 text-[12px] text-slate-500">The affected and impacted configuration items are in the right-hand column; the CAB check uses all of them.</p>
        </div>
      ) },
    { key: "risk", label: "Risk", done: past("draft"),
      sub: "What depends on the impacted CIs, then the AI reads the plan, that impact and past changes and rates the risk; check it before you submit.",
      body: (
        <div className="space-y-3">
          <Card title="Impact"><ImpactBlock path={`/helpdesk/tickets/${encodeURIComponent(id)}/impact`} title="Downstream impact" /></Card>
          <AiRiskCard t={t} onChanged={onChanged} />
        </div>
      ) },
    { key: "approve", label: "Approve (CAB)", done: past("pending_approval"),
      sub: "The named approvers approve or reject; whoever raised it cannot. The flow bar above shows who it waits on.",
      body: ap ? (
        <Card title="CAB approval" sub="Who has to approve, in which order, and how each one voted.">
          <div className="space-y-3"><ApprovalPanel ap={ap} /><ApprovalStages ap={ap} />{t.test_plan && <TextBlock label="Test plan" text={t.test_plan} steps />}</div>
        </Card>
      ) : <Empty title="Not submitted yet">Submit the change for approval from the flow bar above once the plan and risk are done; the approvers and their votes show here.</Empty> },
    { key: "schedule", label: "Schedule", done: past("approved"),
      sub: "The planned window. It shows on the change calendar, where clashes with other changes and freeze periods are flagged.",
      body: (
        <Card title="Planned window" actions={<Link href="/helpdesk/changes/calendar" className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline"><CalendarDays size={14} /> Change calendar</Link>}>
          {t.planned_start || t.planned_end
            ? <p className="m-0 text-[13px] text-slate-700">{fmtDateTime(t.planned_start)} → {fmtDateTime(t.planned_end)}</p>
            : <p className="m-0 text-[12.5px] text-slate-500">No window yet. Once approved, use Schedule on the flow bar above.</p>}
        </Card>
      ) },
    { key: "implement", label: "Implement", done: past("in_progress"),
      sub: "Do the work per the plan during the window, then move it to review. The release it ships in is here.",
      body: (
        <div className="space-y-3">
          <p className="m-0 text-[12.5px] text-slate-600">
            {state === "in_progress" ? "Being implemented now: when the work is done, use Move to review on the flow bar."
              : past("in_progress") ? "Implementation is done." : state === "scheduled" ? "Scheduled: use Start implementation on the flow bar when the window opens."
                : "Implementation starts once the change is approved and scheduled."}
          </p>
          {t.test_plan && <TextBlock label="Test plan" text={t.test_plan} steps />}
          <ChangeRelease t={t} release={data?.release} />
        </div>
      ) },
    { key: "review", label: "Review (PIR)", done: !!t.pir,
      sub: "How it went: successful, failed or rolled back. A failed or rolled-back change can find its root cause.",
      body: t.pir ? (
        <Card title="Post-implementation review">
          <ChangeReview pir={t.pir} />
          {canFind && <div className="mt-3"><FindRootCauseButton name={id} onDone={(m) => { onNote(m); onChanged(); goTab("rca"); }} /></div>}
        </Card>
      ) : <Empty title="No review yet">Once implemented, record the review from the flow bar above.</Empty> },
    { key: "close", label: "Close", done: state === "closed",
      sub: "The change manager signs it off; the sign-off is recorded on the approval trail.",
      body: data?.closure_approval ? <Card title="Closure"><ChangeReview closure={data.closure_approval} /></Card>
        : <Empty title="Not closed yet">After the review, use Complete &amp; close on the flow bar above.</Empty> },
  ];
  return <StepPages aria="Change steps" steps={steps} initial={STEP_OF[state] || "plan"} />;
}
