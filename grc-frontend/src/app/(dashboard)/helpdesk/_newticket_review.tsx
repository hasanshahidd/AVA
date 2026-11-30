"use client";

/** Step 2 of New ticket (owner 30 Nov): what will be created, then "what happens next" for this process, from the
 *  flow definitions in _flows.ts. Nothing here edits; Back to edit returns to step 1 with everything kept. Private. */
import { ArrowRight } from "lucide-react";
import { RichView } from "@/components/editor/RichView";
import { FLOWS, type Proc } from "./_flows";
import { humanize } from "@/lib/hdFormat";

export function NewTicketReview({ process, subject, description, department, priority, team, assignee, ci, files, extra }: {
  process: Proc; subject: string; description: string; department?: string | null; priority?: string | null;
  team?: string | null; assignee?: string | null; ci?: string | null; files: number; extra: [string, string | null | undefined][];
}) {
  const flow = FLOWS[process];
  const rows: [string, React.ReactNode][] = [
    ["Type", humanize(process)], ["Subject", subject], ["Department", department], ["Priority", priority || "Set by the team (no impact × urgency yet)"],
    ["Team", team || "Routed by department"], ["Assignee", assignee || "Auto-assigned within the team"], ["Affected CI", ci],
    ...extra.map(([k, v]) => [k, v ? humanize(v) : null] as [string, React.ReactNode]), ["Attachments", files ? `${files} file${files === 1 ? "" : "s"}` : null],
  ];
  return (
    <div className="mb-3 space-y-3">
      <dl className="m-0 grid grid-cols-[140px_minmax(0,1fr)] gap-x-3 gap-y-1.5 rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] p-3.5 text-[12.5px]">
        {rows.filter(([, v]) => v).map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-[#64748B]">{k}</dt>
            <dd className="m-0 min-w-0 break-words font-medium text-[#0F172A]">{v}</dd>
          </div>
        ))}
        {description.trim() && (
          <div className="contents">
            <dt className="text-[#64748B]">Description</dt>
            <dd className="m-0 max-h-40 min-w-0 overflow-y-auto text-[#334155]"><RichView value={description} /></dd>
          </div>
        )}
      </dl>
      <section aria-label="What happens next" className="rounded-xl border border-[#005B96]/20 bg-[#F5F9FC] p-3.5">
        <h3 className="m-0 text-[13px] font-bold text-[#0F172A]">What happens next</h3>
        <p className="m-0 mt-1 text-[12.5px] text-[#334155]">{flow.afterCreate}</p>
        <ol className="m-0 mt-2 flex list-none flex-wrap items-center gap-1.5 p-0">
          {flow.steps.map((st, i) => (
            <li key={st.key} className="flex items-center gap-1.5 text-[11.5px]" title={st.what}>
              <span className="rounded-md border border-[#E2E5EC] bg-white px-2 py-1"><b>{i + 1}. {st.label}</b> <span className="text-[#64748B]">· {st.who}</span></span>
              {i < flow.steps.length - 1 && <ArrowRight size={12} className="text-[#CBD5E1]" aria-hidden />}
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
