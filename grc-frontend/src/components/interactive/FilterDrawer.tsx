'use client';

/**
 * <FilterBar> + <FilterDrawer> — ONE "Filters" button (with a count badge), the active filters as removable
 * chips, "Clear all"; the button opens a right-side drawer with every filter, grouped, a live "N match" count
 * and "Show results". Values are URL-shaped strings: multi = "a,b", toggle = "1", text / single = the value.
 *
 *   <FilterBar groups={GROUPS} value={f.filters} onChange={(next) => f.replaceAll(next)} count={(draft) => api(draft)} />
 *
 * Drawer: 440 px, focus trap, Esc closes, focus returns to the button. Motion is off under prefers-reduced-motion.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { SlidersHorizontal, X } from 'lucide-react';

export type FilterOption = { value: string; label: string; count?: number };
export type FilterField = {
  key: string; label: string; kind: 'multi' | 'single' | 'text' | 'toggle';
  options?: FilterOption[]; note?: string; placeholder?: string;
};
export type FilterGroup = { title: string; fields: FilterField[] };
export type FilterValue = Record<string, string>;

const FOCUS = 'outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#005B96]';
const list = (v?: string) => (v ? v.split(',').filter(Boolean) : []);

function chipText(field: FilterField, v: string) {
  if (field.kind === 'toggle') return field.label;
  if (field.kind === 'text') return `${field.label}: “${v}”`;
  const labels = list(v).map((x) => field.options?.find((o) => o.value === x)?.label ?? x);
  return `${field.label}: ${labels.length > 2 ? `${labels.slice(0, 2).join(', ')} +${labels.length - 2}` : labels.join(', ')}`;
}

export function FilterBar({ groups, value, onChange, count, unit = 'assets', children }: {
  groups: FilterGroup[]; value: FilterValue; onChange: (next: FilterValue) => void;
  /** live match count for the drawer's draft (debounced 300 ms) */
  count?: (draft: FilterValue) => Promise<number>; unit?: string; children?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const fields = useMemo(() => groups.flatMap((g) => g.fields), [groups]);
  const active = fields.filter((f) => value[f.key]);
  const remove = (k: string) => { const next = { ...value }; delete next[k]; onChange(next); };
  return (
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filters">
      <button ref={btn} type="button" onClick={() => setOpen(true)} aria-haspopup="dialog" aria-expanded={open}
        className={`inline-flex h-[34px] items-center gap-2 rounded-[10px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#0F172A] shadow-[0_1px_2px_rgba(16,24,40,.06)] hover:bg-[#F6F7FB] ${FOCUS}`}>
        <SlidersHorizontal size={14} aria-hidden /> Filters
        {active.length > 0 && <span className="grid h-[18px] min-w-[18px] place-items-center rounded-full bg-[#005B96] px-1 text-[10.5px] font-bold text-white" aria-label={`${active.length} active`}>{active.length}</span>}
      </button>
      {active.map((f) => (
        <span key={f.key} className="inline-flex max-w-[320px] items-center gap-1 rounded-full border border-[#C9DCEA] bg-[#EFF5FA] py-[3px] pl-2.5 pr-1 text-[11.5px] font-medium text-[#014A81]">
          <span className="truncate">{chipText(f, value[f.key])}</span>
          <button type="button" aria-label={`Remove filter ${chipText(f, value[f.key])}`} onClick={() => remove(f.key)}
            className={`grid h-4 w-4 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#014A81] hover:bg-[#D5E4F0] ${FOCUS}`}><X size={11} /></button>
        </span>
      ))}
      {active.length > 0 && (
        <button type="button" onClick={() => onChange({})}
          className={`cursor-pointer rounded border-0 bg-transparent px-1 text-[11.5px] font-semibold text-[#005B96] hover:underline ${FOCUS}`}>Clear all</button>
      )}
      {children}
      {open && <FilterDrawer groups={groups} value={value} count={count} unit={unit} returnFocus={btn}
        onClose={() => setOpen(false)} onApply={(v) => { onChange(v); setOpen(false); }} />}
    </div>
  );
}

export function FilterDrawer({ groups, value, onApply, onClose, count, unit = 'assets', returnFocus }: {
  groups: FilterGroup[]; value: FilterValue; onApply: (v: FilterValue) => void; onClose: () => void;
  count?: (draft: FilterValue) => Promise<number>; unit?: string; returnFocus?: React.RefObject<HTMLElement>;
}) {
  const [draft, setDraft] = useState<FilterValue>(value);
  const [n, setN] = useState<number | null>(null);
  const [shown, setShown] = useState(false);
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const id = requestAnimationFrame(() => setShown(true));
    panel.current?.querySelector<HTMLElement>('input,button,select')?.focus();
    const ret = returnFocus?.current;
    return () => { cancelAnimationFrame(id); ret?.focus(); };
  }, [returnFocus]);

  useEffect(() => {
    if (!count) return;
    let live = true;
    const t = setTimeout(() => { count(draft).then((x) => live && setN(x)).catch(() => live && setN(null)); }, 300);
    return () => { live = false; clearTimeout(t); };
  }, [draft, count]);

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
    if (e.key !== 'Tab' || !panel.current) return;
    const els = Array.from(panel.current.querySelectorAll<HTMLElement>('input,button,select,[tabindex="0"]')).filter((x) => !x.hasAttribute('disabled'));
    if (!els.length) return;
    const first = els[0], last = els[els.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  const set = (k: string, v: string) => setDraft((d) => { const next = { ...d }; if (v) next[k] = v; else delete next[k]; return next; });
  const toggle = (k: string, x: string) => {
    const cur = list(draft[k]);
    set(k, (cur.includes(x) ? cur.filter((y) => y !== x) : [...cur, x]).join(','));
  };

  return createPortal(
    <div className="fixed inset-0 z-[1000]" onKeyDown={onKey}>
      <div className={`absolute inset-0 bg-[rgba(15,23,42,.28)] transition-opacity duration-300 motion-reduce:transition-none ${shown ? 'opacity-100' : 'opacity-0'}`} onClick={onClose} aria-hidden />
      <div ref={panel} role="dialog" aria-modal="true" aria-labelledby="filter-drawer-title"
        className={`absolute inset-y-0 right-0 flex w-[440px] max-w-full flex-col bg-white shadow-[-12px_0_32px_-12px_rgba(15,23,42,.35)] transition-transform duration-[320ms] ease-out motion-reduce:transition-none ${shown ? 'translate-x-0' : 'translate-x-full'}`}
        style={{ fontFamily: "var(--font-poppins), 'Poppins', system-ui, sans-serif" }}>
        <div className="flex items-center justify-between border-b border-[#E2E5EC] px-5 py-4">
          <h2 id="filter-drawer-title" className="m-0 !text-[15px] font-bold text-[#0F172A]">Filters</h2>
          <button type="button" onClick={onClose} aria-label="Close filters" className={`grid h-8 w-8 place-items-center rounded-full border-0 bg-transparent text-[#64748B] hover:bg-[#F6F7FB] ${FOCUS}`}><X size={16} /></button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-3">
          {groups.map((g) => (
            <section key={g.title} className="border-b border-[#EEF1F5] py-3 last:border-0">
              <p className="m-0 mb-2 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">{g.title}</p>
              <div className="flex flex-col gap-3">
                {g.fields.map((f) => <Field key={f.key} field={f} v={draft[f.key] ?? ''} set={set} toggle={toggle} />)}
              </div>
            </section>
          ))}
        </div>
        <div className="flex items-center gap-3 border-t border-[#E2E5EC] px-5 py-3">
          <button type="button" onClick={() => setDraft({})} className={`cursor-pointer rounded border-0 bg-transparent px-1 text-[12px] font-semibold text-[#64748B] hover:text-[#0F172A] ${FOCUS}`}>Clear all</button>
          <span className="flex-1 text-right text-[12px] text-[#64748B]" aria-live="polite">
            {n == null ? '' : <><b className="font-semibold text-[#0F172A] tabular-nums">{n.toLocaleString()}</b> {unit} match</>}
          </span>
          <button type="button" onClick={() => onApply(draft)} className={`h-[34px] cursor-pointer rounded-[10px] border-0 bg-[#005B96] px-4 text-[12.5px] font-semibold text-white hover:bg-[#014A81] ${FOCUS}`}>Show results</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

function Field({ field: f, v, set, toggle }: { field: FilterField; v: string; set: (k: string, v: string) => void; toggle: (k: string, x: string) => void }) {
  const label = <span className="text-[12px] font-semibold text-[#334155]">{f.label}</span>;
  const note = f.note ? <span className="text-[11px] text-[#B45309]">{f.note}</span> : null;
  if (f.kind === 'text') {
    return (
      <label className="flex flex-col gap-1">{label}
        <input value={v} onChange={(e) => set(f.key, e.target.value)} placeholder={f.placeholder}
          className={`h-[34px] rounded-[9px] border border-[#E2E5EC] px-3 text-[12.5px] text-[#0F172A] placeholder:text-[#94A3B8] ${FOCUS}`} />{note}
      </label>
    );
  }
  if (f.kind === 'toggle') {
    return (
      <label className="flex cursor-pointer items-center gap-2">
        <input type="checkbox" checked={v === '1'} onChange={(e) => set(f.key, e.target.checked ? '1' : '')} className="h-4 w-4 accent-[#005B96]" />{label}{note}
      </label>
    );
  }
  const sel = list(v);
  return (
    <div className="flex flex-col gap-1.5">
      <span className="flex items-baseline gap-2">{label}{note}</span>
      <div className="flex flex-wrap gap-1.5">
        {(f.options ?? []).map((o) => {
          const on = sel.includes(o.value);
          return (
            <button key={o.value} type="button" aria-pressed={on}
              onClick={() => (f.kind === 'single' ? set(f.key, on ? '' : o.value) : toggle(f.key, o.value))}
              className={`inline-flex h-[28px] cursor-pointer items-center gap-1.5 rounded-full border px-2.5 text-[11.5px] font-medium ${on ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#E2E5EC] bg-white text-[#334155] hover:border-[#9DB8CF]'} ${FOCUS}`}>
              {o.label}{o.count != null && <span className={`tabular-nums ${on ? 'text-white/80' : 'text-[#94A3B8]'}`}>{o.count.toLocaleString()}</span>}
            </button>
          );
        })}
      </div>
    </div>
  );
}
