"use client";

// Contract hours bank (Help Desk > Contracts > Hours). Private file: not a route.
// Every figure comes from GET /contracts/{id}/hours; nothing is worked out here.
import Link from "next/link";
import { Btn, Modal } from "../_admin";
import { ErrorBanner, Loading, Table, useHd } from "../_ui";

export const PERIOD_LABEL: Record<string, string> = { one_off: "One-off", monthly: "Per month", yearly: "Per year" };

export const fmtHours = (minutes: number) => {
  const h = Math.abs(minutes) / 60;
  return `${minutes < 0 ? "-" : ""}${Number.isInteger(h) ? h : h.toFixed(1)} h`;
};

const fmtDay = (iso?: string | null) =>
  iso ? new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" }) : "open-ended";

export function HoursGuide() {
  return (
    <div className="rounded-lg border border-[#DCE7F3] bg-[#F3F8FC] px-4 py-3 text-[12.5px] leading-relaxed text-slate-700">
      <b className="text-[#0F172A]">How this works.</b> Give a customer or internal contract a number of pre-paid hours.
      When an agent logs <b>billable</b> time on a ticket this contract covers (its customer, department or a covered asset),
      the time is taken from this bank. Agents see which contract their time draws from in the ticket&apos;s Time card.
      The accountable and responsible owners get an alert at 80% and at 100% of a period. With rollover on, unused hours
      move into the next period. This counts time only; it does not raise invoices.
    </div>
  );
}

export function ContractHours({ contract, onClose }: { contract: any; onClose: () => void }) {
  const { data, loading, error } = useHd<any>(`/contracts/${contract.id}/hours`);
  const cur = data?.current;
  const pct = cur ? Math.min(100, cur.used_pct) : 0;
  const bar = !cur ? "" : cur.used_pct >= 100 ? "bg-rose-500" : cur.used_pct >= 80 ? "bg-amber-500" : "bg-emerald-500";
  return (
    <Modal open onClose={onClose} wide title={`Hours bank: ${contract.reference}`}
      subtitle={contract.title} footer={<Btn variant="primary" onClick={onClose}>Close</Btn>}>
      <div className="space-y-5">
        <HoursGuide />
        {error && <ErrorBanner msg={error} />}
        {loading ? <Loading what="hours" /> : !data?.hours_total ? (
          <p className="m-0 text-[13px] text-slate-600">This contract has no pre-paid hours yet. Edit the contract and fill in “Pre-paid hours” to start a bank.</p>
        ) : (<>
          <div className="rounded-xl border border-[#EEF1F5] bg-white p-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <div className="text-[13px] text-slate-600">
                {data.period === "one_off" ? "Whole contract" : `Current period ${fmtDay(cur.start)} to ${fmtDay(cur.end)}`}
                {" · "}{fmtHours(data.hours_total * 60)} {PERIOD_LABEL[data.period]?.toLowerCase()}{data.rollover ? " · unused hours roll over" : ""}
              </div>
              <div className="text-[13px] font-semibold text-[#0F172A]">{cur.used_pct}% used</div>
            </div>
            <div className="mt-2 h-2.5 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label="Hours used">
              <div className={`h-full ${bar}`} style={{ width: `${pct}%` }} />
            </div>
            <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
              {[["Available", cur.available_minutes], ["Carried in", cur.carried_in_minutes], ["Used", cur.used_minutes],
                [cur.remaining_minutes < 0 ? "Over by" : "Remaining", Math.abs(cur.remaining_minutes)]].map(([label, m]) => (
                <div key={label as string}>
                  <div className="text-[12px] text-slate-500">{label}</div>
                  <div className={`text-[18px] font-semibold ${label === "Over by" ? "text-rose-600" : "text-[#0F172A]"}`}>{fmtHours(m as number)}</div>
                </div>
              ))}
            </div>
          </div>

          {data.period !== "one_off" && (
            <div>
              <h3 className="m-0 mb-2 text-[13.5px] font-semibold text-[#0F172A]">Periods</h3>
              <Table head={["Period", "Allowance", "Carried in", "Used", "Remaining"]}>
                {data.history.map((p: any) => (
                  <tr key={p.start}>
                    <td className="px-4 py-2 text-slate-700">{fmtDay(p.start)} to {fmtDay(p.end)}{p.start === cur.start && <span className="ml-2 text-[11px] font-semibold text-[#005B96]">CURRENT</span>}</td>
                    <td className="px-4 py-2 text-slate-600">{fmtHours(p.allowance_minutes)}</td>
                    <td className="px-4 py-2 text-slate-600">{fmtHours(p.carried_in_minutes)}</td>
                    <td className="px-4 py-2 text-slate-600">{fmtHours(p.used_minutes)}</td>
                    <td className={`px-4 py-2 ${p.remaining_minutes < 0 ? "font-semibold text-rose-600" : "text-slate-600"}`}>{fmtHours(p.remaining_minutes)}</td>
                  </tr>
                ))}
              </Table>
            </div>
          )}

          <div>
            <h3 className="m-0 mb-2 text-[13.5px] font-semibold text-[#0F172A]">Tickets that used these hours</h3>
            {data.tickets.length === 0 ? (
              <p className="m-0 text-[12.5px] text-slate-500">No billable time yet. Log billable time on a ticket this contract covers and it shows here.</p>
            ) : (
              <Table head={["Ticket", "Billable time", "Last logged"]}>
                {data.tickets.map((t: any) => (
                  <tr key={t.ticket_id} className="hover:bg-slate-50">
                    <td className="px-4 py-2"><Link href={`/helpdesk/tickets/${t.ticket_id}`} className="font-medium text-[#005B96] hover:underline">#{t.ticket_id}</Link> <span className="text-slate-600">{t.subject}</span></td>
                    <td className="px-4 py-2 text-slate-600">{fmtHours(t.minutes)}</td>
                    <td className="px-4 py-2 text-slate-600">{fmtDay(t.last_work_date)}</td>
                  </tr>
                ))}
              </Table>
            )}
          </div>
        </>)}
      </div>
    </Modal>
  );
}
