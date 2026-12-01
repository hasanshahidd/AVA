"use client";

// Knowledge base → Manage categories: merge one category into another
// (POST /helpdesk/kb/categories/merge {source, target}) or delete it
// (DELETE /helpdesk/kb/categories/{id}; its articles move to General).
import { useState } from "react";
import { Merge, Trash2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd } from "../_ui";
import { Btn, FormError, Modal, Select, Toggle, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";
import { confirmDialog } from "../_confirm";

type Cat = { name: string; category_name: string; article_count: number; controlled?: boolean };

export function ManageCategoriesModal({ onClose, onChanged }: { onClose: () => void; onChanged: () => void }) {
  const cats = useHd<{ categories: Cat[] }>("/helpdesk/kb/categories?all=true");
  const list = cats.data?.categories || [];
  const [into, setInto] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const done = () => { cats.reload(); onChanged(); };
  const canControl = usePermissions().hasPermission("helpdesk:settings:manage"); // r18 KB governance

  const setControlled = async (c: Cat, controlled: boolean) => {
    setBusy(c.name); setErr(null);
    const r = await hdCall("put", `/helpdesk/kb/categories/${encodeURIComponent(c.name)}/controlled`, { controlled });
    setBusy(null);
    if (r.ok) done(); else setErr(r.error || "Couldn't change it.");
  };

  const merge = async (c: Cat) => {
    const target = list.find((t) => t.name === into[c.name]);
    if (!target) return;
    if (!(await confirmDialog({ message: `Merge “${c.category_name}” into “${target.category_name}”? All its articles move there and “${c.category_name}” is removed.`, confirmLabel: "Merge", danger: true }))) return;
    setBusy(c.name); setErr(null);
    const r = await hdCall("post", "/helpdesk/kb/categories/merge", { source: c.name, target: target.name });
    setBusy(null);
    if (r.ok) done(); else setErr(r.error || "Merge failed.");
  };

  const remove = async (c: Cat) => {
    if (!(await confirmDialog({ message: `Delete “${c.category_name}”? Any articles in it move to General. This cannot be undone.`, confirmLabel: "Delete", danger: true }))) return;
    setBusy(c.name); setErr(null);
    const r = await hdCall("delete", `/helpdesk/kb/categories/${encodeURIComponent(c.name)}`);
    setBusy(null);
    if (r.ok) done(); else setErr(r.error || "Delete failed.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title="Manage categories"
      footer={<Btn onClick={onClose} disabled={!!busy}>Close</Btn>}>
      <div className="flex flex-col gap-3.5">
        <HowThisWorks id="kb-categories">
          Merge folds one category into another: every article in it (any status) moves to the category you pick,
          then the emptied category is removed. Delete removes a category and moves its articles to General, which
          is created if it doesn&apos;t exist yet; General itself can&apos;t be merged away or deleted. Nothing is
          lost either way, and both actions are recorded in the audit log. New categories are added from the
          article editor. Controlled makes every article in the category a controlled document: it is published only
          when its named reviewer approves it.
        </HowThisWorks>
        <FormError msg={err} />
        {cats.loading ? <p className="m-0 text-sm text-slate-500">Loading categories…</p> : list.length === 0 ? (
          <p className="m-0 text-sm text-slate-500">No categories yet. Create one from New article → New category.</p>
        ) : (
          <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
            {list.map((c) => {
              const general = c.category_name === "General";
              return (
                <div key={c.name} className="flex flex-wrap items-center gap-2 px-3.5 py-2.5 text-[13px]">
                  <span className="min-w-0 flex-1 truncate font-medium text-[#0F172A]">{c.category_name}</span>
                  <span className="text-xs text-slate-400">{c.article_count} published</span>
                  {canControl && <Toggle checked={!!c.controlled} onChange={(v) => setControlled(c, v)} label="Controlled" ariaLabel={`${c.category_name}: controlled documents`} />}
                  {general ? <span className="text-xs text-slate-400">reserved</span> : <>
                    <div className="w-44">
                      <Select aria-label={`Merge ${c.category_name} into`} value={into[c.name] || ""}
                        onChange={(e) => setInto((m) => ({ ...m, [c.name]: e.target.value }))}>
                        <option value="">Merge into…</option>
                        {list.filter((t) => t.name !== c.name).map((t) => <option key={t.name} value={t.name}>{t.category_name}</option>)}
                      </Select>
                    </div>
                    <Btn icon={<Merge size={14} />} disabled={!into[c.name]} busy={busy === c.name} onClick={() => merge(c)}>Merge</Btn>
                    <Btn variant="danger" icon={<Trash2 size={14} />} disabled={!!busy} onClick={() => remove(c)}>Delete</Btn>
                  </>}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </Modal>
  );
}
