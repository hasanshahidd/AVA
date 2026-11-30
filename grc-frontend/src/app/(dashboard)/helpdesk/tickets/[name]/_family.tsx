"use client";

/**
 * Parent / child tickets (ui-polish) on the ticket's right rail. Any ticket can be
 * the child of one other ticket, on any process. From the parent: link existing
 * tickets, create a new child, and choose whether resolving the parent resolves its
 * open children. From the child: see, set or clear the parent. Backend:
 * /helpdesk/tickets/{name}/children|parent (ticket_family.py); the detail API
 * carries `family`. Separate from the major-incident children (_major.tsx).
 */
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { GitFork, Plus, X } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { RichEditor } from "@/components/editor/RichEditor";
import { Btn, Field, FormError, Input, Modal, Select, Toggle, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { statusName } from "../../_ui";
import { LinkedBy } from "./_related";

type Ref = { name: string; subject?: string | null; process?: string | null; status?: string | null; resolved?: boolean; linked_by_name?: string | null; linked_at?: string | null };
export type FamilyBlock = { parent: Ref | null; children: Ref[]; resolve_children: boolean };

const CARD = "rounded-lg border border-slate-200 bg-white p-3";
const HEAD = "mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400";
const PROCESSES: [string, string][] = [
  ["", "Same as this ticket"], ["incident", "Incident"], ["service_request", "Service request"],
  ["problem", "Problem"], ["change", "Change"],
];
const ids = (s: string) => Array.from(new Set(s.split(/[\s,]+/).map((x) => Number(x.replace(/^#/, ""))).filter((n) => n > 0)));

function RefRow({ r, onRemove, why }: { r: Ref; onRemove?: () => void; why?: string }) {
  return (
    <li className="text-[12.5px]">
      <div className="flex items-center gap-1.5">
        <Link href={`/helpdesk/tickets/${encodeURIComponent(r.name)}`} className="flex min-w-0 flex-1 items-center gap-1.5 hover:underline">
          <span className="font-mono text-[11px] text-[var(--color-base)]">#{r.name}</span>
          <span className={`min-w-0 flex-1 truncate ${r.resolved ? "text-slate-400 line-through" : "text-slate-700"}`}>{r.subject || "(no subject)"}</span>
          {r.status && <span className="shrink-0 text-[10.5px] text-slate-400">{statusName(r.status)}</span>}
          {why && <span className="shrink-0 rounded-full border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] font-medium text-slate-500">{why}</span>}
        </Link>
        {onRemove && <button onClick={onRemove} aria-label={`Unlink #${r.name}`} className="text-slate-300 hover:text-rose-500"><X size={13} /></button>}
      </div>
      <LinkedBy r={r} />
    </li>
  );
}

function NewChildModal({ name, onClose }: { name: string; onClose: () => void }) {
  const router = useRouter();
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [process, setProcess] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    if (!subject.trim()) { setErr("Give the child ticket a subject."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/children/new`,
      { subject: subject.trim(), description: description || null, process: process || null });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Couldn't create the child ticket."); return; }
    router.push(`/helpdesk/tickets/${r.data?.name}`);
  };
  return (
    <Modal open wide onClose={() => !busy && onClose()} title={`New child of #${name}`}
      subtitle="It gets this ticket's requester, priority, team, department, customer and location."
      footer={<>
        <Btn variant="ghost" onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} onClick={save}>Create child ticket</Btn>
      </>}>
      <div className="flex flex-col gap-3.5">
        <FormError msg={err} />
        <Field label="Subject" required><Input aria-label="Child ticket subject" autoFocus value={subject} maxLength={300} onChange={(e) => setSubject(e.target.value)} /></Field>
        <Field label="Process"><Select aria-label="Child ticket process" value={process} onChange={(e) => setProcess(e.target.value)}>
          {PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </Select></Field>
        <Field label="Description"><RichEditor value={description} onChange={setDescription} minHeight={140} ariaLabel="Child ticket description" placeholder="What this part of the work covers…" /></Field>
      </div>
    </Modal>
  );
}

export function TicketFamily({ name, family, onChanged }: { name: string; family?: FamilyBlock | null; onChanged: () => void }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const [add, setAdd] = useState("");
  const [parent, setParent] = useState("");
  const [creating, setCreating] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}`;
  const kids = family?.children || [];
  if (!family || (!canEdit && !family.parent && !kids.length)) return null;

  const run = async (call: Promise<{ ok: boolean; data?: any; error?: string }>, after?: (d: any) => void) => {
    setErr(null); setNote(null);
    const r = await call;
    if (!r.ok) { setErr(r.error || "Couldn't update the parent / child links."); return; }
    after?.(r.data);
    onChanged();
  };
  const linkChildren = () => run(hdCall("post", `${base}/children`, { ticket_ids: ids(add) }), (d) => {
    setAdd("");
    const skipped = (d?.skipped || []) as { name: string; error: string }[];
    if (skipped.length) setNote(skipped.map((s) => `#${s.name}: ${s.error}`).join(" · "));
  });

  return (
    <div className={CARD}>
      <div className={HEAD}>
        <GitFork size={13} /> Parent &amp; child tickets
        {canEdit && <button onClick={() => setCreating(true)} className="ml-auto inline-flex items-center gap-0.5 font-semibold normal-case text-[var(--color-base)] hover:underline"><Plus size={12} /> New child</button>}
      </div>
      <HowThisWorks id="ticket-family">
        Split big work into child tickets on any process. <b>New child</b> opens one that inherits this ticket&apos;s requester,
        priority, team and location; or type ticket numbers to link existing ones. A ticket has one parent, and a link
        that would make a loop is refused. Tick &quot;Resolve children with this ticket&quot; and resolving this ticket resolves
        every open child with the same resolution code (each child&apos;s workflow still applies). Every link change is audited.
      </HowThisWorks>
      <div className="mt-2 space-y-2.5">
        <div>
          <div className="mb-1 text-[11px] font-medium text-slate-400">Parent</div>
          {family.parent ? (
            <ul><RefRow r={family.parent} why="Parent: set by an agent" onRemove={canEdit ? () => run(hdCall("put", `${base}/parent`, { parent_id: null })) : undefined} /></ul>
          ) : canEdit ? (
            <form className="flex gap-1.5" onSubmit={(e) => { e.preventDefault(); const [p] = ids(parent); if (p) run(hdCall("put", `${base}/parent`, { parent_id: p }), () => setParent("")); }}>
              <Input value={parent} onChange={(e) => setParent(e.target.value)} placeholder="Parent ticket #" aria-label="Parent ticket number" className="!py-1 !text-[12px]" />
              <Btn type="submit" disabled={!ids(parent).length}>Set</Btn>
            </form>
          ) : <p className="text-xs text-slate-400">No parent.</p>}
        </div>
        <div>
          <div className="mb-1 text-[11px] font-medium text-slate-400">Children ({kids.length})</div>
          {kids.length === 0 && <p className="text-xs text-slate-400">{canEdit ? "No children yet: create one with New child, or link existing tickets below." : "No child tickets."}</p>}
          <ul className="space-y-1">
            {kids.map((c) => <RefRow key={c.name} r={c} why="Child: grouped by an agent" onRemove={canEdit ? () => run(hdCall("delete", `${base}/children/${encodeURIComponent(c.name)}`)) : undefined} />)}
          </ul>
          {canEdit && (
            <form className="mt-1.5 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (ids(add).length) linkChildren(); }}>
              <Input value={add} onChange={(e) => setAdd(e.target.value)} placeholder="Link tickets, e.g. 41, 42" aria-label="Link child tickets by number" className="!py-1 !text-[12px]" />
              <Btn type="submit" disabled={!ids(add).length}>Link</Btn>
            </form>
          )}
        </div>
        {canEdit && (kids.length > 0 || family.resolve_children) && (
          <Toggle checked={family.resolve_children} label="Resolve children with this ticket"
            onChange={(v) => run(hdCall("put", `${base}/children/options`, { resolve_children: v }))} />
        )}
        {note && <p className="text-xs text-amber-700">{note}</p>}
        {err && <p className="text-xs text-rose-600">{err}</p>}
      </div>
      {creating && <NewChildModal name={name} onClose={() => setCreating(false)} />}
    </div>
  );
}
