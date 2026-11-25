"use client";

/**
 * Saved views for the ticket list, stored in the existing HD View store
 * (/helpdesk/views, dt = "HD Ticket"). A view is just the list's URL filters;
 * personal by default, "Share with everyone" makes it public. Only the owner
 * (or an admin, enforced server-side for standard views) can delete it.
 */
import { useState } from "react";
import { Bookmark, Trash2 } from "lucide-react";
import { useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, Toggle, hdCall } from "../_admin";

export const VIEW_DT = "HD Ticket";
export type Filters = Record<string, string>;

export function ViewsMenu({ me, current, onApply }: {
  me?: string | null;
  current: Filters;
  onApply: (f: Filters) => void;
}) {
  const { data, reload } = useHd<{ views: any[] }>(`/helpdesk/views?dt=${encodeURIComponent(VIEW_DT)}`);
  const views = data?.views || [];
  const [saving, setSaving] = useState(false);
  const [label, setLabel] = useState("");
  const [shared, setShared] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    if (!label.trim()) return setErr("Give the view a name.");
    setBusy(true);
    const r = await hdCall("post", "/helpdesk/views", {
      label: label.trim(), dt: VIEW_DT, type: "list", filters: current, public: shared,
    });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't save the view.");
    setSaving(false); setLabel(""); setShared(false); setErr(null);
    reload();
  };

  const remove = async (name: string) => {
    const r = await hdCall("delete", `/helpdesk/views/${encodeURIComponent(name)}`);
    if (r.ok) reload();
  };

  const mine = (v: any) => !!me && (v.user || "").toLowerCase() === me.toLowerCase() && !v.is_standard;

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {views.map((v) => (
        <span key={v.name} className="inline-flex items-center rounded-full border border-[#E2E5EC] bg-white text-[12.5px]">
          <button onClick={() => onApply((v.filters as Filters) || {})}
            className="rounded-l-full py-1 pl-3 pr-2 font-medium text-[#334155] hover:text-[#005B96]"
            title={v.public ? "Shared view" : "Your view"}>
            {v.label || "Untitled"}
          </button>
          {mine(v) && (
            <button onClick={() => remove(v.name)} aria-label={`Delete view ${v.label}`}
              className="rounded-r-full py-1 pl-1 pr-2 text-[#94A3B8] hover:text-rose-600">
              <Trash2 size={12} />
            </button>
          )}
        </span>
      ))}
      <Btn variant="subtle" icon={<Bookmark size={14} />} onClick={() => setSaving(true)}>Save view</Btn>

      <Modal open={saving} onClose={() => setSaving(false)} title="Save this view"
        subtitle="Saves the current filters so you can come back to them in one click."
        footer={<>
          <Btn onClick={() => setSaving(false)}>Cancel</Btn>
          <Btn variant="primary" busy={busy} onClick={save}>Save</Btn>
        </>}>
        <FormError msg={err} />
        <div className="flex flex-col gap-3">
          <Field label="Name" required>
            <Input autoFocus value={label} maxLength={140} onChange={(e) => setLabel(e.target.value)}
              placeholder="e.g. My open P1s" onKeyDown={(e) => e.key === "Enter" && save()} />
          </Field>
          <Toggle checked={shared} onChange={setShared} label="Share with everyone on the service desk" />
        </div>
      </Modal>
    </div>
  );
}
