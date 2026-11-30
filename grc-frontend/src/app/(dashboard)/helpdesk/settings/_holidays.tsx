"use client";

/**
 * Settings → SLA & business hours → Holiday lists (RFP row 42). A list holds weekly offs AND
 * named public holidays (14 August, Eid, which moves every year, so it is entered per year,
 * optionally as a multi-day range). Every SLA policy that uses a list skips its dates, and open
 * tickets on those policies get their deadlines recalculated when a date is added, edited or
 * removed. The list table shows which policies use each list.
 */
import { useState } from "react";
import { CalendarDays, Pencil, Trash2, X } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Note, Section, Select, hdCall, useConfirmDelete } from "../_admin";
import { HowThisWorks } from "../_how";
import { confirmDialog } from "../_confirm";
import { fmtDate } from "../_dates";
import { Card, EmptyCta } from "../_kit";
import { HouseDateInput } from "../_house_date";
import { useQueryParam } from "@/lib/useQueryParam";
import { holidaysInYear } from "./_sla_calendar";

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
type Holiday = { id: number; holiday_date: string; description?: string | null; weekly_off: boolean };
type HolidayList = { name: string; holiday_list_name: string; from_date?: string | null; to_date?: string | null;
  weekly_off?: string | null; total_holidays?: number | null; holidays?: Holiday[] };

export function HolidayListsSection() {
  const { data, loading, error, reload } = useHd<{ holiday_lists: HolidayList[] }>("/helpdesk/holiday-lists");
  const slas = useHd<{ slas: any[] }>("/helpdesk/sla");
  const [open, setOpen] = useState(false);
  const [dates, setDates] = useState<string | null>(null);
  const del = useConfirmDelete();
  const [busy, setBusy] = useState<string | null>(null);
  const [actErr, setActErr] = useState<string | null>(null);
  const rows = data?.holiday_lists || [];
  const policies = slas.data?.slas || [];
  const usedBy = (id: string) => policies.filter((s) => String(s.holiday_list_id) === id).map((s) => s.service_level);
  const enabled = policies.filter((s) => s.enabled);
  const noneUse = enabled.length > 0 && enabled.every((s) => !s.holiday_list_id);
  const act = async (key: string, path: string) => {
    setBusy(key); setActErr(null);
    const r = await hdCall("post", path);
    setBusy(null);
    if (r.ok) reload(); else setActErr(r.error || "That didn't work. Please try again.");
  };
  const current = rows.find((h) => h.name === dates) || null;
  // ?year=2026 (the SLA "Holidays in 2026" tile): exactly that year's public holidays, and only the lists holding them
  const [yearParam, setYear] = useQueryParam<string>("year", "", (v) => /^\d{4}$/.test(v));
  const year = yearParam ? Number(yearParam) : null;
  const inYear = year ? holidaysInYear(rows, year) : [];
  const shown = year ? rows.filter((h) => inYear.some((x) => x.list === h.name)) : rows;

  return (
    <Section title="Holiday lists" description="Non-working dates that pause SLA clocks: weekly offs and public holidays."
      action={<NewBtn label="New holiday list" onClick={() => setOpen(true)} />}>
      <HowThisWorks id="settings-holidays">
        SLA clocks stop on every date in a list that an SLA policy uses (pick the list on the policy).{" "}
        <b>Holidays</b> adds public holidays by date and name, for example 14 August, Independence Day. For Eid, which
        moves every year, add it each year with its first and last day. <b>Add weekly offs</b> fills in every chosen
        weekday (for example each Sunday) between the list&apos;s from and to dates; dates already there are kept.{" "}
        <b>Clear dates</b> empties the list so you can start over. Open tickets on a policy that uses the list get their
        deadlines recalculated straight away. A priority set to 24x7 ignores holidays.
      </HowThisWorks>
      {noneUse && (
        <Note>No SLA policy uses a holiday list, so public holidays count as working days and deadlines can fall on
          them. Edit a policy above and pick its <b>Holiday list</b>.</Note>
      )}
      <FormError msg={actErr} />
      {error && <ErrorBanner msg={error} />}
      {year && !loading && (
        <Card title={`Public holidays in ${year}`}
          subtitle={inYear.length ? `${inYear.length} date${inYear.length === 1 ? "" : "s"} across ${shown.length} list${shown.length === 1 ? "" : "s"}; weekly offs are not counted` : "Weekly offs are not counted"}
          actions={<button type="button" onClick={() => setYear(null)} className="inline-flex items-center gap-1 rounded-full bg-[#005B96]/10 px-2.5 py-1 text-[12px] font-semibold text-[#005B96] hover:bg-[#005B96]/20">
            Year {year} <X size={12} aria-label="Show every list" /></button>}>
          {inYear.length === 0 ? (
            <EmptyCta icon={CalendarDays} title={`No public holidays dated ${year} yet`}
              hint={`SLA clocks run on every ${year} date until you add them. Create a ${year} list, or open a list and add ${year} dates with Holidays.`}
              action={<NewBtn label={`New ${year} list`} onClick={() => setOpen(true)} />} />
          ) : (
            <Table head={["Date", "Holiday", "List"]}>
              {inYear.map((h) => (
                <tr key={`${h.list}-${h.date}-${h.name}`} className="hover:bg-[#F9FAFC]">
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtDate(h.date)}</td>
                  <td className="px-4 py-2.5 font-medium text-[#0F172A]">{h.name}</td>
                  <td className="px-4 py-2.5 text-[12.5px]">
                    <button type="button" onClick={() => setDates(h.list)} className="font-semibold text-[#005B96] hover:underline">{h.listName}</button>
                  </td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      )}
      {loading ? <Loading what="holiday lists" />
        : year && shown.length === 0 ? null
        : rows.length === 0 ? <Empty icon={CalendarDays} title="No holiday lists yet" hint="Create your first list, add its public holidays and weekly offs, then pick it on an SLA policy." />
        : (
          <Table head={["Name", "From", "To", "Weekly off", "Dates", "Used by", ""]}>
            {shown.map((h) => {
              const used = usedBy(h.name);
              const count = h.total_holidays ?? (h.holidays || []).length;
              return (
                <tr key={h.name} className="hover:bg-[#F9FAFC]">
                  <td className="px-4 py-2.5 font-medium text-[#0F172A]">{h.holiday_list_name}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtDate(h.from_date)}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtDate(h.to_date)}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{h.weekly_off || <span className="text-[#94A3B8]">None</span>}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{count}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                    {used.length ? used.join(", ") : <span className="text-amber-700">No policy</span>}
                  </td>
                  <td className="px-4 py-2.5">
                    <div className="flex items-center justify-end gap-1.5">
                      <Btn variant="primary" icon={<CalendarDays size={14} />} onClick={() => setDates(h.name)}>Holidays</Btn>
                      <Btn busy={busy === `w${h.name}`} disabled={!!busy || !h.weekly_off || !h.from_date || !h.to_date}
                        title={!h.weekly_off || !h.from_date || !h.to_date ? "Set a weekly off day and a from/to date range first" : `Add every ${h.weekly_off} in the range`}
                        onClick={() => act(`w${h.name}`, `/helpdesk/holiday-lists/${h.name}/weekly-off`)}>Add weekly offs</Btn>
                      <Btn busy={busy === `c${h.name}`} disabled={!!busy || !count}
                        onClick={async () => { if (await confirmDialog({ message: `Remove every date from “${h.holiday_list_name}”?`, confirmLabel: "Remove", danger: true })) act(`c${h.name}`, `/helpdesk/holiday-lists/${h.name}/clear`); }}>Clear dates</Btn>
                      <button title={used.length ? `Used by ${used.join(", ")}: pick another list on those policies first` : "Delete list"}
                        disabled={used.length > 0 || del.pending === h.name}
                        onClick={() => del.run(h.name, h.holiday_list_name, () => hdCall("delete", `/helpdesk/holiday-lists/${h.name}`), reload)}
                        className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-rose-50 hover:text-rose-600 disabled:opacity-40">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </Table>
        )}
      {open && <HolidayListForm onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
      {current && <HolidaysDialog list={current} onClose={() => setDates(null)} onChanged={reload} />}
    </Section>
  );
}

function HolidaysDialog({ list, onClose, onChanged }: { list: HolidayList; onClose: () => void; onChanged: () => void }) {
  const named = (list.holidays || []).filter((h) => !h.weekly_off)
    .sort((a, b) => a.holiday_date.localeCompare(b.holiday_date));
  const offs = (list.holidays || []).length - named.length;
  const [edit, setEdit] = useState<Holiday | "new" | null>(named.length ? null : "new");
  const [err, setErr] = useState<string | null>(null);
  const [pending, setPending] = useState<number | null>(null);
  const base = `/helpdesk/holiday-lists/${list.name}/holidays`;
  const remove = async (h: Holiday) => {
    if (!(await confirmDialog({ message: `Remove ${h.description || "this holiday"} on ${fmtDate(h.holiday_date)}?`, confirmLabel: "Remove", danger: true }))) return;
    setPending(h.id); setErr(null);
    const r = await hdCall("delete", `${base}/${h.id}`);
    setPending(null);
    if (r.ok) onChanged(); else setErr(r.error || "Could not remove the holiday. Please try again.");
  };
  return (
    <Modal open wide onClose={onClose} title={`Holidays in “${list.holiday_list_name}”`}
      subtitle="Public holidays by date. SLA clocks don't run on these days."
      footer={<Btn onClick={onClose}>Done</Btn>}>
      <FormError msg={err} />
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className="m-0 text-[12.5px] text-[#475569]">
          {named.length} public holiday{named.length === 1 ? "" : "s"}{offs ? `, plus ${offs} weekly off day${offs === 1 ? "" : "s"}` : ""}.
        </p>
        {edit === null && <NewBtn label="Add holiday" onClick={() => setEdit("new")} />}
      </div>
      {edit !== null && (
        <HolidayForm base={base} row={edit === "new" ? null : edit} onCancel={() => setEdit(null)}
          onSaved={() => { setEdit(null); onChanged(); }} />
      )}
      {named.length === 0 ? (
        edit === null && <Empty icon={CalendarDays} title="No public holidays yet" hint="Add your first one, for example 14 August, Independence Day." />
      ) : (
        <Table head={["Date", "Holiday", ""]}>
          {named.map((h) => (
            <tr key={h.id} className="hover:bg-[#F9FAFC]">
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtDate(h.holiday_date)}</td>
              <td className="px-4 py-2.5 font-medium text-[#0F172A]">{h.description || "Holiday"}</td>
              <td className="px-4 py-2.5">
                <div className="flex justify-end gap-1">
                  <button title="Edit" onClick={() => setEdit(h)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                  <button title="Remove" disabled={pending === h.id} onClick={() => remove(h)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-rose-50 hover:text-rose-600 disabled:opacity-40"><Trash2 size={14} /></button>
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Modal>
  );
}

function HolidayForm({ base, row, onCancel, onSaved }: { base: string; row: Holiday | null; onCancel: () => void; onSaved: () => void }) {
  const [date, setDate] = useState(row?.holiday_date || "");
  const [end, setEnd] = useState("");
  const [name, setName] = useState(row?.description || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    if (!date) return setErr("Pick the date of the holiday.");
    if (!name.trim()) return setErr("Give the holiday a name, for example Independence Day.");
    if (end && end < date) return setErr("The last day can't be before the first day.");
    setBusy(true); setErr(null);
    const body = { holiday_date: date, end_date: row ? null : end || null, description: name.trim() };
    const r = row ? await hdCall("put", `${base}/${row.id}`, body) : await hdCall("post", base, body);
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Could not save the holiday. Please try again.");
  };
  return (
    <div className="mb-4 rounded-xl border border-[#E2E5EC] bg-[#F9FAFC] p-4">
      <FormError msg={err} />
      <div className={`grid grid-cols-1 gap-3 ${row ? "sm:grid-cols-2" : "sm:grid-cols-3"}`}>
        <Field label={row ? "Date" : "First day"} required><HouseDateInput label={row ? "Date" : "First day"} value={date} onChange={setDate} /></Field>
        {!row && (
          <Field label="Last day" hint="Only for a holiday of several days, e.g. Eid.">
            <HouseDateInput label="Last day" value={end} min={date || undefined} onChange={setEnd} />
          </Field>
        )}
        <Field label="Name" required><Input value={name} maxLength={140} onChange={(e) => setName(e.target.value)} placeholder="e.g. Independence Day" /></Field>
      </div>
      <div className="mt-3 flex justify-end gap-2">
        <Btn onClick={onCancel} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} onClick={save}>{row ? "Save" : "Add holiday"}</Btn>
      </div>
    </div>
  );
}

function HolidayListForm({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [weeklyOff, setWeeklyOff] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) { setErr("Name is required."); return; }
    if (fromDate && toDate && toDate < fromDate) { setErr("The To date can't be before the From date."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/holiday-lists", {
      holiday_list_name: name.trim(), from_date: fromDate || null, to_date: toDate || null, weekly_off: weeklyOff || null, holidays: [],
    });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Create failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title="New holiday list"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Create</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. 2026 Public Holidays" autoFocus /></Field>
        <div className="grid grid-cols-2 gap-3.5">
          <Field label="From date"><HouseDateInput label="From date" value={fromDate} onChange={setFromDate} /></Field>
          <Field label="To date"><HouseDateInput label="To date" value={toDate} min={fromDate || undefined} onChange={setToDate} /></Field>
        </div>
        <Field label="Weekly off day" hint="After creating the list, use “Add weekly offs” to fill in this day across the date range, and “Holidays” to add public holidays.">
          <Select value={weeklyOff} onChange={(e) => setWeeklyOff(e.target.value)}>
            <option value="">None</option>
            {WEEKDAYS.map((d) => <option key={d} value={d}>{d}</option>)}
          </Select>
        </Field>
      </div>
    </Modal>
  );
}
