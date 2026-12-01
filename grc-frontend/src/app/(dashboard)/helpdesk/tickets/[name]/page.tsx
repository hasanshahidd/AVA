"use client";

/** Ticket detail (r14, owner on prod #82: "calm", the SAME layout for every process): one header band (#, process,
 *  subject, status / priority / SLA chips; Assignee, the next-step button, AI and More), one slim progress bar with
 *  ONE "Next:" line, URL-synced tabs (Conversation, Work, Root cause, Related, Details; ?tab=) and a compact right rail
 *  (properties with the Requester, SLA, affected CI, related count). Only the steps, the next button and the Work tab
 *  differ per process. The parts live in the sibling _*.tsx files; which tabs and actions show is _view.ts. */
import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Activity, ClipboardList, GitBranch, ListChecks, MessageSquare, Bug, Sparkles, FileText, GitPullRequest, ShieldCheck, X } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { apiClient } from "@/lib/api";
import { useQueryParam } from "@/lib/useQueryParam";
import { withParams } from "@/lib/queryString";
import { ErrorBanner, Loading, useHd } from "../../_ui";
import { BackLink } from "../../_back";
import { FlowPanel, type FlowProps } from "./_flow";
import { FulfilmentTasks } from "./_fulfilment";
import { RelatedTickets } from "./_related";
import { ApprovalPanel } from "../../changes/_approval";
import { ResolveDialog } from "./_resolve";
import { MajorIncident } from "./_major";
import { rcaBase } from "./_rca_parts";
import { ApprovalStages } from "./_stages";
import { RootCauseTab } from "./_rootcause";
import { ChangeSteps } from "./_change_steps";
import { TicketFamily } from "./_family";
import { TicketHeader } from "./_header";
import { TicketRail } from "./_rail";
import { DetailsTab } from "./_details";
import { Conversation, type AssistAsk, type ComposerAsk } from "./_conversation";
import { Card, Empty } from "./_kit";
import { ALL_TABS, TAB_SUB, pickTab, tabLabel, ticketTabs, type TabId } from "./_view";
import { rcaRules } from "./_rca_rules"; // rd-rca-kb: incidents / failed changes find their root cause via a Problem
import { LinkedRootCause } from "./_rca_linked";

const TAB_ICON: Record<TabId, typeof MessageSquare> = {
  conversation: MessageSquare, work: ListChecks, problem: Bug, rca: Sparkles, report: FileText, change: GitPullRequest,
  approvals: ShieldCheck, related: GitBranch, details: ClipboardList, activity: Activity,
};

/** The ticket's latest RCA (approved: the header offers the incident report; the stepper and Resolve use it).
 *  Mounted only on tickets that have an RCA; `tick` re-reads it after the page reloads the ticket. */
function RcaApproved({ name, tick, onState }: { name: string; tick: number; onState: (analysis: any) => void }) {
  const { data, reload } = useHd<any>(rcaBase(name));
  useEffect(() => { if (tick) reload(); }, [tick, reload]);
  useEffect(() => { if (data) onState(data.analysis ?? null); }, [data, onState]);
  return null;
}

const LOAD_GIVE_UP_MS = 20000;

export default function TicketDetail() {
  const params = useParams();
  const name = decodeURIComponent(String(params.name));
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}`;
  const { data, loading, error, denied, reload: load } = useHd<any>(base);
  // r16: /helpdesk/tickets/new (a login redirect can land here) is the New ticket form, not a ticket called "new"
  const isNew = name.toLowerCase() === "new";
  const router = useRouter();
  useEffect(() => { if (isNew) router.replace("/helpdesk/tickets?new=1"); }, [isNew, router]);
  // r16: a load that never answers ends as "not found" instead of an endless "Loading ticket…"
  const [gaveUp, setGaveUp] = useState(false);
  useEffect(() => {
    setGaveUp(false);
    if (!loading) return;
    const h = setTimeout(() => setGaveUp(true), LOAD_GIVE_UP_MS);
    return () => clearTimeout(h);
  }, [loading, name]);
  const { data: meta } = useHd<any>("/helpdesk/meta");
  const { data: agentsData } = useHd<any>("/helpdesk/agents");
  const { data: teamsData } = useHd<any>("/helpdesk/teams");
  const { data: deptData } = useHd<any>("/helpdesk/departments");
  const [urlTab] = useQueryParam<string>("tab", "conversation", ALL_TABS);
  const [note, setNote] = useState<string | null>(null);
  const [resolving, setResolving] = useState<false | { ai: boolean }>(false);
  const [declaring, setDeclaring] = useState(false);
  const [composerAsk, setComposerAsk] = useState<ComposerAsk | null>(null);
  const [assistAsk, setAssistAsk] = useState<AssistAsk | null>(null);
  const [rcaA, setRcaA] = useState<any>(null); // the latest RCA run (incident / problem)
  useEffect(() => { setRcaA(null); }, [name]); // r13 (prod #13): never carry one ticket's RCA into the next
  const rcaApproved = !!rcaA?.approved_by;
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
  if (isNew || (loading && !t && !gaveUp)) return <div className="p-6"><Loading what="ticket" /></div>;
  if (!t) return (
    <div className="space-y-3 p-6">
      {denied && error ? <ErrorBanner msg={error} /> : (
        <div className="mt-10 text-center">
          <p className="m-0 text-[15px] font-semibold text-slate-700">Ticket not found</p>
          <p className="m-0 mt-1 text-[13px] text-slate-500">
            {error || gaveUp ? `Ticket ${name} couldn't be loaded. Try again in a moment.` : `There is no ticket ${name}. It may have been deleted or merged.`}
          </p>
        </div>
      )}
      <div className="text-center">
        <BackLink fallback="/helpdesk/tickets" label="Tickets" className="inline-flex items-center gap-1.5 text-sm font-medium text-[#005B96] hover:underline"><ArrowLeft size={15} /></BackLink>
      </div>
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
  const flow: FlowProps = { t, data, base, canEdit, rcaApproved, rca: rcaA, act, assign, onResolve: () => setResolving({ ai: false }),
    onNote: setNote, reload, goTab };

  return (
    <div className="flex h-full flex-col">
      {["problem", "incident"].includes(t.process || "incident") && <RcaApproved name={id} tick={tick} onState={setRcaA} />}
      <TicketHeader t={t} data={data} name={name} base={base} canEdit={canEdit} canManage={canManage} canConvert={canConvert}
        rcaApproved={rcaApproved} onNote={setNote} reload={reload} act={act} goTab={goTab} flow={flow} agents={agents}
        onResolve={(ai) => setResolving({ ai: !!ai })}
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
            <ResolveDialog key={t.name} t={t} data={data} rca={rcaA} autoAi={resolving.ai} canAuthorKb={hasPermission("helpdesk:kb:author")}
              onClose={() => setResolving(false)}
              onResolved={(msg) => { setResolving(false); setNote(msg); reload(); }} />
          )}
        </div>
      )}

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <div className="min-w-0 flex-1 overflow-y-auto bg-[#F6F7FB]">
          <div className="space-y-3 px-6 pt-4">
            {/* r14: one slim bar of the steps and ONE "Next:" line (its button is the header's); the how-to is its (i) */}
            <FlowPanel {...flow} />
            <MajorIncident t={t} major={major} name={id} onChanged={reload} declaring={declaring} onDeclaring={setDeclaring} />
          </div>
          <div role="tablist" aria-label="Ticket sections" className="sticky top-0 z-10 mt-3 flex gap-0.5 overflow-x-auto border-b border-slate-200 bg-[#F6F7FB] px-6">
            {tabs.map((k) => {
              const Icon = TAB_ICON[k];
              const on = tab === k;
              return (
                <button key={k} role="tab" aria-selected={on} title={TAB_SUB[k]} onClick={() => goTab(k, { view: null, run: null, step: null, fill: null })}
                  className={`flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-[13px] font-medium ${on ? "border-[var(--color-base)] text-[var(--color-text)]" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
                  <Icon size={14} /> {tabLabel(k, t)}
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
            {tab === "rca" && (rca.mode === "own"
              ? <RootCauseTab t={t} major={major} name={id} canManage={canManage} onChanged={reload} onNote={setNote}
                  goStep={(step) => goTab("rca", { step, run: null })} />
              : <LinkedRootCause name={id} canManage={canManage} onChanged={(m) => { setNote(m); reload(); }} />)}
            {tab === "change" && (
              <ChangeSteps t={t} data={data} id={id} canFind={rca.find && canManage} onChanged={reload} onNote={setNote} goTab={(k) => goTab(k, { step: null })} />
            )}
            {tab === "work" && (
              <div className="space-y-3">
                <FulfilmentTasks name={id} canEdit={canEdit} onChanged={reload} />
                {data?.approval && (
                  <Card title="Approval"><div className="space-y-3"><ApprovalPanel ap={data.approval} /><ApprovalStages ap={data.approval} /></div></Card>
                )}
              </div>
            )}
            {tab === "approvals" && (
              data?.approval ? (
                <Card title="Approvals" sub="Who has to approve, in which order, and how each one voted.">
                  <div className="space-y-3"><ApprovalPanel ap={data.approval} /><ApprovalStages ap={data.approval} /></div>
                </Card>
              ) : (
                <Empty title="No approval yet">
                  This request needs no approval.
                </Empty>
              )
            )}
            {tab === "related" && (
              <div className="grid gap-3 xl:grid-cols-2">
                {/* owner G4: how suggestions are chosen (escalation_cluster.py: no AI) */}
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
          canEdit={canEdit} act={act} assign={assign} onResolve={() => setResolving({ ai: false })} goTab={(k) => goTab(k)} reload={reload} />
      </div>
    </div>
  );
}
