"use client";

/**
 * Governance → Incident categories: the three-level tree (category › subcategory › item), collapsed
 * by default with a count per node, a search that opens the path to every hit, and human names only
 * (a search hit shows its path as a muted "Hardware › Laptop" breadcrumb, never the slug key).
 * The search text and the open nodes live in the URL (?q=, ?expand=1,2), so Back is exact.
 * Private file: not a route.
 */
import { useMemo, useState } from "react";
import { Archive, ChevronDown, ChevronRight, Network, Pencil, Plus, RotateCcw, Search } from "lucide-react";
import { RefreshBtn, useHd } from "../../_ui";
import { KpiStrip, KpiTile } from "../../_kit";
import { Btn, Field, FormError, Input, Modal, Section, Toggle } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { confirmDialog } from "../../_confirm";
import { useQueryParam } from "@/lib/useQueryParam";
import { EmptyAction, G, Gate, IconBtn, Pill, call, useAct, useSave } from "./_gov_ui";
import { countBelow, pathOf, searchTree, type CatNode as Node } from "./_gov_order";

const CAT_LEVELS = ["category", "subcategory", "item"];
const LEVEL_LABEL: Record<string, string> = { category: "Category", subcategory: "Subcategory", item: "Item" };
const LEVEL_TONE: Record<string, string> = {
  category: "bg-[#005B96]/10 text-[#005B96]", subcategory: "bg-violet-50 text-violet-700", item: "bg-slate-100 text-slate-500",
};

type CatModalState = { mode: "add"; parent: any | null } | { mode: "rename"; node: any };

function CategoryModal({ state, onClose, onSaved }: { state: CatModalState; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(state.mode === "rename" ? state.node.name || "" : "");
  const { saving, err, save } = useSave(onSaved);
  const level = state.mode === "add" ? (state.parent ? CAT_LEVELS[CAT_LEVELS.indexOf(state.parent.level) + 1] : "category") : state.node.level;
  const title = state.mode === "rename"
    ? `Rename ${LEVEL_LABEL[level]?.toLowerCase() || "category"}`
    : state.parent ? `Add ${LEVEL_LABEL[level]?.toLowerCase()} under “${state.parent.name}”` : "Add category";
  const submit = () => save(() => state.mode === "rename"
    ? call("patch", `${G}/incident-categories/${state.node.id}`, { name: name.trim() })
    : call("post", `${G}/incident-categories`, { name: name.trim(), level, parent_id: state.parent ? state.parent.id : null }));
  return (
    <Modal open onClose={onClose} title={title}
      subtitle={state.mode === "rename" ? "Only the name changes; tickets that use it keep it." : undefined}
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit} disabled={!name.trim()}>{state.mode === "rename" ? "Save" : "Add"}</Btn>
      </>}>
      <FormError msg={err} />
      <Field label="Name" required>
        <Input value={name} autoFocus onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && name.trim() && !saving) submit(); }} />
      </Field>
    </Modal>
  );
}

type Ctx = {
  roots: Node[]; showRetired: boolean; isOpen: (id: number) => boolean; toggle: (id: number) => void;
  visible: (id: number) => boolean; searching: boolean; busy: string | null;
  onAdd: (n: any) => void; onRename: (n: any) => void; onRetire: (n: any) => void; onEnable: (n: any) => void;
};

function CatRow({ n, depth, ctx }: { n: any; depth: number; ctx: Ctx }) {
  if (!ctx.visible(n.id)) return null;
  const kids: any[] = (n.children || []).filter((c: any) => ctx.showRetired || c.enabled);
  const open = ctx.isOpen(n.id) && kids.length > 0;
  const below = countBelow(n, ctx.showRetired);
  const next = CAT_LEVELS[CAT_LEVELS.indexOf(n.level) + 1];
  const crumbs = ctx.searching && depth > 0 ? pathOf(ctx.roots, n.id) : [];
  return (
    <div>
      <div className={`group flex items-center gap-2 rounded-lg py-1.5 pr-2 hover:bg-slate-50 ${n.enabled ? "" : "opacity-60"}`} style={{ paddingLeft: 8 + depth * 22 }}>
        <button type="button" onClick={() => ctx.toggle(n.id)} disabled={kids.length === 0}
          aria-label={`${open ? "Collapse" : "Expand"} ${n.name}`} aria-expanded={open}
          className="grid h-6 w-6 shrink-0 place-items-center rounded text-slate-400 hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-base)]/40 disabled:opacity-0">
          {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className={`text-sm ${depth === 0 ? "font-semibold" : "font-medium"} text-[var(--color-text)]`}>{n.name}</span>
            <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${LEVEL_TONE[n.level] || "bg-slate-100 text-slate-500"}`}>{LEVEL_LABEL[n.level] || "Node"}</span>
            {below > 0 && (
              <button type="button" onClick={() => ctx.toggle(n.id)} title={`${below} ${below === 1 ? "entry" : "entries"} under ${n.name}. Click to ${open ? "collapse" : "expand"}.`}
                className="cursor-pointer rounded-full bg-[#EEF1F5] px-1.5 text-[10.5px] font-bold text-[#475569] hover:bg-[#005B96] hover:text-white">{below}</button>
            )}
            {!n.enabled && <Pill on={false} />}
          </div>
          {crumbs.length > 0 && <div className="truncate text-[11.5px] text-slate-400" title={crumbs.join(" › ")}>{crumbs.join(" › ")}</div>}
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-1 opacity-70 group-hover:opacity-100">
          {next && n.enabled && (
            <Btn variant="subtle" icon={<Plus size={13} />} onClick={() => ctx.onAdd(n)} className="!h-7 !px-2">Add {LEVEL_LABEL[next].toLowerCase()}</Btn>
          )}
          <IconBtn title={`Rename ${n.name}`} onClick={() => ctx.onRename(n)}><Pencil size={14} /></IconBtn>
          {n.enabled
            ? <IconBtn title={`Retire ${n.name}`} danger disabled={ctx.busy === `r${n.id}`} onClick={() => ctx.onRetire(n)}><Archive size={14} /></IconBtn>
            : <IconBtn title={`Re-enable ${n.name}`} disabled={ctx.busy === `r${n.id}`} onClick={() => ctx.onEnable(n)}><RotateCcw size={14} /></IconBtn>}
        </div>
      </div>
      {open && kids.map((c) => <CatRow key={c.id} n={c} depth={depth + 1} ctx={ctx} />)}
    </div>
  );
}

export function CategoriesTab() {
  const hd = useHd<any>(`${G}/incident-categories`);
  const { err, busy, act } = useAct(hd.reload);
  const [modal, setModal] = useState<CatModalState | null>(null);
  const [retired, setRetired] = useQueryParam("retired", "0", ["0", "1"]);
  const [q, setQ] = useQueryParam<string>("q", "");
  const [openParam, setOpenParam] = useQueryParam<string>("expand", "");
  const showRetired = retired === "1";
  const tree: Node[] = Array.isArray(hd.data?.tree) ? hd.data.tree : [];
  const flat: any[] = Array.isArray(hd.data?.categories) ? hd.data.categories : [];
  const roots = tree.filter((r) => showRetired || r.enabled);
  const opened = useMemo(() => new Set(openParam.split(",").map(Number).filter(Boolean)), [openParam]);
  const found = useMemo(() => searchTree(roots, q, showRetired), [roots, q, showRetired]);

  const toggle = (id: number) => {
    const x = new Set(opened);
    if (x.has(id)) x.delete(id); else x.add(id);
    setOpenParam(Array.from(x).join(","), { replace: true });
  };
  const retire = async (n: any) => {
    if (!(await confirmDialog({ message: `Retire “${n.name}”? Existing tickets keep it; it is no longer offered for new tickets.`, confirmLabel: "Retire", danger: true }))) return;
    act(`r${n.id}`, () => call("post", `${G}/incident-categories/${n.id}/retire`));
  };
  const enable = (n: any) => act(`r${n.id}`, () => call("patch", `${G}/incident-categories/${n.id}`, { enabled: true }));
  const count = (level: string) => flat.filter((c) => c.level === level && (showRetired || c.enabled)).length;
  const retiredN = flat.filter((c) => !c.enabled).length;
  const ctx: Ctx = {
    roots, showRetired, busy, searching: !!found, toggle,
    isOpen: (id) => (found ? found.open.has(id) || opened.has(id) : opened.has(id)),
    visible: (id) => !found || found.show.has(id),
    onAdd: (n) => setModal({ mode: "add", parent: n }), onRename: (n) => setModal({ mode: "rename", node: n }),
    onRetire: retire, onEnable: enable,
  };
  const add = <Btn variant="primary" icon={<Plus size={14} />} onClick={() => setModal({ mode: "add", parent: null })}>New category</Btn>;

  return (
    <Section title="Incident categories" description="Three levels: category › subcategory › item. Retiring hides an entry from new tickets without losing history."
      action={<div className="flex items-center gap-2"><RefreshBtn onClick={hd.reload} loading={hd.loading} />{add}</div>}>
      <HowThisWorks id="gov-categories">
        The agent picks a category, then a subcategory and an item when logging an incident; reports group tickets the
        same way. Click a row&apos;s arrow or its count to open it, or search to jump straight to an entry. Renaming keeps
        tickets that already use it; retiring stops it being offered for new tickets.
      </HowThisWorks>
      {!hd.loading && !hd.error && (
        <KpiStrip>
          <KpiTile label="Categories" value={count("category")} sub="top level" hint="Top-level categories. Collapses the tree to them."
            onClick={() => { setQ("", { replace: true }); setOpenParam("", { replace: true }); }} />
          <KpiTile label="Subcategories" value={count("subcategory")} sub="second level" hint="Opens every category to show its subcategories."
            onClick={() => { setQ("", { replace: true }); setOpenParam(roots.map((r) => r.id).join(","), { replace: true }); }} />
          <KpiTile label="Items" value={count("item")} sub="third level" hint="Items are under each subcategory. Search for one by name below."
            onClick={() => document.getElementById("cat-search")?.focus()} />
          <KpiTile label="Retired" value={retiredN} tone={retiredN ? "warn" : "default"} sub={showRetired ? "shown in the tree" : "hidden: click to show"}
            hint="Entries no longer offered for new tickets. Toggles them in the tree." onClick={() => setRetired(showRetired ? "0" : "1", { replace: true })} />
        </KpiStrip>
      )}
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="categories">
        {roots.length === 0 ? (
          <EmptyAction icon={Network} title="No incident categories yet. Add your first."
            hint="Create a top-level category, then add subcategories and items beneath it." action={add} />
        ) : (
          <div className="rounded-xl border border-slate-200 bg-white">
            <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 px-3 py-2">
              <label className="relative min-w-[220px] flex-1">
                <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" />
                <Input id="cat-search" value={q} onChange={(e) => setQ(e.target.value, { replace: true })} placeholder="Search categories, subcategories and items"
                  aria-label="Search incident categories" className="!pl-8" />
              </label>
              {found && <span className="text-[12px] text-slate-500">{found.hits} match{found.hits === 1 ? "" : "es"}</span>}
              <Toggle checked={showRetired} onChange={(v) => setRetired(v ? "1" : "0", { replace: true })} label="Show retired" />
              <Btn variant="ghost" onClick={() => setOpenParam("", { replace: true })} disabled={!opened.size}>Collapse all</Btn>
            </div>
            <div className="p-2">
              {found && found.hits === 0
                ? <p className="m-0 px-3 py-6 text-center text-[13px] text-slate-500">Nothing is called “{q.trim()}”. Try a shorter word.</p>
                : roots.map((r) => <CatRow key={r.id} n={r} depth={0} ctx={ctx} />)}
            </div>
          </div>
        )}
      </Gate>
      {modal && <CategoryModal state={modal} onClose={() => setModal(null)} onSaved={() => { setModal(null); hd.reload(); }} />}
    </Section>
  );
}
