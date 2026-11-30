"use client";

/**
 * Settings → Ticket statuses: one card per category (Open, Paused, Resolved) in the order a ticket
 * meets them, each status a coloured chip with up/down order handles (order is saved straight away,
 * renumbered 10, 20, 30 … so gaps and duplicates fix themselves), plus a KPI strip that jumps to
 * each card. Private file: not a route.
 */
import { useState } from "react";
import { ArrowDown, ArrowUp, CircleDot, Pencil } from "lucide-react";
import { Chip, ErrorBanner, Loading, useHd } from "../_ui";
import { Card, EmptyCta, KpiStrip, KpiTile } from "../_kit";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";
import { AiSuggest } from "../_ai_assist";
import { alertDialog, confirmDialog } from "../_confirm";
import { STATUS_CATEGORIES, moveStatus, sortStatuses } from "../admin/governance/_gov_order";

const MEANING: Record<string, string> = {
  Open: "The SLA clock runs. A new ticket starts at the first enabled one.",
  Paused: "The SLA clock stops until the ticket moves on.",
  Resolved: "The SLA clock ends. Reopening goes back to an Open status.",
};
const DOT: Record<string, string> = { Open: "bg-blue-500", Paused: "bg-amber-500", Resolved: "bg-emerald-500" };
const HEX = /^#[0-9a-f]{3,8}$/i;

function StatusChip({ s }: { s: any }) {
  if (s.color && HEX.test(s.color)) {
    return <span className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-semibold ring-1 ring-inset"
      style={{ color: s.color, backgroundColor: `${s.color}14`, boxShadow: `inset 0 0 0 1px ${s.color}40` }}>{s.label_agent}</span>;
  }
  return <Chip value={s.label_agent} />;
}

const HandleBtn = ({ title, onClick, disabled, children }: { title: string; onClick: () => void; disabled: boolean; children: React.ReactNode }) => (
  <button type="button" title={title} aria-label={title} onClick={onClick} disabled={disabled}
    className="grid h-6 w-6 place-items-center rounded text-[#64748B] hover:bg-[#EEF1F5] hover:text-[#0F172A] disabled:cursor-not-allowed disabled:opacity-30">{children}</button>
);

export function TicketStatusesSection() {
  const { data, loading, error, reload } = useHd<{ ticket_statuses: any[] }>("/helpdesk/ticket-statuses");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const rows = sortStatuses(data?.ticket_statuses || []);

  const disable = async (s: any) => {
    if (!(await confirmDialog({ message: `Disable the “${s.label_agent}” status?`, confirmLabel: "Disable", danger: true }))) return;
    setPending(s.name);
    const r = await hdCall("post", `/helpdesk/ticket-statuses/${s.name}/disable`);
    setPending(null);
    if (r.ok) reload(); else void alertDialog(r.error || "The status could not be disabled. Please try again.", "Could not disable");
  };
  const move = async (s: any, dir: -1 | 1) => {
    const changes = moveStatus(rows, s.name, dir);
    if (!changes.length) return;
    setPending(s.name); setErr(null);
    for (const c of changes) {
      const r = await hdCall("put", `/helpdesk/ticket-statuses/${c.name}`, { order: c.order });
      if (!r.ok) { setErr(r.error || "The new order was not saved. Please try again."); break; }
    }
    setPending(null);
    reload();
  };
  const add = <NewBtn label="New status" onClick={() => { setEdit(null); setOpen(true); }} />;
  const of = (c: string) => rows.filter((s) => s.category === c);
  const disabledN = rows.filter((s) => !s.enabled).length;

  return (
    <Section title="Ticket statuses" description="The workflow states a ticket moves through, in the order it meets them." action={add}>
      <HowThisWorks id="settings-ticket-statuses">
        A status&apos;s category decides what it means: Open statuses keep the SLA clock running, Paused statuses stop
        it until the ticket moves on, and Resolved statuses end it. A new ticket starts at the first enabled Open status,
        so use the arrows to put your statuses in sequence. Statuses are disabled rather than deleted; a disabled status
        is no longer offered, and one used as a default or reopen status by an SLA policy or the General settings
        can&apos;t be disabled.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      <FormError msg={err} />
      {loading && !data ? <Loading what="statuses" />
        : rows.length === 0 ? <EmptyCta icon={CircleDot} title="No ticket statuses yet" hint="Add your first status, starting with an Open one such as New." action={add} />
        : (
          <>
            <KpiStrip>
              {STATUS_CATEGORIES.map((c) => (
                <KpiTile key={c} label={c} value={of(c).filter((s) => s.enabled).length}
                  sub={`${of(c).length} in total`} hint={`${c} statuses. Jumps to the ${c} card.`}
                  onClick={() => document.getElementById(`st-${c}`)?.scrollIntoView({ behavior: "smooth" })} />
              ))}
              <KpiTile label="Disabled" value={disabledN} tone={disabledN ? "warn" : "default"} sub="no longer offered"
                hint="Statuses switched off. They are shown greyed in their card."
                onClick={() => document.getElementById(`st-${rows.find((s) => !s.enabled)?.category || "Open"}`)?.scrollIntoView({ behavior: "smooth" })} />
            </KpiStrip>
            <div className="grid gap-3 xl:grid-cols-3">
              {STATUS_CATEGORIES.map((c) => (
                <div key={c} id={`st-${c}`}>
                  <Card title={c} subtitle={MEANING[c]}>
                    {of(c).length === 0 ? (
                      <p className="m-0 text-[12.5px] text-amber-700">No {c} status yet. Every category needs at least one.</p>
                    ) : (
                      <ol className="m-0 flex list-none flex-col gap-1.5 p-0">
                        {of(c).map((s, i, list) => (
                          <li key={s.name} className={`flex items-center gap-2 rounded-lg border border-[#EEF1F5] bg-[#FAFBFD] px-2 py-1.5 ${s.enabled ? "" : "opacity-55"}`}>
                            <div className="flex flex-col">
                              <HandleBtn title={`Move ${s.label_agent} up`} disabled={i === 0 || !!pending} onClick={() => move(s, -1)}><ArrowUp size={13} /></HandleBtn>
                              <HandleBtn title={`Move ${s.label_agent} down`} disabled={i === list.length - 1 || !!pending} onClick={() => move(s, 1)}><ArrowDown size={13} /></HandleBtn>
                            </div>
                            <span className={`h-2 w-2 shrink-0 rounded-full ${DOT[c]}`} aria-hidden />
                            <div className="min-w-0 flex-1">
                              <StatusChip s={s} />
                              <div className="mt-0.5 truncate text-[11.5px] text-[#64748B]" title={s.label_customer || ""}>
                                {s.label_customer && s.label_customer !== s.label_agent ? `Customers see “${s.label_customer}”` : "Customers see the same name"}
                                {!s.enabled && " · Disabled"}
                              </div>
                            </div>
                            <button type="button" aria-label={`Edit ${s.label_agent}`} title="Edit" onClick={() => { setEdit(s); setOpen(true); }}
                              className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#EEF1F5]"><Pencil size={14} /></button>
                            {s.enabled && <Btn busy={pending === s.name} disabled={!!pending} onClick={() => disable(s)} className="!h-7 !px-2">Disable</Btn>}
                          </li>
                        ))}
                      </ol>
                    )}
                  </Card>
                </div>
              ))}
            </div>
          </>
        )}
      {open && <TicketStatusForm row={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function TicketStatusForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const [labelAgent, setLabelAgent] = useState(row?.label_agent || "");
  const [labelCustomer, setLabelCustomer] = useState(row?.label_customer || "");
  const [category, setCategory] = useState(row?.category || "Open");
  const [color, setColor] = useState(row?.color || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!labelAgent.trim()) { setErr("Agent label is required."); return; }
    if (color.trim() && color.trim() !== (row?.color || "") && !HEX.test(color.trim())) { setErr("Use a colour like #2563EB, or leave it blank for the category colour."); return; }
    setBusy(true); setErr(null);
    // a new status goes to the end; the arrows on the list move it
    const body: any = { label_agent: labelAgent.trim(), category, label_customer: labelCustomer.trim() || null, color: color.trim() || null };
    const r = row ? await hdCall("put", `/helpdesk/ticket-statuses/${row.name}`, body) : await hdCall("post", "/helpdesk/ticket-statuses", { ...body, order: 1000 });
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? `Edit ${row.label_agent}` : "New ticket status"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Agent label" required><Input value={labelAgent} onChange={(e) => setLabelAgent(e.target.value)} placeholder="e.g. In Progress" autoFocus /></Field>
        <Field label="Customer label" hint="Leave blank to show customers the agent label."><Input value={labelCustomer} onChange={(e) => setLabelCustomer(e.target.value)} placeholder="What the customer sees" /></Field>
        <AiSuggest form="ticket_status" text={{ label_agent: labelAgent }} fields={{ category: [category, setCategory], label_customer: [labelCustomer, setLabelCustomer] }} />
        <div className="grid grid-cols-2 gap-3.5">
          <Field label="Category" required hint={MEANING[category]}>
            <Select value={category} onChange={(e) => setCategory(e.target.value)}>
              {STATUS_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </Select>
          </Field>
          <Field label="Colour" hint="Optional, e.g. #2563EB.">
            <div className="flex items-center gap-2">
              <input type="color" aria-label="Pick a colour" value={HEX.test(color) && color.length === 7 ? color : "#2563eb"} onChange={(e) => setColor(e.target.value)}
                className="h-[38px] w-10 shrink-0 cursor-pointer rounded-lg border border-[#E2E5EC] bg-white p-1" />
              <Input value={color} onChange={(e) => setColor(e.target.value)} placeholder="Category colour" />
            </div>
          </Field>
        </div>
      </div>
    </Modal>
  );
}
