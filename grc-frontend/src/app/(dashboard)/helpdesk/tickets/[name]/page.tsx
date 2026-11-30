"use client";

/** Ticket detail (rd-ticket redesign): a header band with the actions and AI menu for this process and state, the
 *  lifecycle stepper, URL-synced tabs that only show what applies to the process (?tab=conversation|problem|rca|
 *  report|change|approvals|related|details|activity), and a right rail of properties, SLA, CI, related records,
 *  knowledge and contracts. The parts live in the sibling _*.tsx files; which tabs and actions show is _view.ts. */
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { ArrowLeft, Activity, ClipboardList, GitBranch, MessageSquare, Bug, Sparkles, FileText, GitPullRequest, ShieldCheck, X } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { apiClient } from "@/lib/api";
import { useQueryParam } from "@/lib/useQueryParam";
import { withParams } from "@/lib/queryString";
import { ErrorBanner, Loading, useHd } from "../../_ui";
import { BackLink } from "../../_back";
import { TicketLifecycle } from "./_lifecycle";
import { NextStepBar } from "./_nextstep";
import { RelatedTickets } from "./_related";
import { ImpactedCis } from "./_impacted";
import { ChangeActions, ApprovalBadge } from "../../changes/_actions";
import { ChangePlan, ChangeReview } from "../../changes/_detail";
import { AiRiskCard } from "../../changes/_ai_risk";
import { ApprovalPanel } from "../../changes/_approval";
import { ResolveDialog } from "./_resolve";
import { ProblemRecord } from "./_problem";
import { MajorIncident } from "./_major";
import { RcaPanel } from "./_rca";
import { rcaBase } from "./_rca_parts";
import { ApprovalStages } from "./_stages";
import { ChangeRelease } from "./_release";
import { TicketHowTo } from "./_guide";
import { TicketFamily } from "./_family";
import { TicketHeader } from "./_header";
import { TicketRail } from "./_rail";
import { DetailsTab } from "./_details";
import { Conversation, type AssistAsk, type ComposerAsk } from "./_conversation";
import { Card, Empty, RailRow } from "./_kit";
import { ALL_TABS, TAB_LABEL, pickTab, ticketTabs, type TabId } from "./_view";
import { rcaRules } from "./_rca_rules"; // rd-rca-kb: incidents / failed changes find their root cause via a Problem
import { LinkedRootCause } from "./_rca_linked";
import { FindRootCauseButton } from "./_find_root_cause";

const TAB_ICON: Record<TabId, typeof MessageSquare> = {
  conversation: MessageSquare, problem: Bug, rca: Sparkles, report: FileText, change: GitPullRequest,
  approvals: ShieldCheck, related: GitBranch, details: ClipboardList, activity: Activity,
};

/** Whether the ticket's latest RCA is approved (the header then offers the incident report). Mounted only on
 *  tickets that have an RCA; `tick` re-reads it after the page reloads the ticket. */
function RcaApproved({ name, tick, onState }: { name: string; tick: number; onState: (approved: boolean) => void }) {
  const { data, reload } = useHd<any>(rcaBase(name));
  useEffect(() => { if (tick) reload(); }, [tick, reload]);
  useEffect(() => { onState(!!data?.analysis?.approved_by); }, [data, onState]);
  return null;
}

export default function TicketDetail() {
  const params = useParams();
  const name = decodeURIComponent(String(params.name));
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}`;
  const { data, loading, error, reload: load } = useHd<any>(base);
  const { data: meta } = useHd<any>("/helpdesk/meta");
  const { data: agentsData } = useHd<any>("/helpdesk/agents");
  const { data: teamsData } = useHd<any>("/helpdesk/teams");
  const { data: deptData } = useHd<any>("/helpdesk/departments");
  const [urlTab] = useQueryParam<string>("tab", "conversation", ALL_TABS);
  const [note, setNote] = useState<string | null>(null);
  const [resolving, setResolving] = useState(false);
  const [declaring, setDeclaring] = useState(false);
  const [composerAsk, setComposerAsk] = useState<ComposerAsk | null>(null);
  const [assistAsk, setAssistAsk] = useState<AssistAsk | null>(null);
  const [rcaApproved, setRcaApproved] = useState(false);
  const [tick, setTick] = useState(0);
  const reload = () => { load(); setTick((n) => n + 1); };

  // B13/B19 convert: same permissions the backend endpoint enforces; asks first (_convert.tsx).
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const canManage = canEdit && hasPermission("helpdesk:processes:manage");
  const canConvert = canManage;

  /** Switch tab (a Back step) and set or drop other params in the same history entry (e.g. ?run=1 for the RCA). */
  const goTab = (tab: string, extra: Record<string, string | null> = {}) => {
    const { pathname, search, hash } = window.location;
    const next = withParams(search, { tab: tab === "conversation" ? null : tab, ...extra });
    if (next !== search) window.history.pushState(null, "", `${pathname}${next}${hash}`);
  };

  const act = async (path: string, body: any, ok: string) => {
    try {
      const res = await apiClient.post(`${base}/${path}`, body);
      // Some ticket actions still answer 200 {ok:false, error} on a logical refusal; status/update
      // answer a 4xx whose detail is a plain-words reason (caught below). Never claim success.
      if (res?.data?.ok === false) { setNote(res.data.error || "That action couldn't be completed."); return false; }
      setNote(ok); reload(); return true;
    } catch (e: any) {
      const detail = e?.response?.data?.detail;
      setNote(typeof detail === "string" && detail ? detail : "That action failed. Refresh the page and try again.");
      return false;
    }
  };
  const assign = (agent?: string | null, team?: string | null) => {
    // Send ONLY the field being changed (undefined = omit) so setting the team
    // doesn't wipe the assignee and vice versa (bug 1). null = explicit clear.
    const body: any = {};
    if (agent !== undefined) body.agent = agent;
    if (team !== undefined) body.team = team;
    act("assign", body, "Assignment updated.");
  };

  const t = data?.ticket;
  if (loading && !t) return <div className="p-6"><Loading what="ticket" /></div>;
  if (!t) return (
    <div className="space-y-4 p-6">
      <BackLink fallback="/helpdesk/tickets" label="Tickets" className="inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-700"><ArrowLeft size={15} /></BackLink>
      {error ? <ErrorBanner msg={error} /> : <div className="mt-10 text-center text-slate-500">Ticket not found.</div>}
    </div>
  );

  const id = t.name || name;
  const major = data?.major;
  const rca = rcaRules(t, !!data?.related?.problems?.length, !!major?.is_major);
  const tabs = ticketTabs(t, { isMajor: !!major?.is_major, hasApproval: !!data?.approval, rcaTab: rca.mode === "problem" && rca.tab });
  const tab = pickTab(urlTab, tabs);
  const conv: any[] = data?.conversation || [];
  const counts: Partial<Record<TabId, number>> = {
    conversation: conv.filter((m) => !/activity/i.test(m.type || "")).length,
  };
  const agents: any[] = (agentsData?.agents || []).filter((a: any) => (a.is_active && a.can_work !== false) || a.email === t.assigned_agent);
  const teams: any[] = teamsData?.teams || [];
  const departments: any[] = (deptData?.departments || []).filter((d: any) => d.enabled);
  const rel = data?.related || {};
  const hasRelated = t.process === "change" || rel.origin || rel.incidents?.length || rel.problems?.length || rel.changes?.length;
  const toConversation = () => { if (tab !== "conversation") goTab("conversation"); };

  return (
    <div className="flex h-full flex-col">
      {(t.process === "problem" || major?.is_major) && <RcaApproved name={id} tick={tick} onState={setRcaApproved} />}
      <TicketHeader t={t} data={data} name={name} base={base} canEdit={canEdit} canManage={canManage} canConvert={canConvert}
        rcaApproved={rcaApproved} onNote={setNote} reload={reload} act={act} goTab={goTab}
        onReply={() => { toConversation(); setComposerAsk({ mode: "reply", at: Date.now() }); }}
        onResolve={() => setResolving(true)}
        onDeclare={() => setDeclaring(true)}
        onAssist={(kind) => { toConversation(); setAssistAsk({ kind, at: Date.now() }); }} />
      {(note || resolving) && (
        <div className="border-b border-slate-200 bg-white px-6 pb-2">
          {note && (
            <div role="status" className="flex items-start gap-2 rounded-md bg-slate-50 px-3 py-1.5 text-xs text-slate-600">
              <span className="flex-1">{note}</span>
              <button onClick={() => setNote(null)} aria-label="Dismiss" className="text-slate-400 hover:text-slate-600"><X size={13} /></button>
            </div>
          )}
          {resolving && (
            <ResolveDialog t={t} canAuthorKb={hasPermission("helpdesk:kb:author")}
              onClose={() => setResolving(false)}
              onResolved={(msg) => { setResolving(false); setNote(msg); reload(); }} />
          )}
        </div>
      )}

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <div className="min-w-0 flex-1 overflow-y-auto bg-[#F6F7FB]">
          <div className="space-y-3 px-6 pt-4">
            <TicketHowTo />
            {/* Where the ticket is in its life: Raised → Assigned/Approved → In progress → Resolved → Closed. */}
            <TicketLifecycle t={t} />
            <NextStepBar t={t} data={data} canEdit={canEdit} act={act} assign={assign} onResolve={() => setResolving(true)} />
            <MajorIncident t={t} major={major} name={id} onChanged={reload} declaring={declaring} onDeclaring={setDeclaring} />
          </div>
          <div role="tablist" aria-label="Ticket sections" className="sticky top-0 z-10 mt-3 flex gap-0.5 overflow-x-auto border-b border-slate-200 bg-[#F6F7FB] px-6">
            {tabs.map((k) => {
              const Icon = TAB_ICON[k];
              const on = tab === k;
              return (
                <button key={k} role="tab" aria-selected={on} onClick={() => goTab(k, { view: null, run: null })}
                  className={`flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-[13px] font-medium ${on ? "border-[var(--color-base)] text-[var(--color-text)]" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
                  <Icon size={14} /> {TAB_LABEL[k]}
                  {counts[k] ? <span className="rounded-full bg-slate-200/70 px-1.5 text-[11px] text-slate-600">{counts[k]}</span> : null}
                </button>
              );
            })}
          </div>
          <div className="px-6 py-4">
            {tab === "conversation" && (
              <Conversation t={t} data={data} name={id} base={base} act={act} onNote={setNote} reload={reload}
                composerAsk={composerAsk} assistAsk={assistAsk}
                onAskDone={(w) => (w === "composer" ? setComposerAsk(null) : setAssistAsk(null))}
                onAskAi={() => setAssistAsk({ kind: "reply", at: Date.now() })} />
            )}
            {tab === "problem" && <ProblemRecord t={t} onChanged={reload} onRunRca={() => goTab("rca", { view: null, run: "1" })} />}
            {tab === "rca" && rca.mode === "problem" ? <LinkedRootCause name={id} canManage={canManage} onChanged={(m) => { setNote(m); reload(); }} />
              : (tab === "rca" || tab === "report") && <RcaPanel t={t} major={major} name={id} onChanged={reload} />}
            {tab === "change" && (
              <div className="space-y-3">
                <Card title="Change" sub="Type, risk and where the change is in its approval and delivery.">
                  {/* the actions carry wrap-able notes (SoD, CAB), so they get the full width */}
                  <div className="mb-3"><ChangeActions change={t} onChanged={reload} /></div>
                  <div className="grid gap-x-6 sm:grid-cols-3">
                    <RailRow label="Change type"><span className="capitalize">{t.change_type || <span className="text-slate-400">Not set</span>}</span></RailRow>
                    <RailRow label="Risk"><span className="capitalize">{t.change_risk || <span className="text-slate-400">Not assessed</span>}</span></RailRow>
                    <RailRow label="Approval"><ApprovalBadge state={t.approval_state} /></RailRow>
                  </div>
                  <div className="mt-3 space-y-3">
                    <ChangePlan t={t} onChanged={reload} />
                    <ChangeReview pir={t.pir} closure={data?.closure_approval} />
                    {rca.find && canManage && <FindRootCauseButton name={id} onDone={(m) => { setNote(m); reload(); goTab("rca"); }} />}
                  </div>
                </Card>
                <div className="grid gap-3 xl:grid-cols-2">
                  <AiRiskCard t={t} onChanged={reload} />
                  <div className="space-y-3 rounded-xl border border-[#E2E5EC] bg-white p-4">
                    <ImpactedCis name={id} impacted={data?.impacted_cis} onChanged={reload} />
                    <ChangeRelease t={t} release={data?.release} />
                  </div>
                </div>
              </div>
            )}
            {tab === "approvals" && (
              data?.approval ? (
                <Card title="Approvals" sub="Who has to approve, in which order, and how each one voted.">
                  <div className="space-y-3"><ApprovalPanel ap={data.approval} /><ApprovalStages ap={data.approval} /></div>
                </Card>
              ) : (
                <Empty title="No approval yet">
                  {t.process === "change" ? "Submit the change for approval from the Change tab; the approvers and their votes show here." : "This request needs no approval."}
                </Empty>
              )
            )}
            {tab === "related" && (
              <div className="grid gap-3 xl:grid-cols-2">
                <Card title="Linked records" sub="The problem, incidents and changes this ticket is linked to.">
                  {hasRelated ? <RelatedTickets name={id} process={t.process} related={data?.related} onChanged={reload} />
                    : <Empty title="Nothing linked yet">Use Convert to problem or Raise change in the header to create a linked record.</Empty>}
                </Card>
                <Card title="Parent and child tickets" sub="Group duplicates under one ticket and resolve them together.">
                  {data?.family ? <TicketFamily name={id} family={data.family} onChanged={reload} />
                    : <Empty title="No parent or child tickets" />}
                </Card>
              </div>
            )}
            {tab === "details" && <DetailsTab t={t} data={data} name={id} canEdit={canEdit} act={act} reload={reload} onNote={setNote} />}
          </div>
        </div>
        <TicketRail t={t} data={data} name={name} meta={meta} agents={agents} teams={teams} departments={departments}
          canEdit={canEdit} act={act} assign={assign} onResolve={() => setResolving(true)} goTab={(k) => goTab(k)} reload={reload} />
      </div>
    </div>
  );
}
