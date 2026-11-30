"use client";

/**
 * Ticket tags (right rail). Chips with remove, plus a picker that offers the
 * tenant's existing tags or creates a new one from what you type.
 *   GET  /helpdesk/tags
 *   POST /helpdesk/tickets/{name}/tags  {added:[{name}], removed:[name]}
 * Colours and renames are managed in Settings → Tags.
 */
import { useState } from "react";
import { Tag, X } from "lucide-react";
import { useHd } from "../../_ui";
import { hdCall } from "../../_admin";
import { TagChip } from "../../_tagchip";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";

export function TicketTags({ name, tags, onChanged }: {
  name: string;
  tags?: { name: string; color?: string | null }[] | null;
  onChanged?: () => void;
}) {
  const all = useHd<{ tags: { name: string; color?: string }[] }>("/helpdesk/tags");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const current = tags || [];
  const have = new Set(current.map((t) => t.name));

  const change = async (body: { added?: { name: string }[]; removed?: string[] }) => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/tags`, body);
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't update the tags.");
    all.reload();
    onChanged?.();
  };
  const add = (v: string) => { const label = v.trim(); if (label && !have.has(label)) change({ added: [{ name: label }] }); };

  return (
    <div>
      <h3 className="mb-1.5 inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400">
        <Tag size={13} /> Tags
      </h3>
      {current.length > 0 ? (
        <div className="mb-2 flex flex-wrap gap-1">
          {current.map((t) => (
            <TagChip key={t.name} name={t.name} color={t.color}>
              <button onClick={() => change({ removed: [t.name] })} disabled={busy} aria-label={`Remove tag ${t.name}`}
                className="opacity-60 hover:opacity-100 disabled:opacity-30"><X size={11} /></button>
            </TagChip>
          ))}
        </div>
      ) : (
        <p className="mb-2 text-[11.5px] text-slate-400">Label this ticket so it can be found and filtered in the ticket list.</p>
      )}
      <ComboBoxInput ariaLabel="Add tag" value="" onChange={add} disabled={busy}
        options={(all.data?.tags || []).filter((t) => !have.has(t.name)).map((t) => ({ value: t.name, label: t.name }))}
        placeholder="Add or create a tag…" emptyText="New tag — press Enter to create it." />
      {err && <p className="mt-1 text-[11px] text-rose-600">{err}</p>}
    </div>
  );
}
