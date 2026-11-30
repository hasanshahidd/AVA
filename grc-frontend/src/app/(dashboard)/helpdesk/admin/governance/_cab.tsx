"use client";

/**
 * Governance → CAB: the Change Advisory Board as one card. A KPI strip says who and what reaches the
 * board (change types and risk cells that need CAB, the quorum), then each setting is its own
 * sub-box. Settings are name / detail pairs (GET/PUT/DELETE /helpdesk/admin/governance/cab).
 * Private file: not a route.
 */
import { useState } from "react";
import { Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { RefreshBtn, useHd } from "../../_ui";
import { BoxLabel, Card, KpiStrip, KpiTile } from "../../_kit";
import { Btn, Field, FormError, Input, Modal, Section, Textarea } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { confirmDialog } from "../../_confirm";
import { EmptyAction, G, Gate, IconBtn, call, numOrNull, toList, useAct, useSave } from "./_gov_ui";

// The settings a CAB usually needs; an empty KPI tile offers to add the missing one by this name.
const QUORUM = /quorum/i;
const MEMBERS = /member|chair|approver/i;

function CabModal({ item, preset, onClose, onSaved }: { item: any | null; preset?: string; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(item?.item || preset || "");
  const [detail, setDetail] = useState(item?.detail || "");
  const [sort, setSort] = useState(item?.sort_order != null ? String(item.sort_order) : "");
  const { saving, err, save } = useSave(onSaved);
  const submit = () => save(() => call("put", `${G}/cab`, {
    item: name.trim(), detail: detail.trim() || null, sort_order: numOrNull(sort),
  }));
  return (
    <Modal open onClose={onClose} title={item ? `Edit ${item.item}` : "New CAB setting"}
      subtitle="Saving an existing setting name updates it in place."
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit} disabled={!name.trim()}>{item ? "Save changes" : "Add setting"}</Btn>
      </>}>
      <FormError msg={err} />
      <div className="space-y-3">
        <Field label="Setting" required hint={item ? "The setting name is the key and is fixed once created." : "For example Quorum, Members, Meeting cadence or Emergency approvers."}>
          <Input value={name} onChange={(e) => setName(e.target.value)} disabled={!!item} placeholder="e.g. Meeting cadence" autoFocus={!item} />
        </Field>
        <Field label="Detail"><Textarea value={detail} onChange={(e) => setDetail(e.target.value)} placeholder="e.g. 3 of 5 members, including the Change Manager" /></Field>
        <Field label="Position" hint="Lower numbers are shown first."><Input type="number" value={sort} onChange={(e) => setSort(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

export function CabTab() {
  const hd = useHd<any>(`${G}/cab`);
  const ct = useHd<any>(`${G}/change-types`);
  const rm = useHd<any>(`${G}/risk-matrix`);
  const { err, busy, act } = useAct(hd.reload);
  const [edit, setEdit] = useState<{ item: any | null; preset?: string } | null>(null);
  const items: any[] = toList(hd.data, "items");
  const types: any[] = toList(ct.data, "change_types");
  const cells: any[] = toList(rm.data, "cells");
  const quorum = items.find((c) => QUORUM.test(c.item || ""));
  const members = items.find((c) => MEMBERS.test(c.item || ""));
  const cabTypes = types.filter((t) => t.requires_cab);
  const cabCells = cells.filter((c) => c.cab_required);
  const remove = async (c: any) => {
    if (!(await confirmDialog({ message: `Delete the CAB setting “${c.item}”? This cannot be undone.`, confirmLabel: "Delete", danger: true }))) return;
    act(`del${c.id}`, () => call("delete", `${G}/cab/${c.id}`));
  };
  const openOrAdd = (row: any, preset: string) => setEdit(row ? { item: row } : { item: null, preset });
  const add = <Btn variant="primary" icon={<Plus size={14} />} onClick={() => setEdit({ item: null })}>New setting</Btn>;

  return (
    <Section title="Change Advisory Board" description="Who reviews a change before it goes ahead, and how the board works."
      action={<div className="flex items-center gap-2"><RefreshBtn onClick={hd.reload} loading={hd.loading} />{add}</div>}>
      <HowThisWorks id="gov-cab">
        A change goes to the CAB when its change type needs CAB review, or when its cell in the risk matrix is marked
        CAB required. Emergency changes go to the Emergency CAB. Record here how your board works: its members, the
        quorum it needs to decide, how often it meets and who can approve an emergency change.
      </HowThisWorks>
      <KpiStrip>
        <KpiTile label="Change types to CAB" value={ct.loading ? "…" : `${cabTypes.length} of ${types.length}`}
          sub={cabTypes.map((t) => t.name).join(", ") || "none need CAB"} hint="Change types that always need CAB review. Opens Change types."
          href="/helpdesk/settings/approvals?tab=change-types" />
        <KpiTile label="Risk cells to CAB" value={rm.loading ? "…" : `${cabCells.length} of ${cells.length}`}
          sub="force CAB whatever the type" hint="Impact × likelihood cells marked CAB required. Opens the risk matrix."
          href="/helpdesk/settings/approvals?tab=risk-matrix" />
        <KpiTile label="Quorum" value={quorum ? <span className="text-[15px]">{quorum.detail || "Set"}</span> : "Not set"} tone={quorum ? "default" : "warn"}
          sub={quorum ? quorum.item : "add how many must agree"} hint={quorum ? "Edit the quorum setting." : "Add a Quorum setting."}
          onClick={() => openOrAdd(quorum, "Quorum")} />
        <KpiTile label="Members" value={members ? <span className="text-[15px]">{members.detail || "Set"}</span> : "Not set"} tone={members ? "default" : "warn"}
          sub={members ? members.item : "add who sits on the board"} hint={members ? "Edit the members setting." : "Add a Members setting."}
          onClick={() => openOrAdd(members, "Members")} />
      </KpiStrip>
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="CAB settings">
        {items.length === 0 ? (
          <EmptyAction icon={ShieldCheck} title="No CAB settings yet. Add your first."
            hint="Start with the members and the quorum, then the meeting cadence and emergency approvers."
            action={add} />
        ) : (
          <Card title="Board settings" subtitle={`${items.length} setting${items.length === 1 ? "" : "s"}, in the order shown`}>
            <div className="grid gap-3 md:grid-cols-2">
              {items.map((c) => (
                <div key={c.id} className="rounded-lg border border-[#EEF1F5] bg-[#FAFBFD] p-3">
                  <div className="flex items-start justify-between gap-2">
                    <BoxLabel>{c.item}</BoxLabel>
                    <div className="-mt-1 flex shrink-0 gap-1">
                      <IconBtn title={`Edit ${c.item}`} onClick={() => setEdit({ item: c })}><Pencil size={14} /></IconBtn>
                      <IconBtn title={`Delete ${c.item}`} danger disabled={busy === `del${c.id}`} onClick={() => remove(c)}><Trash2 size={14} /></IconBtn>
                    </div>
                  </div>
                  <p className="m-0 whitespace-pre-wrap text-[13px] text-[#334155]">
                    {c.detail || <span className="text-[#94A3B8]">No detail yet: edit to describe it.</span>}
                  </p>
                </div>
              ))}
            </div>
          </Card>
        )}
      </Gate>
      {edit && <CabModal item={edit.item} preset={edit.preset} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); hd.reload(); }} />}
    </Section>
  );
}
