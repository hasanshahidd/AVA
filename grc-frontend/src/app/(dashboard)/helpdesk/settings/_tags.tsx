"use client";

/**
 * Settings → Tags. Agents create tags on the fly from a ticket's Tags card; here
 * an admin renames, recolours or deletes them.
 *   GET    /helpdesk/tags            (with ticket counts)
 *   PUT    /helpdesk/tags/{id}       {name?, color?}
 *   DELETE /helpdesk/tags/{id}       (unlinks it from every ticket)
 */
import { useState } from "react";
import Link from "next/link";
import { Pencil, Tag } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, Section, hdCall, useConfirmDelete } from "../_admin";
import { TAG_COLORS, TagChip } from "../_tagchip";

type TagRow = { id: number; name: string; color?: string | null; tickets: number };

export function TagsSection() {
  const { data, loading, error, reload } = useHd<{ tags: TagRow[] }>("/helpdesk/tags");
  const [edit, setEdit] = useState<TagRow | null>(null);
  const del = useConfirmDelete();
  const rows = data?.tags || [];

  return (
    <Section title="Tags" description="Labels agents put on tickets to group and filter them (for example “vpn”, “vip”, “waiting-on-vendor”).">
      <div className="rounded-lg border border-[#E2E5EC] bg-white px-3.5 py-2.5 text-[12.5px] text-[#475569]">
        <b className="text-[#0F172A]">How this works:</b> agents add tags from the <b>Tags</b> card on a ticket (typing a new name creates it),
        or a macro adds them. The <Link href="/helpdesk/tickets" className="font-medium text-[#005B96] hover:underline">ticket list</Link> filters
        by tag. Rename a tag here and every ticket follows; deleting it removes it from all tickets.
      </div>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="tags" />
        : rows.length === 0 ? <Empty icon={Tag} title="No tags yet" hint="Open any ticket and add your first tag from its Tags card." />
        : (
          <Table head={["Tag", "Tickets", ""]}>
            {rows.map((t) => (
              <tr key={t.id} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5"><TagChip name={t.name} color={t.color} /></td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                  {t.tickets ? <Link href={`/helpdesk/tickets?tag=${encodeURIComponent(t.name)}`} className="hover:text-[#005B96] hover:underline">{t.tickets}</Link> : 0}
                </td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end gap-1.5">
                    <Btn onClick={() => setEdit(t)} icon={<Pencil size={13} />}>Edit</Btn>
                    <Btn variant="danger" busy={del.pending === String(t.id)}
                      onClick={() => del.run(String(t.id), t.name, () => hdCall("delete", `/helpdesk/tags/${t.id}`), reload)}>Delete</Btn>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      {edit && <TagForm row={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </Section>
  );
}

function TagForm({ row, onClose, onSaved }: { row: TagRow; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(row.name);
  const [color, setColor] = useState(row.color || "Gray");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) return setErr("A tag needs a name.");
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/helpdesk/tags/${row.id}`, { name: name.trim(), color });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title="Edit tag" subtitle={`Used on ${row.tickets} ticket${row.tickets === 1 ? "" : "s"}`}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={140} autoFocus /></Field>
        <div>
          <span className="mb-1 block text-[11.5px] font-semibold text-[#475569]">Colour</span>
          <div className="flex flex-wrap gap-1.5">
            {Object.keys(TAG_COLORS).map((c) => (
              <button key={c} type="button" onClick={() => setColor(c)} aria-pressed={color === c}
                className={`rounded-full p-0.5 ${color === c ? "ring-2 ring-[#005B96]" : ""}`}>
                <TagChip name={c} color={c} />
              </button>
            ))}
          </div>
        </div>
        <div className="text-[12px] text-[#64748B]">Preview: <TagChip name={name.trim() || "tag"} color={color} /></div>
      </div>
    </Modal>
  );
}
