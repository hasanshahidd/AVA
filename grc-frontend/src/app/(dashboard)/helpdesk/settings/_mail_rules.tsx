"use client";

/**
 * Settings → Email: sub-tabs "Settings" (the existing EmailSection), "Rules" (mailbox
 * rules + Test box + blocked senders) and "Intake log" (what happened to each inbound mail).
 * Backend: helpdesk_native/mail_rules.py (/helpdesk/mail-rules, /mail-intake-log,
 * /mail-blocked-senders).
 */
import { useState } from "react";
import Link from "next/link";
import { ArrowDown, ArrowUp, Filter, Inbox, Pencil, Plus, Trash2, X } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, timeAgo, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, Textarea, Toggle, hdCall, useConfirmDelete } from "../_admin";
import { EmailSection } from "./_sections";
import { HowItWorks } from "./_guide";
import { useQueryParam } from "@/lib/useQueryParam";

const SUBTABS = [
  { key: "settings", label: "Settings" },
  { key: "rules", label: "Rules" },
  { key: "log", label: "Intake log" },
] as const;

export function EmailTabs() {
  const [sub, setSub] = useQueryParam("sub", "settings", SUBTABS.map((t) => t.key)); // in the URL: Back/reload keep it
  return (
    <div className="flex flex-col gap-4">
      <div className="flex gap-1 border-b border-[#E2E5EC]">
        {SUBTABS.map((t) => (
          <button key={t.key} onClick={() => setSub(t.key)}
            className={`-mb-px border-b-2 px-3 py-2 text-[12.5px] font-semibold ${
              sub === t.key ? "border-[#005B96] text-[#005B96]" : "border-transparent text-[#64748B] hover:text-[#334155]"}`}>
            {t.label}
          </button>
        ))}
      </div>
      {sub === "settings" && <EmailSection />}
      {sub === "rules" && <MailRulesSection />}
      {sub === "log" && <IntakeLogSection />}
    </div>
  );
}

// ── labels ──────────────────────────────────────────────────────────────────
const FIELDS: Record<string, string> = {
  from: "From address", from_domain: "From domain", subject: "Subject", to: "To / Cc mailbox", header: "Header",
};
const OPS: Record<string, string> = { contains: "contains", equals: "equals", regex: "matches regex", present: "is present" };
const ACTIONS: Record<string, string> = {
  route: "Route the new ticket", ignore: "Ignore (drop the mail)", block_sender: "Block the sender", spam: "Mark as spam",
};
const PROCESSES: Record<string, string> = {
  incident: "Incident", service_request: "Service request", problem: "Problem", change: "Change", question: "Question",
};
const HEADER_PICKS = ["Auto-Submitted", "X-Autoreply", "X-Autorespond", "Precedence", "List-Id", "List-Unsubscribe", "X-Mailer"];
const OUTCOME_CLS: Record<string, string> = {
  created: "bg-emerald-50 text-emerald-700", threaded: "bg-sky-50 text-sky-700", ignored: "bg-slate-100 text-slate-600",
  blocked: "bg-rose-50 text-rose-700", spam: "bg-amber-50 text-amber-700", loop_guard: "bg-violet-50 text-violet-700",
};
const OUTCOME_LABEL: Record<string, string> = {
  created: "Ticket created", threaded: "Added to ticket", ignored: "Ignored by rule", blocked: "Blocked sender",
  spam: "Marked as spam", loop_guard: "Skipped (machine mail)",
};

function OutcomeChip({ o }: { o: string }) {
  return <span className={`inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-[11.5px] font-medium ${OUTCOME_CLS[o] || "bg-slate-100 text-slate-600"}`}>{OUTCOME_LABEL[o] || o}</span>;
}

const condText = (c: any) =>
  `${c.field === "header" ? c.header : FIELDS[c.field]} ${OPS[c.op]}${c.op === "present" ? "" : ` “${c.value}”`}`;

function useMasters() {
  const types = useHd<{ ticket_types: any[] }>("/helpdesk/ticket-types");
  const prios = useHd<{ priorities: any[] }>("/helpdesk/priorities");
  const depts = useHd<{ departments: any[] }>("/helpdesk/departments");
  const teams = useHd<{ teams: any[] }>("/helpdesk/teams");
  const tags = useHd<{ tags: any[] }>("/helpdesk/tags");
  const items = useHd<{ requests: any[] }>("/helpdesk/admin/catalogue/requests"); // r18: request item routing
  return {
    types: types.data?.ticket_types || [], prios: prios.data?.priorities || [], depts: depts.data?.departments || [],
    teams: teams.data?.teams || [], tags: tags.data?.tags || [],
    items: (items.data?.requests || []).filter((r: any) => r.enabled !== false),
  };
}

function actionText(r: any, m: ReturnType<typeof useMasters>) {
  if (r.action !== "route") return ACTIONS[r.action];
  const name = (list: any[], id: any, key = "name") => list.find((x) => x.id === id)?.[key] || `#${id}`;
  const parts = [
    r.set_process && `process ${PROCESSES[r.set_process]}`,
    r.set_ticket_type_id && `type ${name(m.types, r.set_ticket_type_id)}`,
    r.set_priority_id && `priority ${name(m.prios, r.set_priority_id)}`,
    r.set_department_id && `department ${name(m.depts, r.set_department_id)}`,
    r.set_team_id && `team ${name(m.teams, r.set_team_id, "team_name")}`,
    r.set_request_item_id && `request item ${name(m.items, r.set_request_item_id)}`,
    r.add_tag && `tag ${r.add_tag}`,
  ].filter(Boolean);
  return `Set ${parts.join(", ")}${r.continue_matching ? " · then keep checking" : ""}`;
}

// ── Rules ───────────────────────────────────────────────────────────────────
export function MailRulesSection() {
  const { data, loading, error, reload } = useHd<{ rules: any[] }>("/helpdesk/mail-rules");
  const masters = useMasters();
  const del = useConfirmDelete();
  const [edit, setEdit] = useState<any | null | undefined>(undefined);
  const [err, setErr] = useState<string | null>(null);
  const rules = data?.rules || [];

  const move = async (i: number, dir: -1 | 1) => {
    const ids = rules.map((r) => r.id);
    [ids[i], ids[i + dir]] = [ids[i + dir], ids[i]];
    const r = await hdCall("post", "/helpdesk/mail-rules/reorder", { ids });
    r.ok ? reload() : setErr(r.error || "Reorder failed.");
  };
  const toggle = async (r: any) => {
    const res = await hdCall("put", `/helpdesk/mail-rules/${r.id}`, { ...r, enabled: !r.enabled });
    res.ok ? reload() : setErr(res.error || "Update failed.");
  };

  return (
    <div className="flex flex-col gap-4">
      <Section title="Mailbox rules" description="Decide what happens to inbound email before it becomes a ticket."
        action={<NewBtn label="New rule" onClick={() => setEdit(null)} />}>
        <HowItWorks>
          Every email that reaches a Help Desk mailbox is checked against these rules from top to bottom, before it
          becomes a ticket or a reply. The first rule that matches decides. A routing rule with “keep checking later
          rules” lets the rules below it add values it did not set (the higher rule wins a conflict; tags add up).
          Ignore, Block sender and Mark as spam drop the mail: no ticket and no auto-reply, and the drop is listed in
          the Intake log. Block sender also adds the address to the blocked list below, so its later mail is dropped
          even if you turn the rule off. Routing only shapes new tickets; replies to an existing ticket are never
          re-routed. Our own notification emails and bounces are always skipped first by the built-in loop guard.
          Start by keeping the built-in “Ignore auto-replies and bulk mail” rule on, then add a rule and check it with
          the Test box before you rely on it.
        </HowItWorks>
        {error && <ErrorBanner msg={error} />}
        <FormError msg={err} />
        {loading ? <Loading what="rules" /> : rules.length === 0 ? (
          <Empty icon={Filter} title="Add your first rule" hint="For example: mail from @vendor.com goes to the Procurement team." />
        ) : (
          <Table head={["Order", "Rule", "When", "Then", "On", ""]}>
            {rules.map((r, i) => (
              <tr key={r.id} className="align-top hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5">
                  <div className="flex gap-0.5">
                    <button aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}
                      className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB] disabled:opacity-30"><ArrowUp size={14} /></button>
                    <button aria-label="Move down" disabled={i === rules.length - 1} onClick={() => move(i, 1)}
                      className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB] disabled:opacity-30"><ArrowDown size={14} /></button>
                  </div>
                </td>
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">
                  {r.name}
                  {r.builtin && <span className="ml-2 rounded-full bg-[#005B96]/10 px-2 py-0.5 text-[11px] font-semibold text-[#005B96]">Built-in</span>}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                  {r.conditions.map((c: any, k: number) => (
                    <div key={k}>{k > 0 && <span className="font-semibold text-[#94A3B8]">{r.match === "any" ? "or " : "and "}</span>}{condText(c)}</div>
                  ))}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{actionText(r, masters)}</td>
                <td className="px-4 py-2.5"><Toggle checked={r.enabled} onChange={() => toggle(r)} /></td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end gap-1">
                    <button aria-label="Edit rule" onClick={() => setEdit(r)}
                      className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                    {!r.builtin && (
                      <button aria-label="Delete rule" disabled={del.pending === String(r.id)}
                        onClick={() => del.run(String(r.id), r.name, () => hdCall("delete", `/helpdesk/mail-rules/${r.id}`), reload)}
                        className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Section>
      <RuleTester />
      <BlockedSenders />
      {edit !== undefined && (
        <RuleForm row={edit} masters={masters} onClose={() => setEdit(undefined)} onSaved={() => { setEdit(undefined); reload(); }} />
      )}
    </div>
  );
}

const blankCond = () => ({ field: "from_domain", op: "equals", value: "", header: "" });

function RuleForm({ row, masters, onClose, onSaved }: { row: any | null; masters: ReturnType<typeof useMasters>; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<any>(() => row ? { ...row, conditions: row.conditions.map((c: any) => ({ header: "", ...c })) } : {
    name: "", enabled: true, match: "all", conditions: [blankCond()], action: "route", continue_matching: false,
    set_process: "", set_ticket_type_id: "", set_priority_id: "", set_department_id: "", set_team_id: "", set_request_item_id: "", add_tag: "",
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (patch: any) => setF({ ...f, ...patch });
  const setCond = (i: number, patch: any) => set({ conditions: f.conditions.map((c: any, k: number) => (k === i ? { ...c, ...patch } : c)) });
  const num = (v: any) => (v === "" || v == null ? null : Number(v));

  const save = async () => {
    if (!f.name.trim()) { setErr("Give the rule a name."); return; }
    setBusy(true); setErr(null);
    const body = {
      name: f.name.trim(), enabled: f.enabled, match: f.match, action: f.action, continue_matching: f.continue_matching,
      conditions: f.conditions.map((c: any) => ({ field: c.field, op: c.op, value: c.op === "present" ? "" : c.value, header: c.field === "header" ? c.header : null })),
      set_process: f.set_process || null, set_ticket_type_id: num(f.set_ticket_type_id), set_priority_id: num(f.set_priority_id),
      set_department_id: num(f.set_department_id), set_team_id: num(f.set_team_id),
      set_request_item_id: num(f.set_request_item_id), add_tag: f.add_tag || null,
    };
    const r = row ? await hdCall("put", `/helpdesk/mail-rules/${row.id}`, body) : await hdCall("post", "/helpdesk/mail-rules", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title={row ? "Edit mailbox rule" : "New mailbox rule"}
      subtitle="Conditions are not case-sensitive. Regex is checked against the first 500 characters, gets 50 ms per condition (a slow one counts as no match), and can't repeat a group that already repeats, like (a+)+."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save rule</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-4">
        <Field label="Name" required><Input value={f.name} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Vendor mail to Procurement" autoFocus /></Field>
        <div className="rounded-xl border border-[#E2E5EC] p-3.5">
          <div className="mb-2 flex flex-wrap items-center gap-2 text-[12.5px] font-semibold text-[#334155]">
            When
            <Select value={f.match} onChange={(e) => set({ match: e.target.value })} className="!w-auto">
              <option value="all">all conditions match</option>
              <option value="any">any condition matches</option>
            </Select>
          </div>
          <div className="flex flex-col gap-2">
            {f.conditions.map((c: any, i: number) => (
              <div key={i} className="flex flex-wrap items-center gap-2">
                <Select value={c.field} onChange={(e) => setCond(i, { field: e.target.value })} className="!w-40">
                  {Object.entries(FIELDS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
                {c.field === "header" && (
                  <>
                    <Input list="hd-header-picks" value={c.header} onChange={(e) => setCond(i, { header: e.target.value })} placeholder="Header name" className="!w-40" />
                    <datalist id="hd-header-picks">{HEADER_PICKS.map((h) => <option key={h} value={h} />)}</datalist>
                  </>
                )}
                <Select value={c.op} onChange={(e) => setCond(i, { op: e.target.value })} className="!w-36">
                  {Object.entries(OPS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
                {c.op !== "present" && (
                  <Input value={c.value} maxLength={200} onChange={(e) => setCond(i, { value: e.target.value })}
                    placeholder={c.op === "regex" ? "e.g. ^\\[newsletter\\]" : c.field === "from_domain" ? "e.g. vendor.com" : "value"} className="!w-auto flex-1" />
                )}
                {f.conditions.length > 1 && (
                  <button aria-label="Remove condition" onClick={() => set({ conditions: f.conditions.filter((_: any, k: number) => k !== i) })}
                    className="grid h-8 w-8 place-items-center rounded-lg text-rose-500 hover:bg-rose-50"><X size={14} /></button>
                )}
              </div>
            ))}
          </div>
          {f.conditions.length < 10 && (
            <Btn className="mt-2" icon={<Plus size={14} />} onClick={() => set({ conditions: [...f.conditions, blankCond()] })}>Add condition</Btn>
          )}
        </div>
        <Field label="Then">
          <Select value={f.action} onChange={(e) => set({ action: e.target.value })}>
            {Object.entries(ACTIONS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </Select>
        </Field>
        {f.action === "route" ? (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Process">
              <Select value={f.set_process || ""} onChange={(e) => set({ set_process: e.target.value })}>
                <option value="">— Keep default —</option>
                {Object.entries(PROCESSES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </Select>
            </Field>
            <Field label="Ticket type">
              <Select value={f.set_ticket_type_id ?? ""} onChange={(e) => set({ set_ticket_type_id: e.target.value })}>
                <option value="">— Keep default —</option>
                {masters.types.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </Select>
            </Field>
            <Field label="Priority">
              <Select value={f.set_priority_id ?? ""} onChange={(e) => set({ set_priority_id: e.target.value })}>
                <option value="">— Keep default —</option>
                {masters.prios.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </Select>
            </Field>
            <Field label="Department">
              <Select value={f.set_department_id ?? ""} onChange={(e) => set({ set_department_id: e.target.value })}>
                <option value="">— Keep default —</option>
                {masters.depts.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
              </Select>
            </Field>
            <Field label="Team" hint="The assignment engine then picks an agent in this team.">
              <Select value={f.set_team_id ?? ""} onChange={(e) => set({ set_team_id: e.target.value })}>
                <option value="">— Keep default —</option>
                {masters.teams.map((t) => <option key={t.id} value={t.id}>{t.team_name}</option>)}
              </Select>
            </Field>
            <Field label="Request item" hint="The mail becomes a request for this catalogue item.">
              <Select value={f.set_request_item_id ?? ""} onChange={(e) => set({ set_request_item_id: e.target.value })}>
                <option value="">— None —</option>
                {masters.items.map((r: any) => <option key={r.id} value={r.id}>{r.name}</option>)}
              </Select>
            </Field>
            <Field label="Add tag" hint="Pick an existing tag or type a new one.">
              <Input list="hd-tag-picks" value={f.add_tag || ""} maxLength={140} onChange={(e) => set({ add_tag: e.target.value })} placeholder="e.g. Vendor" />
              <datalist id="hd-tag-picks">{masters.tags.map((t) => <option key={t.name} value={t.name} />)}</datalist>
            </Field>
            <div className="sm:col-span-2">
              <Toggle checked={f.continue_matching} onChange={(v) => set({ continue_matching: v })} label="Keep checking later rules after this one matches" />
            </div>
          </div>
        ) : (
          <p className="m-0 text-[12.5px] text-[#64748B]">
            {f.action === "block_sender" ? "The mail is dropped and its sender is added to the blocked list; their later mail is dropped too until you unblock them."
              : f.action === "spam" ? "The mail is dropped and listed as spam in the Intake log. No ticket, no auto-reply."
              : "The mail is dropped and listed in the Intake log. No ticket, no auto-reply."}
          </p>
        )}
        <Toggle checked={f.enabled} onChange={(v) => set({ enabled: v })} label="Rule is on" />
      </div>
    </Modal>
  );
}

function RuleTester() {
  const [s, setS] = useState({ sender: "", to: "", subject: "", headers: "" });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [out, setOut] = useState<any | null>(null);
  const run = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/mail-rules/test", s);
    setBusy(false);
    r.ok ? setOut(r.data) : setErr(r.error || "Test failed.");
  };
  const set = (k: string) => (e: any) => setS({ ...s, [k]: e.target.value });
  return (
    <Section title="Test the rules" description="Paste a sample email. Nothing is saved, blocked or created.">
      <div className="grid grid-cols-1 gap-3 rounded-xl border border-[#E2E5EC] bg-white p-4 lg:grid-cols-2">
        <div className="flex flex-col gap-3">
          <Field label="From"><Input value={s.sender} onChange={set("sender")} placeholder="someone@vendor.com" /></Field>
          <Field label="To / Cc"><Input value={s.to} onChange={set("to")} placeholder="helpdesk@yourbank.com" /></Field>
          <Field label="Subject"><Input value={s.subject} onChange={set("subject")} placeholder="Out of office: re your request" /></Field>
          <Field label="Headers" hint="Optional. One per line, e.g. Auto-Submitted: auto-replied">
            <Textarea rows={3} value={s.headers} onChange={set("headers")} placeholder={"Auto-Submitted: auto-replied\nPrecedence: bulk"} />
          </Field>
          <div><Btn variant="primary" busy={busy} onClick={run}>Run test</Btn></div>
          <FormError msg={err} />
        </div>
        <div className="text-[12.5px] text-[#334155]">
          {!out ? <p className="m-0 text-[#94A3B8]">The result shows here: what would happen, which rule decided it, and which rules matched.</p> : (
            <div className="flex flex-col gap-2.5">
              <div className="flex items-center gap-2"><span className="font-semibold">Result:</span> <OutcomeChip o={out.outcome} /></div>
              {out.loop_guard && <div>Skipped by the built-in loop guard ({out.loop_guard}) before any rule runs.</div>}
              {out.deciding_rule && <div>Decided by <span className="font-semibold">{out.deciding_rule.name}</span>.</div>}
              {out.outcome === "blocked" && !out.deciding_rule && <div>The sender is on the blocked list.</div>}
              {Object.keys(out.sets || {}).length > 0 && <div>New ticket gets: {Object.entries(out.sets).map(([k, v]) => `${k.replace(/_id$/, "")} ${v}`).join(", ")}</div>}
              {out.tags?.length > 0 && <div>Tags: {out.tags.join(", ")}</div>}
              <div className="mt-1 rounded-lg border border-[#E2E5EC]">
                {out.rules.map((r: any) => (
                  <div key={r.id} className="flex items-center justify-between border-b border-[#F1F5F9] px-3 py-1.5 last:border-0">
                    <span className={r.enabled ? "" : "text-[#94A3B8]"}>{r.name}{!r.enabled && " (off)"}</span>
                    <span className={r.applied ? "font-semibold text-emerald-700" : r.matches ? "text-amber-700" : "text-[#94A3B8]"}>
                      {r.applied ? "applied" : r.matches ? (r.enabled ? "matches, not reached" : "would match") : "no match"}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </Section>
  );
}

function BlockedSenders() {
  const { data, loading, error, reload } = useHd<{ senders: any[] }>("/helpdesk/mail-blocked-senders");
  const del = useConfirmDelete();
  const rows = data?.senders || [];
  return (
    <Section title="Blocked senders" description="Added by Block sender rules. Their mail is dropped before the rules run.">
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="blocked senders" /> : rows.length === 0 ? (
        <p className="m-0 rounded-xl border border-dashed border-[#CBD5E1] bg-white px-4 py-4 text-[12.5px] text-[#64748B]">
          Nobody is blocked. Add a rule with the action “Block the sender” to block an address the first time it mails in.
        </p>
      ) : (
        <Table head={["Address", "Blocked", ""]}>
          {rows.map((b) => (
            <tr key={b.id} className="hover:bg-[#F9FAFC]">
              <td className="px-4 py-2.5 font-medium text-[#0F172A]">{b.address}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{timeAgo(b.created_at)}</td>
              <td className="px-4 py-2.5 text-right">
                <Btn disabled={del.pending === String(b.id)}
                  onClick={() => del.run(String(b.id), `block on ${b.address}`, () => hdCall("delete", `/helpdesk/mail-blocked-senders/${b.id}`), reload)}>
                  Unblock
                </Btn>
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Section>
  );
}

// ── Intake log ──────────────────────────────────────────────────────────────
export function IntakeLogSection() {
  const [outcome, setOutcome] = useState("");
  const { data, loading, error, reload } = useHd<{ entries: any[] }>(`/helpdesk/mail-intake-log?limit=200${outcome ? `&outcome=${outcome}` : ""}`);
  const rows = data?.entries || [];
  return (
    <Section title="Intake log" description="The last 200 inbound emails and what happened to each (kept 30 days)."
      action={<div className="flex items-center gap-2">
        <Select value={outcome} onChange={(e) => setOutcome(e.target.value)} className="!w-48">
          <option value="">All outcomes</option>
          {Object.entries(OUTCOME_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </Select>
        <Btn onClick={reload}>Refresh</Btn>
      </div>}>
      <HowItWorks>
        Each email the mailboxes receive leaves one line here: a new ticket, a reply added to an existing ticket, or
        why it was dropped (which rule ignored it, a blocked sender, spam, or the loop guard skipping our own
        notifications and bounces). Mailboxes are checked every 2 minutes. If a requester says their email never
        became a ticket, look them up here, then adjust the rule on the Rules tab.
      </HowItWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="intake log" /> : rows.length === 0 ? (
        <Empty icon={Inbox} title={outcome ? "No emails with this outcome" : "No inbound email yet"}
          hint="Connect a mailbox under Email accounts and turn on incoming mail; new mail appears here after the next check." />
      ) : (
        <Table head={["Received", "From", "Subject", "Outcome", "Why", "Ticket"]}>
          {rows.map((e) => (
            <tr key={e.id} className="align-top hover:bg-[#F9FAFC]">
              <td className="whitespace-nowrap px-4 py-2.5 text-[12.5px] text-[#475569]" title={e.mailbox || ""}>{timeAgo(e.received_at)}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#0F172A]">{e.from || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#334155]">{e.subject || "—"}</td>
              <td className="px-4 py-2.5"><OutcomeChip o={e.outcome} /></td>
              <td className="px-4 py-2.5 text-[12px] text-[#64748B]">{e.rule_name ? `Rule: ${e.rule_name}` : e.detail || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px]">
                {e.ticket ? <Link href={`/helpdesk/tickets/${e.ticket}`} className="font-semibold text-[#005B96] hover:underline">#{e.ticket}</Link> : "—"}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Section>
  );
}
