"use client";

/** owner #24: under the stepper, what happens next on this ticket and who does it, with the button for it right
 *  there (Assign to me / Start work / Resolve / Close). Which step: nextStep() in _view.ts. Private file. */
import { ArrowRight, CheckCircle2, Play, UserPlus, XCircle } from "lucide-react";
import { useMyEmail } from "../../_me";
import { nextStep } from "./_view";

const BTN = "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-2.5 text-[12px] font-semibold text-white hover:opacity-90";

export function NextStepBar({ t, data, canEdit, act, assign, onResolve }: {
  t: any; data: any; canEdit: boolean;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  assign: (agent?: string | null, team?: string | null) => void;
  onResolve: () => void;
}) {
  const me = useMyEmail();
  const step = nextStep(t, { canResolve: !!data?.can_resolve, autoCloseDays: data?.auto_close_days, fromAlert: !!data?.from_alert });
  if (!step) return null;
  const statuses: { name: string; category?: string; current?: boolean }[] = data?.next_statuses || [];
  const start = statuses.find((s) => !s.current && (s.category || "Open") === "Open" && /progress|work/i.test(s.name));
  const closed = statuses.find((s) => !s.current && s.name === "Closed");
  const eligible: { email: string }[] | null = data?.assign?.eligible ?? null;
  const canTake = !!me && (eligible === null || eligible.some((e) => e.email.toLowerCase() === me));

  let button: React.ReactNode = null;
  if (canEdit && step.cta === "assign_me" && canTake) {
    button = <button className={BTN} onClick={() => assign(me, undefined)} title="Make yourself the person working this ticket"><UserPlus size={13} /> Assign to me</button>;
  } else if (canEdit && step.cta === "start" && start) {
    button = <button className={BTN} onClick={() => act("update", { status: start.name }, `Work started: the ticket is ${start.name}.`)}
      title={`Move it to ${start.name} so everyone sees it is being worked`}><Play size={13} /> Start work</button>;
  } else if (canEdit && step.cta === "resolve") {
    button = <button className={BTN} onClick={onResolve} title="Add a resolution code and notes; the requester is told"><CheckCircle2 size={13} /> Resolve</button>;
  } else if (canEdit && step.cta === "close" && closed) {
    button = <button className={BTN} onClick={() => act("status", { status: "Closed" }, "Ticket closed.")} title="Close it now"><XCircle size={13} /> Close</button>;
  }
  const why = step.cta === "assign_me" && data?.assign?.reason;
  return (
    <div role="note" aria-label="Next step" className="flex flex-wrap items-start gap-x-3 gap-y-1.5 rounded-xl border border-[#005B96]/20 bg-[#F5F9FC] px-3.5 py-2.5">
      <ArrowRight size={15} className="mt-0.5 shrink-0 text-[#005B96]" />
      <div className="min-w-0 flex-1">
        <p className="m-0 text-[12.5px] text-[#0F172A]"><b className="font-semibold">{step.title}.</b> {step.text}</p>
        {why && <p className="m-0 mt-0.5 text-[12px] text-amber-800">{why}</p>}
        {step.note && <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">{step.note}</p>}
      </div>
      {button}
    </div>
  );
}
