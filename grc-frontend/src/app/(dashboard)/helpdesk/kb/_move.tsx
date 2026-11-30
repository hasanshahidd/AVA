"use client";

// Knowledge base → Move articles: bulk re-file articles into another category.
// POST /helpdesk/kb/categories/move {category, articles:[id]}. Targets come from
// /helpdesk/kb/categories?all=true so draft-only categories are offered too.
import { useMemo, useState } from "react";
import { useHd } from "../_ui";
import { Btn, Field, FormError, Modal, Select, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";

type Article = { name: string; title?: string; category?: string; status?: string };

export function MoveArticlesModal({ articles, onClose, onMoved }: {
  articles: Article[]; onClose: () => void; onMoved: () => void;
}) {
  const cats = useHd<{ categories: { name: string; category_name: string }[] }>("/helpdesk/kb/categories?all=true");
  const [target, setTarget] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const targetName = (cats.data?.categories || []).find((c) => String(c.name) === target)?.category_name;

  const groups = useMemo(() => {
    const m = new Map<string, Article[]>();
    articles.forEach((a) => { const c = a.category || "Uncategorised"; m.set(c, [...(m.get(c) || []), a]); });
    return Array.from(m.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  }, [articles]);

  const flip = (id: string) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });

  const move = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/kb/categories/move", { category: target, articles: Array.from(picked) });
    setBusy(false);
    if (r.ok) onMoved(); else setErr(r.error || "Move failed.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title="Move articles"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} disabled={!target || picked.size === 0} onClick={move}>
          Move {picked.size || ""} {picked.size === 1 ? "article" : "articles"}{targetName ? ` to ${targetName}` : ""}
        </Btn></>}>
      <div className="flex flex-col gap-3.5">
        <HowThisWorks id="kb-move">
          Tick the articles to re-file, choose where they go, then move them. Articles keep their status, views and
          feedback; only the category changes. A category must keep at least one article, so the last article in a
          category stays put. To re-file a single article you can also change its category in the article editor.
        </HowThisWorks>
        <FormError msg={err} />
        <Field label="Move to category" required>
          <Select value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">{cats.loading ? "Loading categories…" : "Choose a category…"}</option>
            {(cats.data?.categories || []).map((c) => <option key={c.name} value={String(c.name)}>{c.category_name}</option>)}
          </Select>
        </Field>
        <div className="max-h-[50vh] overflow-y-auto rounded-lg border border-slate-200">
          {groups.map(([cat, list]) => (
            <fieldset key={cat} className="m-0 border-0 border-b border-slate-100 p-0 last:border-b-0">
              <legend className="w-full bg-slate-50 px-3.5 py-1.5 text-[11.5px] font-semibold uppercase tracking-wide text-slate-500">{cat}</legend>
              {list.map((a) => (
                <label key={a.name} className="flex cursor-pointer items-center gap-2.5 px-3.5 py-2 text-[13px] hover:bg-slate-50">
                  <input type="checkbox" checked={picked.has(String(a.name))} onChange={() => flip(String(a.name))} className="h-4 w-4 accent-[#005B96]" />
                  <span className="min-w-0 flex-1 truncate text-[#0F172A]">{a.title || a.name}</span>
                  <span className="text-xs text-slate-400">{a.status || "Draft"}</span>
                </label>
              ))}
            </fieldset>
          ))}
        </div>
      </div>
    </Modal>
  );
}
