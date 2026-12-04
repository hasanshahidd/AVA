'use client';

// Template gallery: CAIVA's library plus the ones the team saved ("Save as template" in the
// builder). Layout follows enterprise galleries (Power Automate, Azure): a category rail on the
// left, one toolbar (search + trigger filter + result count) above a card grid.
// "Use template" creates the user's own copy, switched OFF, and opens it in the builder.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookmarkCheck, ChevronDown, ChevronLeft, ChevronRight, Clock, Globe, Hand, LayoutGrid, LayoutTemplate, Loader2, Search, Trash2, X, Zap,
} from 'lucide-react';
import { useToast } from '@/components/ui';
import { workflowsApi, wfError, type Template, type TriggerType } from '@/lib/workflowsApi';
import { ACCENT, ConfirmButton, EmptyBlock, inputCls } from '../../reports/shared';

const PAGE_SIZE = 12;       // divides evenly into 2, 3 and 4 card columns
const GROUPS_PER_PAGE = 4;  // overview: 4 categories × 3 cards = 12 cards a page

const TRIGGER_ICON = { event: Zap, schedule: Clock, webhook: Globe, manual: Hand } as const;
export const TRIGGER_LABEL: Record<TriggerType, string> = {
  event: 'When something happens', schedule: 'On a schedule', webhook: 'Webhook', manual: 'Run by hand',
};
const ALL = '';
type Sort = 'az' | 'za' | 'steps_asc' | 'steps_desc';
const SORTS: { value: Sort; label: string }[] = [
  { value: 'az', label: 'Name A–Z' }, { value: 'za', label: 'Name Z–A' },
  { value: 'steps_asc', label: 'Simplest first' }, { value: 'steps_desc', label: 'Most steps first' },
];
const SORT_FN: Record<Sort, (a: Template, b: Template) => number> = {
  az: (a, b) => a.name.localeCompare(b.name),
  za: (a, b) => b.name.localeCompare(a.name),
  steps_asc: (a, b) => a.steps - b.steps || a.name.localeCompare(b.name),
  steps_desc: (a, b) => b.steps - a.steps || a.name.localeCompare(b.name),
};
const MINE = '__mine__';

/** Native select styled like the rest of CAIVA's toolbars. */
export function ToolbarSelect({ label, value, onChange, options, neutral }: {
  label: string; value: string; onChange: (v: string) => void; options: { value: string; label: string }[];
  neutral?: boolean;  // a sort, not a filter: never shown as "active"
}) {
  return (
    <div className="relative">
      <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}
        className="h-9 cursor-pointer appearance-none rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] pl-3 pr-8 text-sm text-[var(--color-text)] hover:bg-[var(--color-subtle)] focus:border-[var(--color-base)] focus:outline-none"
        style={value && !neutral ? { borderColor: ACCENT, color: ACCENT } : undefined}>
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      <ChevronDown size={14} className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" />
    </div>
  );
}

/** Search field with a clear button. */
export function ToolbarSearch({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder: string }) {
  return (
    <div className="relative min-w-[220px] flex-1">
      <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" />
      <input className={`${inputCls} h-9 pl-9 pr-8`} placeholder={placeholder} aria-label={placeholder}
        value={value} onChange={(e) => onChange(e.target.value)} />
      {value && (
        <button type="button" onClick={() => onChange('')} aria-label="Clear search"
          className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)] hover:text-[var(--color-text)]">
          <X size={14} />
        </button>
      )}
    </div>
  );
}

function RailItem({ active, onClick, icon: Icon, label, count }: {
  active: boolean; onClick: () => void; icon?: React.ElementType; label: string; count: number;
}) {
  return (
    <button type="button" onClick={onClick} aria-current={active ? 'true' : undefined}
      className="relative flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-sm transition-colors hover:bg-[var(--color-subtle)]"
      style={active ? { background: 'var(--color-subtle)', color: ACCENT, fontWeight: 600 } : { color: 'var(--color-text)' }}>
      {active && <span className="absolute left-0 top-1.5 bottom-1.5 w-[3px] rounded-full" style={{ background: ACCENT }} />}
      {Icon && <Icon size={15} className="shrink-0" />}
      <span className="flex-1 truncate">{label}</span>
      <span className="text-xs tabular-nums text-[var(--color-muted)]">{count}</span>
    </button>
  );
}

function TemplateCard({ t, trigger, busy, onUse, onDelete }: {
  t: Template; trigger: string; busy: boolean; onUse: () => void; onDelete?: () => void;
}) {
  const Icon = TRIGGER_ICON[t.trigger_type] ?? Zap;
  return (
    <article className="group flex flex-col rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4 transition-shadow hover:shadow-md">
      <div className="flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg" style={{ background: 'var(--color-subtle)', color: ACCENT }}>
          <Icon size={17} />
        </span>
        <div className="min-w-0 flex-1">
          <h4 className="text-[15px] font-semibold leading-snug text-[var(--color-text)]">{t.name}</h4>
          <div className="mt-0.5 truncate text-xs text-[var(--color-muted)]" title={trigger}>{trigger}</div>
        </div>
        {t.custom && (
          <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--color-subtle)] px-2 py-0.5 text-[11px] font-medium text-[var(--color-muted)]">
            <BookmarkCheck size={11} /> Team
          </span>
        )}
      </div>
      <p className="mt-3 line-clamp-3 flex-1 text-[13px] leading-relaxed text-[var(--color-muted)]">{t.description || 'No description.'}</p>
      {t.setup.length > 0 && (
        <p className="mt-2 text-xs text-[var(--color-muted)]">
          <span className="font-medium text-[var(--color-text)]">Before you turn it on: </span>{t.setup.join('; ').toLowerCase()}
        </p>
      )}
      <div className="mt-4 flex items-center gap-2 border-t border-[var(--color-border)] pt-3">
        <span className="text-xs text-[var(--color-muted)]">{t.steps} {t.steps === 1 ? 'step' : 'steps'}</span>
        <span className="ml-auto flex items-center gap-1.5">
          {onDelete && <ConfirmButton label="Delete" confirmLabel="Delete" icon={<Trash2 size={12} />} onConfirm={onDelete} busy={busy} />}
          <button type="button" onClick={onUse} disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-base)] disabled:opacity-60"
            style={{ background: ACCENT }}>
            {busy ? <Loader2 size={12} className="animate-spin" /> : null} Use template
          </button>
        </span>
      </div>
    </article>
  );
}

export default function TemplatesTab() {
  const router = useRouter();
  const qc = useQueryClient();
  const { toast } = useToast();
  const [q, setQ] = useState(useSearchParams().get('q') ?? '');  // ?q= deep link (Help Desk → Workflows)
  const [cat, setCat] = useState(ALL);
  const [trig, setTrig] = useState('');
  const [sort, setSort] = useState<Sort>('az');
  const [busy, setBusy] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const topRef = useRef<HTMLDivElement>(null);
  useEffect(() => setPage(1), [q, cat, trig, sort]);
  const { data, isLoading } = useQuery({ queryKey: ['wf-templates'], queryFn: workflowsApi.templates, staleTime: 300000 });
  const { data: catalog } = useQuery({ queryKey: ['wf-catalog'], queryFn: workflowsApi.catalog, staleTime: 300000 });

  const view = useMemo(() => {
    const all = data ?? [];
    const needle = q.trim().toLowerCase();
    const bySearchTrig = all.filter((t) =>
      (!needle || `${t.name} ${t.description} ${t.module}`.toLowerCase().includes(needle))
      && (!trig || t.trigger_type === trig));
    // rail counts follow the search + trigger filter, so they always match what a click shows
    const counts: Record<string, number> = {};
    bySearchTrig.forEach((t) => { counts[t.module] = (counts[t.module] ?? 0) + 1; });
    const inCat = (t: Template) => (cat === ALL ? true : cat === MINE ? t.custom : t.module === cat);
    const rows = bySearchTrig.filter(inCat).sort(SORT_FN[sort]);
    const groups: Record<string, Template[]> = {};
    rows.forEach((t) => { (groups[t.module] ??= []).push(t); });
    return {
      all, rows, counts,
      total: bySearchTrig.length,
      mine: bySearchTrig.filter((t) => t.custom).length,
      categories: Array.from(new Set(all.map((t) => t.module))).sort(),
      groups: Object.entries(groups).sort(([a, ta], [b, tb]) =>
        Number(tb.some((t) => t.custom)) - Number(ta.some((t) => t.custom)) || a.localeCompare(b)),
    };
  }, [data, q, cat, trig, sort]);

  const use = async (t: Template) => {
    setBusy(t.key);
    try {
      const wf = await workflowsApi.useTemplate(t.key);
      router.push(`/workflows/${wf.id}`);
    } catch (e) {
      toast({ title: 'Could not create from template', message: wfError(e), type: 'error' });
      setBusy(null);
    }
  };
  const remove = async (t: Template) => {
    setBusy(t.key);
    try {
      await workflowsApi.deleteTemplate(t.id!);
      qc.invalidateQueries({ queryKey: ['wf-templates'] });
      toast({ title: 'Template deleted', type: 'success' });
    } catch (e) {
      toast({ title: 'Could not delete the template', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };
  const triggerText = (t: Template) => {
    if (t.trigger_type === 'event') return catalog?.triggers.find((x) => x.event === t.trigger_event)?.label ?? t.trigger_event ?? '';
    if (t.trigger_type === 'schedule') return `On a schedule · ${t.schedule_cron} UTC`;
    return t.trigger_type === 'webhook' ? 'Incoming webhook' : 'Run by hand';
  };

  const title = cat === ALL ? 'All templates' : cat === MINE ? 'Saved by my team' : cat;
  const filtered = !!(q || trig || cat !== ALL);
  // Overview (All, no search): a few cards per category. Anything else: one flat, paged list.
  const overview = cat === ALL && !q && !trig;
  const per = overview ? GROUPS_PER_PAGE : PAGE_SIZE;
  const count = overview ? view.groups.length : view.rows.length;
  const pages = Math.max(1, Math.ceil(count / per));
  const pg = Math.min(page, pages);
  const goTo = (n: number) => { setPage(n); topRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  const card = (t: Template) => (
    <TemplateCard key={t.key} t={t} trigger={triggerText(t)} busy={busy === t.key}
      onUse={() => use(t)} onDelete={t.custom && t.id != null ? () => remove(t) : undefined} />
  );

  return (
    <section className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)]">
      <header className="flex items-center gap-3 border-b border-[var(--color-border)] px-5 py-4">
        <span className="flex h-9 w-9 items-center justify-center rounded-lg" style={{ background: 'var(--color-subtle)', color: ACCENT }}>
          <LayoutTemplate size={18} />
        </span>
        <div>
          <h2 className="text-base font-semibold text-[var(--color-text)]">Template gallery</h2>
          <p className="text-[13px] text-[var(--color-muted)]">Start from a ready-made flow. You get your own copy, switched off, to adjust and turn on.</p>
        </div>
      </header>

      <div className="grid lg:grid-cols-[232px_1fr]">
        {/* category rail (desktop) */}
        <nav aria-label="Template categories" className="hidden border-r border-[var(--color-border)] p-3 lg:block">
          <RailItem active={cat === ALL} onClick={() => setCat(ALL)} icon={LayoutGrid} label="All templates" count={view.total} />
          <RailItem active={cat === MINE} onClick={() => setCat(MINE)} icon={BookmarkCheck} label="Saved by my team" count={view.mine} />
          <div className="mb-1 mt-4 px-2.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--color-muted)]">Categories</div>
          {view.categories.map((c) => (
            <RailItem key={c} active={cat === c} onClick={() => setCat(c)} label={c} count={view.counts[c] ?? 0} />
          ))}
        </nav>

        <div ref={topRef} className="min-w-0 scroll-mt-4 p-4 lg:p-5">
          {/* toolbar */}
          <div className="flex flex-wrap items-center gap-2">
            <ToolbarSearch value={q} onChange={setQ} placeholder="Search templates" />
            <div className="lg:hidden">
              <ToolbarSelect label="Category" value={cat} onChange={setCat}
                options={[{ value: ALL, label: `All templates (${view.total})` }, { value: MINE, label: `Saved by my team (${view.mine})` },
                  ...view.categories.map((c) => ({ value: c, label: `${c} (${view.counts[c] ?? 0})` }))]} />
            </div>
            <ToolbarSelect label="Trigger" value={trig} onChange={setTrig}
              options={[{ value: '', label: 'Any trigger' }, ...(Object.keys(TRIGGER_LABEL) as TriggerType[]).map((k) => ({ value: k, label: TRIGGER_LABEL[k] }))]} />
            <ToolbarSelect label="Sort" value={sort} onChange={(v) => setSort(v as Sort)} options={SORTS} neutral />
          </div>
          <div className="mt-4 flex items-baseline gap-2">
            <h3 className="text-sm font-semibold text-[var(--color-text)]">{title}</h3>
            <span className="text-xs text-[var(--color-muted)]">{view.rows.length} {view.rows.length === 1 ? 'template' : 'templates'}</span>
            {filtered && (
              <button type="button" className="ml-auto text-xs font-medium hover:underline" style={{ color: ACCENT }}
                onClick={() => { setQ(''); setTrig(''); setCat(ALL); }}>Reset filters</button>
            )}
          </div>

          {isLoading ? (
            <div className="mt-6 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading templates…</div>
          ) : view.rows.length === 0 ? (
            <EmptyBlock icon={cat === MINE ? BookmarkCheck : Search} title={cat === MINE && !q && !trig ? 'No team templates yet' : 'No templates match'}>
              {cat === MINE ? 'Open any workflow and choose "Save as template" to share it with your team here.' : 'Try a different search or trigger.'}
            </EmptyBlock>
          ) : overview ? (
            view.groups.slice((pg - 1) * per, pg * per).map(([mod, ts]) => (
              <div key={mod} className="mt-5">
                <div className="mb-2.5 flex items-baseline gap-2">
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-[var(--color-muted)]">{mod}</h4>
                  <span className="text-xs text-[var(--color-muted)]">{ts.length}</span>
                  {ts.length > 3 && (
                    <button type="button" className="ml-auto text-xs font-medium hover:underline" style={{ color: ACCENT }} onClick={() => setCat(mod)}>
                      View all
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">{ts.slice(0, 3).map(card)}</div>
              </div>
            ))
          ) : (
            <div className="mt-3 grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">{view.rows.slice((pg - 1) * per, pg * per).map(card)}</div>
          )}
          {!isLoading && (
            <Pager page={pg} pages={pages} onPage={goTo}
              label={overview ? `Categories ${(pg - 1) * per + 1}–${Math.min(pg * per, count)} of ${count}`
                : `${(pg - 1) * per + 1}–${Math.min(pg * per, count)} of ${count} templates`} />
          )}
        </div>
      </div>
    </section>
  );
}


/** Page buttons with gaps: 1 … 4 5 6 … 12 (first, last, current ±1). */
function pageList(page: number, pages: number): (number | null)[] {
  const keep = Array.from(new Set([1, page - 1, page, page + 1, pages])).filter((n) => n >= 1 && n <= pages).sort((a, b) => a - b);
  // a gap of one page shows that page, not "…"
  return keep.flatMap((n, i) => (!i || n - keep[i - 1] === 1 ? [n] : n - keep[i - 1] === 2 ? [n - 1, n] : [null, n]));
}

function Pager({ page, pages, onPage, label }: { page: number; pages: number; onPage: (n: number) => void; label: string }) {
  if (pages <= 1) return null;
  const btn = 'inline-flex h-8 min-w-8 items-center justify-center rounded-md px-2 text-sm tabular-nums disabled:opacity-40';
  return (
    <nav aria-label="Template pages" className="mt-5 flex flex-wrap items-center gap-2 border-t border-[var(--color-border)] pt-4">
      <span className="text-xs text-[var(--color-muted)]">{label}</span>
      <div className="ml-auto flex items-center gap-1">
        <button type="button" className={`${btn} hover:bg-[var(--color-subtle)]`} disabled={page === 1} onClick={() => onPage(page - 1)} aria-label="Previous page">
          <ChevronLeft size={16} />
        </button>
        {pageList(page, pages).map((n, i) => n === null ? (
          <span key={`gap${i}`} className="px-1 text-[var(--color-muted)]">…</span>
        ) : (
          <button key={n} type="button" onClick={() => onPage(n)} aria-current={n === page ? 'page' : undefined}
            className={`${btn} ${n === page ? 'font-semibold text-white' : 'text-[var(--color-text)] hover:bg-[var(--color-subtle)]'}`}
            style={n === page ? { background: ACCENT } : undefined}>{n}</button>
        ))}
        <button type="button" className={`${btn} hover:bg-[var(--color-subtle)]`} disabled={page === pages} onClick={() => onPage(page + 1)} aria-label="Next page">
          <ChevronRight size={16} />
        </button>
      </div>
    </nav>
  );
}
