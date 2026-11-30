"use client";

// Locations admin (wave-e): the site › building › floor tree tickets are tagged with.
// Backend: /helpdesk/locations (locations.py). A location in use by tickets, or with
// locations inside it, can't be deleted (the server says why).
import { useState } from "react";
import { Building2, Layers, MapPin, Pencil, Plus, Trash2 } from "lucide-react";
import { Empty, ErrorBanner, Loading, PageHeader, useHd } from "../../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, hdCall, useConfirmDelete } from "../../_admin";
import type { Loc } from "../../_location";
import { HowThisWorks } from "../../_how";

const CHILD: Record<string, "building" | "floor" | undefined> = { site: "building", building: "floor" };
const ICON = { site: MapPin, building: Building2, floor: Layers } as const;

type Edit = { mode: "create"; level: "site" | "building" | "floor"; parent: Loc | null } | { mode: "rename"; loc: Loc };

export default function LocationsPage() {
  const { data, loading, error, reload } = useHd<{ locations: Loc[] }>("/helpdesk/locations");
  const [edit, setEdit] = useState<Edit | null>(null);
  const del = useConfirmDelete();
  const all = data?.locations || [];
  const kids = (id: number | null) => all.filter((l) => l.parent_id === id);

  const row = (l: Loc, depth: number): JSX.Element => {
    const Icon = ICON[l.level as keyof typeof ICON] || MapPin;
    const child = CHILD[l.level];
    return (
      <div key={l.id}>
        <div className="flex items-center gap-2 border-b border-[#F1F3F7] py-2 pr-2 hover:bg-[#F9FAFC]" style={{ paddingLeft: 12 + depth * 24 }}>
          <Icon size={15} className="shrink-0 text-[#64748B]" />
          <span className="min-w-0 flex-1 truncate text-[13px] font-medium">{l.name}</span>
          <span className="hidden text-[11px] capitalize text-[#94A3B8] sm:inline">{l.level}</span>
          {child && (
            <button onClick={() => setEdit({ mode: "create", level: child, parent: l })} aria-label={`Add a ${child} to ${l.name}`}
              className="inline-flex h-7 items-center gap-1 rounded-lg px-2 text-[12px] font-medium text-[#005B96] hover:bg-[#005B96]/5">
              <Plus size={13} /> {child}
            </button>
          )}
          <button aria-label={`Rename ${l.name}`} onClick={() => setEdit({ mode: "rename", loc: l })}
            className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
          <button aria-label={`Delete ${l.name}`} disabled={del.pending === String(l.id)}
            onClick={() => del.run(String(l.id), l.path, () => hdCall("delete", `/helpdesk/locations/${l.id}`), reload)}
            className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
        </div>
        {kids(l.id).map((k) => row(k, depth + 1))}
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-4 p-6 text-[#0F172A]">
      <PageHeader icon={MapPin} title="Locations" subtitle="Sites, buildings and floors that tickets can be tagged with." />
      <HowThisWorks>
        Locations are the places a ticket can be tagged with, so agents know where to go. Requesters pick one on the
        portal Report and Request forms, and agents set it on the New ticket form or the ticket&apos;s Location card. Start
        with <b>New site</b>, then use <b>+ building</b> and <b>+ floor</b> on each row. A location that tickets use, or that
        has locations inside it, cannot be deleted; rename it instead.
      </HowThisWorks>
      <Section title="Location tree" description="A site holds buildings; a building holds floors."
        action={<NewBtn label="New site" onClick={() => setEdit({ mode: "create", level: "site", parent: null })} />}>
        {error && <ErrorBanner msg={error} />}
        {loading ? <Loading what="locations" />
          : all.length === 0 ? <Empty icon={MapPin} title="No locations yet" hint="Add your first site with New site, then its buildings and floors." />
          : <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">{kids(null).map((s) => row(s, 0))}</div>}
      </Section>
      {edit && <LocationEditor edit={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </div>
  );
}

function LocationEditor({ edit, onClose, onSaved }: { edit: Edit; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(edit.mode === "rename" ? edit.loc.name : "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const title = edit.mode === "rename" ? `Rename ${edit.loc.level}` : `New ${edit.level}${edit.parent ? ` in ${edit.parent.path}` : ""}`;

  const save = async () => {
    if (!name.trim()) { setErr("Name is required."); return; }
    setBusy(true); setErr(null);
    const r = edit.mode === "rename"
      ? await hdCall("put", `/helpdesk/locations/${edit.loc.id}`, { name: name.trim() })
      : await hdCall("post", "/helpdesk/locations", { name: name.trim(), level: edit.level, parent_id: edit.parent?.id ?? null });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={title}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <Field label="Name" required>
        <Input value={name} maxLength={120} autoFocus onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") save(); }} />
      </Field>
    </Modal>
  );
}
