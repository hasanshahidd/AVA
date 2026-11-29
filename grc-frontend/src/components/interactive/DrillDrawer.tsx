'use client';

/**
 * <DrillDrawer> — the side panel behind every drill. Mounted once by InteractiveRoot; it shows the top
 * of the drill stack (useDrill). The page stays visible and usable beside it.
 *
 * Header   breadcrumb of the stack · title · live total (data-drill-total)
 * Toolbar  SmartSearch (text, Match on, Add filter, chips) · Group by · Export CSV (the whole filtered
 *          set) · Open in register →
 * Body     sortable table, sticky header, 50 rows a page (so 5,000 rows stay smooth), or the Group-by
 *          pivot whose rows drill one level deeper. Row click -> entity.rowDrill (deeper) or rowHref.
 * States   skeleton · empty with "Clear filters" · error with Retry.
 * Keys     Esc close · Backspace / Alt+← up one level · / focus search · Tab is trapped inside.
 * URL      ?drill=<stack> and ?d.q / d.match / d.sort / d.group / d.p for the drawer's own state.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { usePathname, useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowLeft, ArrowUp, ArrowUpRight, Download, Loader2, X } from 'lucide-react';
import { exportEntityCsv } from '@/lib/interactive/csv';
import { DRAWER_NS, useDrill } from '@/lib/interactive/drill';
import { getEntity, titleFor, type EntityDef } from '@/lib/interactive/entities';
import { clean, enc, encodeTarget, merge, type DrillTarget } from '@/lib/interactive/filters';
import { nfmt } from '@/lib/interactive/tokens';
import { openHref, wantsNewTab } from '@/lib/interactive/nav';
import { useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { Breadcrumbs } from './Breadcrumbs';
import { DrawerTools } from './DrawerTools';
import { Drill, InDrawer } from './Drill';
import { useOverlays } from './overlays';
import { SmartSearch, type SmartSearchState } from './SmartSearch';
import { FONT } from './styles';

export const DRAWER_PAGE = 50;
const W_MIN = 600, W_MAX = 760, W_KEY = 'idash.drawer.width';
const ghost = 'inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-medium text-[#334155] no-underline hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] disabled:cursor-default disabled:opacity-50';
const iconBtn = 'grid h-[28px] w-[28px] shrink-0 cursor-pointer place-items-center rounded-[8px] border-0 bg-transparent text-[#475569] hover:bg-[#EEF1F5] hover:text-[#0F172A] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] disabled:cursor-default disabled:opacity-40';

const pageName = (path: string) => {
  const seg = path.split('/').filter(Boolean)[0] ?? 'page';
  return seg.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase());
};

export function DrillDrawer() {
  const drill = useDrill();
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  if (!mounted || !drill.top) return null;
  return createPortal(<Panel target={drill.top} />, document.body);
}

function Panel({ target }: { target: DrillTarget }) {
  const drill = useDrill();
  const router = useRouter();
  const pathname = usePathname() ?? '/';
  const overlays = useOverlays();
  const entity = getEntity(target.entity);
  const ds = useUrlFilters(DRAWER_NS);
  const panel = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  const [width, setWidth] = useState(720);
  const [exporting, setExporting] = useState<string | null>(null);

  const q = ds.text('q'), matchOn = ds.list('match'), group = ds.text('group');
  const sort = ds.text('sort') || entity?.defaultSort || '';
  const page = Math.max(0, Number(ds.text('p')) || 0);
  const tKey = encodeTarget({ entity: target.entity, filters: target.filters });
  // ticked rows for the entity's optional selectAction (e.g. Compare assets); a new target starts empty
  // kept in the URL (d.sel) like the rest of the drawer's state, so Back from Compare returns to the same ticks
  const picked = ds.list('sel');
  const setPicked = (ids: string[]) => ds.set('sel', enc.list(ids) || null, 'replace');
  const ok = !!entity?.implemented;

  const rows = useQuery({
    queryKey: ['idash', 'rows', tKey, q, matchOn.join(','), sort, page],
    queryFn: () => entity!.fetch(target.filters, { skip: page * DRAWER_PAGE, limit: DRAWER_PAGE, sort: sort || undefined, q: q || undefined, matchOn }),
    // keep the rows on screen only while the SAME target is searched / sorted / paged; a deeper level (often another
    // entity) must never render the previous level's rows with its own rowKey and columns ("unique key" warning, wrong rows flashing)
    enabled: ok, placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[2] === tKey ? prev : undefined), staleTime: 15_000, retry: 1,
  });
  const groups = useQuery({
    queryKey: ['idash', 'groups', tKey, q, matchOn.join(','), group],
    queryFn: () => entity!.groups!(target.filters, group, { q: q || undefined, matchOn }),
    enabled: ok && !!group && !!entity?.groups, staleTime: 15_000, retry: 1,
  });
  const total = rows.data?.total;
  const title = target.title ?? titleFor(entity, target.filters);

  /* ----- layout: below the app header, resizable from the left edge ----- */
  useLayoutEffect(() => {
    const measure = () => setTop(Math.max(0, Math.round(document.querySelector('.cw-dashboard header')?.getBoundingClientRect().bottom ?? 0)));
    measure();
    window.addEventListener('resize', measure);
    try { const w = Number(localStorage.getItem(W_KEY)); if (w) setWidth(Math.min(W_MAX, Math.max(W_MIN, w))); } catch { /* private mode */ }
    return () => window.removeEventListener('resize', measure);
  }, []);
  const startResize = (e: React.PointerEvent) => {
    e.preventDefault();
    const move = (ev: PointerEvent) => setWidth(Math.min(W_MAX, Math.max(W_MIN, window.innerWidth - ev.clientX)));
    const up = () => {
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up);
      try { localStorage.setItem(W_KEY, String(panel.current?.offsetWidth ?? 720)); } catch { /* private mode */ }
    };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  };

  /* ----- focus: take it on open, trap Tab, give it back on close ----- */
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    panel.current?.focus();
    return () => { if (before?.isConnected) before.focus?.(); };
  }, []);
  const up = useCallback(() => (drill.stack.length > 1 ? drill.back() : drill.close()), [drill]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (document.querySelector('[data-idash-menu]')) return;   // an open menu owns the keyboard
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
      if (e.key === 'Escape') { e.preventDefault(); drill.close(); }
      else if ((e.key === 'Backspace' && !typing) || (e.key === 'ArrowLeft' && e.altKey)) { e.preventDefault(); up(); }
      else if (e.key === 'Tab' && panel.current) {
        const els = Array.from(panel.current.querySelectorAll<HTMLElement>('a[href],button:not([disabled]),input,select,[tabindex]:not([tabindex="-1"])')).filter((x) => x.offsetParent !== null);
        if (!els.length || !panel.current.contains(document.activeElement)) return;
        const first = els[0], last = els[els.length - 1];
        if (e.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [drill, up]);

  /* ----- handlers ----- */
  const search: SmartSearchState = { q, matchOn, filters: target.filters };
  const onSearch = (next: SmartSearchState) => {
    if (JSON.stringify(clean(next.filters)) !== JSON.stringify(target.filters)) drill.replaceTop({ entity: target.entity, filters: next.filters });
    ds.patch({ q: next.q || null, match: enc.list(next.matchOn) || null, p: null }, 'replace');
  };
  const sortBy = (key: string) => ds.patch({ sort: sort === `-${key}` ? key : `-${key}`, p: null }, 'replace');
  const openRow = (row: unknown, e?: React.MouseEvent | React.KeyboardEvent) => {
    const href = entity?.rowHref?.(row);
    if (href && wantsNewTab(e as React.MouseEvent)) return openHref(href, e as React.MouseEvent);   // Ctrl / middle click: the record in a new tab, origin kept
    const deeper = entity?.rowDrill?.(row);
    if (deeper) return drill.push(deeper);
    if (href) router.push(href);
  };
  const doExport = async () => {
    if (!entity) return;
    setExporting('Preparing…');
    try {
      const r = await exportEntityCsv(entity, target.filters, { q: q || undefined, matchOn, sort: sort || undefined, name: title });
      setExporting(r.rows < r.total ? `Exported the first ${nfmt(r.rows)} of ${nfmt(r.total)}` : `Exported ${nfmt(r.rows)} rows`);
    } catch { setExporting('Export failed — try again'); }
    window.setTimeout(() => setExporting(null), 3500);
  };
  const clearFilters = () => { drill.replaceTop({ entity: target.entity, filters: {} }); ds.clear('replace'); };

  const crumbs = [
    { label: pageName(pathname), onClick: () => drill.close() },
    ...drill.stack.map((t, i) => ({ label: t.title ?? titleFor(getEntity(t.entity), t.filters), onClick: () => drill.goTo(i) })),
  ];
  const [titleHead, ...titleTail] = title.split(' · ');
  const titleRest = titleTail.join(' · ');
  const groupDef = entity?.groupBys.find((g) => g.key === group);
  const pages = total == null ? 1 : Math.max(1, Math.ceil(total / DRAWER_PAGE));
  const from = total ? page * DRAWER_PAGE + 1 : 0, to = Math.min(total ?? 0, (page + 1) * DRAWER_PAGE);

  return (
    <InDrawer.Provider value>
      {/* backdrop: the page behind is dimmed and blurred; a click on it closes the panel. A sibling of the panel, so the panel's own export never contains it. */}
      <div data-drill-backdrop aria-hidden onClick={drill.close} className="idr-backdrop fixed inset-x-0 bottom-0 z-[59]" style={{ top }} />
      <div ref={panel} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1} data-drill-drawer
        className="fixed bottom-0 right-0 z-[60] flex flex-col border-l border-[#C9D5E1] bg-white text-[12.5px] text-[#0F172A] shadow-[-18px_0_40px_-18px_rgba(15,23,42,.28)] outline-none"
        style={{ top, width, maxWidth: 'calc(100vw - 56px)', fontFamily: FONT }}>
        <div onPointerDown={startResize} role="separator" aria-orientation="vertical" aria-label="Resize panel" title="Drag to resize"
          className="absolute inset-y-0 left-[-3px] z-10 w-[7px] cursor-col-resize hover:bg-[rgba(0,91,150,.18)]" />

        {/* header */}
        <div className="shrink-0 border-b border-[#E2E5EC] px-4 pb-3 pt-2.5">
          <div className="flex items-center gap-1">
            <button type="button" className={iconBtn} onClick={up} disabled={drill.stack.length < 2} aria-label="Up one level" title="Up one level (Backspace)"><ArrowLeft size={15} /></button>
            <Breadcrumbs items={crumbs} className="flex-1" />
            <button type="button" className={iconBtn} onClick={drill.close} aria-label="Close panel" title="Close (Esc)"><X size={16} /></button>
          </div>
          {/* the title once: the entity as the heading, its filter as one muted sentence (the chips below are the editable form). The h2 text stays the whole title. */}
          <div className="mt-1.5 flex items-start gap-3 pl-1">
            <h2 className="m-0 min-w-0 flex-1 !text-[16px] !font-bold !leading-[1.3] text-[#0F172A]" title={title}>
              {titleHead}
              {titleRest && <><span className="sr-only"> · </span><span className="mt-0.5 block text-[12px] font-normal leading-[1.45] text-[#64748B]">{titleRest}</span></>}
            </h2>
            <span className="shrink-0 rounded-[8px] border border-[#D5E1EC] bg-[#EFF5FA] px-2.5 py-1 text-[12px] text-[#475569]" aria-live="polite">
              <b data-drill-total data-loading={rows.isFetching || undefined} className="text-[16px] font-bold tabular-nums text-[#0F172A]" style={{ opacity: rows.isPlaceholderData ? 0.45 : 1 }}>{total == null ? '…' : nfmt(total)}</b>{' '}
              {total === 1 ? entity?.label : entity?.plural}
            </span>
          </div>
        </div>

        {!ok ? (
          <State title={`“${target.entity}” has no drill-down yet`} body="This entity is registered but not implemented." action="Close" onAction={drill.close} />
        ) : (
          <>
            {/* toolbar */}
            <div data-drill-toolbar className="shrink-0 border-b border-[#E2E5EC] bg-[#F6F8FB] px-4 py-2.5">
              <SmartSearch entity={entity.key} value={search} onChange={onSearch}>
                {entity.groupBys.length > 0 && entity.groups && (
                  <label className="inline-flex shrink-0 items-center gap-1.5 text-[12px] text-[#64748B]">
                    <span className="sr-only">Group by</span>
                    <select value={group} onChange={(e) => ds.patch({ group: e.target.value || null, p: null }, 'replace')} aria-label="Group by"
                      className="h-[30px] w-[124px] cursor-pointer rounded-[8px] border border-[#E2E5EC] bg-white px-2 text-[12px] font-medium text-[#334155] outline-none focus:border-[#005B96]">
                      <option value="">Group by…</option>
                      {entity.groupBys.map((g) => <option key={g.key} value={g.key}>By {g.label.toLowerCase()}</option>)}
                    </select>
                  </label>
                )}
                <DrawerTools className={ghost} stack={drill.stack} title={title} pageName={pageName(pathname)} panel={panel}
                  q={q} matchOn={matchOn} sort={sort} group={group} groupLabel={entity.groupBys.find((g) => g.key === group)?.label} />
                <a className={`${ghost} !border-[#005B96] !text-[#005B96]`} href={entity.toRegisterUrl(target.filters, { q: q || undefined })}
                  onClick={(e) => { if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); router.push(entity.toRegisterUrl(target.filters, { q: q || undefined })); }}
                  data-open-register title={`Open these ${entity.plural} in the register`}>Register<ArrowUpRight size={13} /></a>
              </SmartSearch>
              {exporting && exporting !== 'Preparing…' && <p role="status" className="m-0 mt-1.5 text-[11.5px] text-[#047857]">{exporting}</p>}
            </div>

            {entity.selectAction && picked.length > 0 && (
              <div data-drill-selection className="flex shrink-0 items-center gap-2 border-b border-[#E2E5EC] bg-[#F1F6FA] px-4 py-1.5 text-[12px] text-[#334155]">
                <b className="tabular-nums">{picked.length}</b> selected
                {picked.length >= entity.selectAction.min && picked.length <= entity.selectAction.max
                  ? <button type="button" data-drill-select-action onClick={() => router.push(entity.selectAction!.href(picked))}
                      className="cursor-pointer rounded-md border border-[#005B96] bg-[#005B96] px-2.5 py-[3px] text-[12px] font-medium text-white hover:bg-[#014A81]">{entity.selectAction.label} {picked.length}</button>
                  : <span className="text-[#64748B]">{entity.selectAction.label} needs {entity.selectAction.min}–{entity.selectAction.max}</span>}
                <button type="button" onClick={() => setPicked([])} className="ml-auto cursor-pointer border-0 bg-transparent p-0 text-[12px] text-[#005B96] hover:underline">Clear</button>
              </div>
            )}
            {/* body */}
            <div className="relative min-h-0 flex-1 overflow-y-auto overflow-x-hidden" data-drill-body aria-busy={rows.isFetching || undefined}>
              {rows.isError ? (
                <State title={`Could not load ${entity.plural}`} body="The service did not answer. Nothing was changed." action="Retry" onAction={() => rows.refetch()} />
              ) : rows.isLoading ? (
                <Skeleton />
              ) : total === 0 ? (
                <State title={`No ${entity.plural} match`} body={q ? `Nothing matches “${q}” within ${title}.` : `${title}: nothing here right now.`}
                  action="Clear filters" onAction={clearFilters} />
              ) : group && groupDef ? (
                <GroupList entity={entity} target={target} facet={groupDef.facet ?? groupDef.key} label={groupDef.label} groups={groups.data} loading={groups.isLoading} error={groups.isError} retry={() => groups.refetch()} />
              ) : (
                <table className="w-full table-fixed border-collapse" style={{ opacity: rows.isPlaceholderData ? 0.55 : 1 }}>
                  <colgroup>{entity.columns.map((c) => <col key={c.key} style={c.width ? { width: c.width } : undefined} />)}</colgroup>
                  <thead>
                    <tr>
                      {entity.columns.map((c) => {
                        const dir = sort === c.sort ? 'ascending' : sort === `-${c.sort}` ? 'descending' : undefined;
                        return (
                          <th key={c.key} scope="col" aria-sort={c.sort ? dir ?? 'none' : undefined}
                            className="sticky top-0 z-[1] px-2 py-[8px] text-[10px] uppercase tracking-[.02em] first:pl-4 last:pr-3"
                            style={{ textAlign: c.align ?? 'left' }}>
                            {c.sort ? (
                              <button type="button" onClick={() => sortBy(c.sort!)} title={`Sort by ${c.label}`}
                                className="inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-[10px] font-bold uppercase tracking-[.02em] text-inherit hover:text-[#005B96] outline-none focus-visible:underline">
                                {c.label}{dir === 'ascending' ? <ArrowUp size={11} /> : dir === 'descending' ? <ArrowDown size={11} /> : null}
                              </button>
                            ) : c.label}
                          </th>
                        );
                      })}
                    </tr>
                  </thead>
                  <tbody>
                    {(rows.data?.rows ?? []).map((r, ri) => {
                      const deeper = !!entity.rowDrill?.(r), href = entity.rowHref?.(r) ?? null;
                      const name = entity.columns[0].text(r);
                      return (
                        <tr key={entity.rowKey(r) ?? `row-${ri}`} role="button" tabIndex={0} data-drill-row aria-label={deeper || href ? `${name}. Press Enter to ${deeper ? 'drill deeper' : 'open'}.` : name}
                          onClick={(e) => { if ((e.target as Element).closest('a[href]')) return; openRow(r, e); }} onAuxClick={(e) => { if (e.button === 1 && !(e.target as Element).closest('a[href]')) openRow(r, e); }}
                          onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openRow(r, e); } }}
                          onContextMenu={(e) => {
                            e.preventDefault();
                            const kb = e.clientX === 0 && e.clientY === 0, b = e.currentTarget.getBoundingClientRect();
                            overlays.showMenu(kb ? b.left + 16 : e.clientX, kb ? b.bottom : e.clientY, [
                              ...(deeper ? [{ label: 'Drill deeper', onSelect: () => openRow(r) }] : []),
                              ...(href ? [{ label: `Open ${entity.label}`, onSelect: () => router.push(href) }, { label: 'Open in new tab', onSelect: () => openHref(href, { ctrlKey: true }) }] : []),
                              { separator: true as const },
                              { label: 'Copy name', onSelect: () => { void navigator.clipboard?.writeText(name); } },
                              ...(href ? [{ label: 'Copy link', onSelect: () => { void navigator.clipboard?.writeText(new URL(href, window.location.origin).toString()); } }] : []),
                            ], name);
                          }}
                          className="cursor-pointer border-b border-[#E2E8F0] outline-none even:bg-[#FAFBFD] hover:bg-[#EFF5FA] focus-visible:bg-[#EAF2F8]">
                          {entity.columns.map((c, i) => (
                            <td key={c.key} title={c.text(r) || undefined} className="overflow-hidden px-2 py-[8px] align-middle text-[12px] first:pl-4 last:pr-4" style={{ textAlign: c.align ?? 'left' }}>
                              {i === 0 && entity.selectAction ? (
                                <input type="checkbox" data-drill-select aria-label={`Select ${name}`} checked={picked.includes(String(entity.rowKey(r)))}
                                  onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}
                                  onChange={() => { const k = String(entity.rowKey(r)); setPicked(picked.includes(k) ? picked.filter((x) => x !== k) : [...picked, k]); }}
                                  className="float-left mr-2 mt-[3px] h-[14px] w-[14px] cursor-pointer accent-[#005B96]" />
                              ) : null}
                              {i === 0 && deeper && href ? (
                                <span className="flex min-w-0 items-center gap-1.5">
                                  <span className="min-w-0 flex-1">{c.render(r, { q })}</span>
                                  <a href={href} onClick={(e) => { e.stopPropagation(); if (!(e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); router.push(href); } }}
                                    aria-label={`Open ${name}`} title={`Open ${entity.label} page`} className="grid h-5 w-5 shrink-0 place-items-center rounded text-[#64748B] hover:bg-[#E2E8F0] hover:text-[#005B96]"><ArrowUpRight size={13} /></a>
                                </span>
                              ) : c.render(r, { q })}
                            </td>
                          ))}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>

            {/* footer: pager */}
            {!group && !!total && (
              <div className="flex shrink-0 items-center gap-2 border-t border-[#E2E5EC] bg-[#F6F8FB] px-4 py-2 text-[11.5px] text-[#475569]">
                <span className="flex-1 tabular-nums" data-drill-range>{nfmt(from)}–{nfmt(to)} of {nfmt(total)}{rows.isFetching && <Loader2 size={11} className="ml-1.5 inline animate-spin" />}</span>
                <button type="button" className={ghost} disabled={page === 0} onClick={() => ds.set('p', page > 1 ? String(page - 1) : null, 'replace')}>Previous</button>
                <span className="tabular-nums">Page {page + 1} / {nfmt(pages)}</span>
                <button type="button" className={ghost} disabled={page + 1 >= pages} onClick={() => ds.set('p', String(page + 1), 'replace')}>Next</button>
              </div>
            )}
          </>
        )}
      </div>
    </InDrawer.Provider>
  );
}

/** The Group-by pivot: one row per group, each a <Drill> one level deeper (so a group has peek + menu too). */
function GroupList({ entity, target, facet, label, groups, loading, error, retry }: {
  entity: EntityDef; target: DrillTarget; facet: string; label: string;
  groups?: { key: string; label: string; count: number }[]; loading: boolean; error: boolean; retry: () => void;
}) {
  if (error) return <State title="Could not load the groups" body="The service did not answer." action="Retry" onAction={retry} />;
  if (loading || !groups) return <Skeleton />;
  const max = Math.max(1, ...groups.map((g) => g.count));
  return (
    <ul className="m-0 flex list-none flex-col px-4 py-2" aria-label={`Grouped by ${label.toLowerCase()}`}>
      {groups.map((g) => {
        const filters = merge(target.filters, { [facet]: g.key });
        return (
          <Drill key={g.key} as="li" entity={entity.key} scope="none" filters={filters} count={g.count} label={g.label}
            title={`${titleFor(entity, target.filters)} · ${g.label}`} variant="row" more
            className="flex items-center gap-3 border-b border-[#E2E8F0] py-[8px] text-[12.5px]" data-drill-group={g.key}>
            <span className="w-[42%] shrink-0 break-words font-medium text-[#0F172A]" title={g.label}>{g.label}</span>
            <span className="relative block h-[8px] min-w-[40px] flex-1 rounded-[4px] bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 block rounded-[4px] bg-[#005B96]" style={{ width: `${(g.count / max) * 100}%`, minWidth: 3 }} /></span>
            <b className="w-[56px] shrink-0 text-right font-semibold tabular-nums">{nfmt(g.count)}</b>
          </Drill>
        );
      })}
    </ul>
  );
}

function Skeleton() {
  return (
    <div className="m-4 flex flex-col gap-3 rounded-[10px] border border-[#E2E5EC] bg-white p-4" role="status" aria-live="polite">
      {Array.from({ length: 9 }, (_, i) => <span key={i} aria-hidden className="block h-[14px] animate-pulse rounded bg-[#EEF1F5]" style={{ width: `${94 - (i % 4) * 9}%` }} />)}
      <span className="sr-only">Loading</span>
    </div>
  );
}

function State({ title, body, action, onAction }: { title: string; body: string; action: string; onAction: () => void }) {
  return (
    <div className="m-4 flex min-h-[200px] flex-col items-center justify-center gap-1.5 rounded-[10px] border border-dashed border-[#C9D5E1] bg-[#F9FBFC] px-8 py-6 text-center" data-drill-state>
      <p className="m-0 text-[13px] font-semibold text-[#0F172A]">{title}</p>
      <p className="m-0 max-w-[380px] text-[12px] leading-[1.5] text-[#64748B]">{body}</p>
      <button type="button" onClick={onAction} className={`${ghost} mt-2 !border-[#005B96] !text-[#005B96]`}>{action}</button>
    </div>
  );
}
