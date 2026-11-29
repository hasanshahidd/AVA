'use client';

/**
 * Explore (/search) — questions that relate modules.
 *
 *   URL (the public link format, docs/interactive/SEARCH.md):  /search?q=<query text>[&sort=][&group=][&lens=<row id>]
 *
 * One query, two editors kept in step by the backend: the typed form (qualifiers) and the visual
 * builder. Around the result table: the relation counts of every row (drill), the hops to every related
 * module (turn the search around), what the matched records have in common (facets — click to narrow),
 * a group-by, a relation lens on the selected row, CSV export and saved views.
 */
import { Suspense, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ArrowLeftRight, Download, ExternalLink, Loader2, Play, X } from 'lucide-react';
import { SavedViews, updateUrl, useOverlays, useTileTools, type MenuItem } from '@/components/interactive';
import { CrossSearch, recordQueries } from '@/components/search/CrossSearch';
import { FilterButton, FilterChips, FiltersPanel, useFilterCatalogue } from '@/components/search/FiltersPanel';
import { QueryBuilder } from '@/components/search/QueryBuilder';
import { RelationChips, relationOpensDrawer, useOpenRelation } from '@/components/search/RelationChips';
import { registerLink, type RegisterLink } from '@/components/search/registerLink';
import { addToReportItem } from '@/lib/interactive/addToReport';
import { exploreEntity } from '@/lib/interactive/entities/_search';
import { explore, exploreHref, searchError, searchSchema, type Cond, type ExploreResult, type FacetValue, type Hit, type QTree, type SchemaEntity } from '@/lib/interactive/search-api';
import { fromTree, qualifiers, withFilter, type Picks } from '@/lib/interactive/searchFilters';
import { SEV, sevOf } from '@/lib/interactive/tokens';
import { navigate } from '@/lib/interactive/nav';

const DEFAULT_Q = 'type:asset';
const PAGE = 50;
const WIDE = ['os', 'cve', 'ref'];           // result columns that need more room than a status or a number
const card = 'rounded-[12px] border border-[#E2E5EC] bg-white';
const btn = 'inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F6F7FB] disabled:cursor-default disabled:opacity-50 outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
const sel = 'h-[30px] max-w-[128px] rounded-[8px] border border-[#E2E5EC] bg-white !py-0 !pl-2 !pr-6 !text-[12px] capitalize text-[#334155] outline-none [background-position:right_2px_center] focus:border-[#005B96]';
const head = 'm-0 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]';

const setParams = (changes: Record<string, string | null>, mode: 'push' | 'replace' = 'push') =>
  updateUrl((p) => { for (const [k, v] of Object.entries(changes)) { if (v) p.set(k, v); else p.delete(k); } }, mode);

export default function ExplorePage() {
  return <Suspense fallback={null}><Explore /></Suspense>;
}

function Explore() {
  const sp = useSearchParams();
  const q = sp?.get('q')?.trim() || DEFAULT_Q;
  const sort = sp?.get('sort') || '';
  const group = sp?.get('group') || '';
  const lens = sp?.get('lens') || '';
  const [text, setText] = useState(q);
  const [limit, setLimit] = useState(PAGE);
  const [buildError, setBuildError] = useState('');
  const [panel, setPanel] = useState(false);
  // "Advanced" = the typed query and the visual builder; closed by default, remembered per browser
  const [advanced, setAdvanced] = useState(false);
  useEffect(() => { try { setAdvanced(localStorage.getItem('idash.explore.advanced') === '1'); } catch { /* private mode */ } }, []);
  const toggleAdvanced = () => setAdvanced((o) => { try { localStorage.setItem('idash.explore.advanced', o ? '0' : '1'); } catch { /* private mode */ } return !o; });
  const [words, setWords] = useState('');
  useEffect(() => { setText(q); setLimit(PAGE); setBuildError(''); }, [q]);

  const schema = useQuery({ queryKey: ['idash', 'search-schema'], queryFn: searchSchema, staleTime: 5 * 60_000 });
  const res = useQuery({
    queryKey: ['idash', 'explore', q, sort, group, limit], placeholderData: keepPreviousData, retry: false, staleTime: 20_000,
    queryFn: ({ signal }) => explore({ q, sort: sort || undefined, group_by: group || undefined, limit }, signal),
  });
  const data = res.data;
  const ent = schema.data?.entities.find((e) => e.key === data?.entity);
  const openRelation = useOpenRelation();

  const run = (next: string) => setParams({ q: next.trim() || null, sort: null, group: null, lens: null });
  /** A tree edited in the builder -> its text (the backend is the only writer of the grammar) -> the URL. */
  const applyTree = async (tree: QTree) => {
    try { setBuildError(''); run((await explore({ query: tree, limit: 1, extras: false })).text); } catch (e) { setBuildError(searchError(e)); }
  };
  const addCond = (cond: Cond) => data && applyTree({ ...data.query, where: [...data.query.where, cond] });
  const reg = data && ent ? registerLink(data.query, ent) : null;
  // the plain-language Filters: read from the query tree, written back to it (the backend stays the only writer of the grammar)
  const cat = useFilterCatalogue().data;
  const picks = useMemo<Picks>(() => ({ types: data ? [data.entity] : [], f: data && cat ? fromTree(data.query, cat) : {} }), [data, cat]);
  useEffect(() => { setWords(data?.query.q ?? ''); }, [data?.query.q]);
  const setPicks = (next: Picks) => {
    if (!data || !cat) return;
    const type = next.types[0] ?? data.entity;
    if (type !== data.entity) {            // another record type: the same words and the filters that can reach it
      run(`type:${type} ${data.query.q} ${qualifiers(next.f, cat, (d) => !!d.reach[type])}`.replace(/\s+/g, ' '));
      return;
    }
    let tree: QTree | null = data.query;
    for (const d of cat.filters) if ((next.f[d.key] ?? '') !== (picks.f[d.key] ?? '') && tree) tree = withFilter(tree, d, next.f[d.key] ?? '');
    if (tree) void applyTree(tree);
  };
  const lensRow = data?.rows.find((r) => String(r.id) === lens);
  const stale = (res.isFetching || res.isPlaceholderData) && !!data;      // the rows on screen belong to the previous query
  const error = buildError || (res.isError ? searchError(res.error) : '');

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 text-[12.5px] text-[#0F172A]" data-explore>
      <div className={`${card} shrink-0 p-3`}>
        <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (data) void applyTree({ ...data.query, q: words.trim() }); }} data-explore-plain>
          <input value={words} onChange={(e) => setWords(e.target.value)} spellCheck={false} autoComplete="off" maxLength={200} aria-label="Search within these records" data-explore-words-input
            placeholder={`Search ${ent?.plural ?? 'records'} by name, IP address, CVE, software…`}
            className="h-[32px] min-w-0 flex-1 rounded-[8px] border border-[#E2E5EC] bg-white !px-2.5 !py-0 !text-[12.5px] text-[#0F172A] outline-none placeholder:text-[#94A3B8] focus:border-[#005B96] focus:ring-2 focus:ring-[rgba(0,91,150,.18)]" />
          <button type="submit" className="inline-flex h-[32px] cursor-pointer items-center gap-1.5 rounded-[8px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81]">Search</button>
          <FilterButton open={panel} n={Object.keys(picks.f).length} onClick={() => setPanel((o) => !o)} />
          <button type="button" onClick={toggleAdvanced} aria-expanded={advanced} data-advanced className="cursor-pointer whitespace-nowrap border-0 bg-transparent p-0 text-[11.5px] font-medium text-[#64748B] underline-offset-2 hover:text-[#005B96] hover:underline">Advanced</button>
          <SavedViews scope="explore" current={{ q, sort, group }} onApply={(p) => setParams({ q: String(p.q ?? ''), sort: String(p.sort ?? '') || null, group: String(p.group ?? '') || null, lens: null })} />
        </form>
        {Object.keys(picks.f).length > 0 && <div className="pt-2"><FilterChips cat={cat} picks={{ types: [], f: picks.f }} onChange={(p) => setPicks({ types: picks.types, f: p.f })} /></div>}
        {panel && <FiltersPanel cat={cat} picks={picks} onChange={setPicks} single typeKeys={schema.data?.palette} className="mt-2 max-h-[236px] border-t border-[#F1F3F7] pt-2" />}
        {advanced && <form className="mt-2 flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); run(text); }}>
          <input value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} autoComplete="off" maxLength={600} aria-label="Query" data-explore-text
            placeholder='type:asset os:"Windows 11" pkg:openssl<3.0.8 has:findings(sev:critical kev:yes) no:agents'
            className="h-[32px] min-w-0 flex-1 rounded-[8px] border border-[#E2E5EC] bg-white !px-2.5 !py-0 font-mono !text-[12.5px] text-[#0F172A] outline-none placeholder:text-[#94A3B8] focus:border-[#005B96] focus:ring-2 focus:ring-[rgba(0,91,150,.18)]" />
          <button type="submit" className="inline-flex h-[32px] cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-white px-3 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB]"><Play size={12} />Run</button>
        </form>}
        {data && !error && <p className="m-0 pt-2 text-[12px] leading-[1.4] text-[#334155]" data-explore-words><span className="text-[#64748B]">Showing: </span>{data.words}</p>}
        {error && <p role="alert" className="m-0 pt-2 text-[12px] text-[#B91C1C]" data-explore-error>{error} {res.isError && <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => res.refetch()}>Retry</button>}</p>}
        {advanced && schema.data && data && <div className="mt-2.5 max-h-[158px] overflow-y-auto"><QueryBuilder schema={schema.data} tree={data.query} onChange={applyTree} /></div>}
      </div>

      <div className="flex min-h-0 flex-1 gap-3">
        <section className={`${card} flex min-w-0 flex-1 flex-col overflow-hidden`} aria-busy={stale} data-tile data-tile-title="Explore results">
          <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-[#F1F3F7] px-3 py-2">
            {data ? (
              <span className={stale ? 'opacity-60' : ''}><b className="text-[15px] font-bold tabular-nums" data-explore-total={data.total} data-explore-entity={data.entity} data-explore-for={data.text} data-loading={stale ? '' : undefined}>{data.total.toLocaleString()}</b> {data.counting} <span className="text-[#94A3B8]">· {data.took_ms} ms</span></span>
            ) : <span className="text-[#64748B]">{res.isError ? 'No result' : 'Searching…'}</span>}
            {stale && <Loader2 size={13} className="animate-spin text-[#005B96]" aria-hidden />}
            <span className="ml-auto" />
            {ent && (
              <>
                <label className="flex items-center gap-1.5 text-[11.5px] text-[#64748B]">Sort
                  <select className={sel} value={sort || data?.sort || ''} onChange={(e) => setParams({ sort: e.target.value })} data-explore-sort>
                    {ent.sorts.flatMap((s) => [[`-${s}`, `${labelOf(ent, s)} ↓`], [s, `${labelOf(ent, s)} ↑`]]).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                </label>
                <label className="flex items-center gap-1.5 text-[11.5px] text-[#64748B]">Group by
                  <select className={sel} value={group} onChange={(e) => setParams({ group: e.target.value || null })} data-explore-group>
                    <option value="">None</option>
                    {ent.fields.filter((f) => f.facet).map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
                  </select>
                </label>
                {reg && (
                  <Link href={reg.href} className={btn} data-open-register data-dropped={reg.dropped.length}
                    title={reg.dropped.length ? `Opens the ${ent.plural} register with the filters it can apply. Not applied there: ${reg.dropped.join(', ')}.` : `Open these ${ent.plural} in the register with the same filters`}>
                    <ExternalLink size={13} />Open in register{reg.dropped.length > 0 && <span className="text-[#B45309]"> · {reg.dropped.length} not applied there</span>}
                  </Link>
                )}
                {data && <ResultTools ent={ent} data={data} q={q} sort={sort} reg={reg} />}
              </>
            )}
          </div>
          {data?.groups && (
            <div className="max-h-[150px] shrink-0 overflow-y-auto border-b border-[#F1F3F7] px-3 py-2" data-explore-groups>
              <Bars values={data.groups} total={data.total} onPick={(v) => addCond(v.cond)} empty="No value to group by." />
            </div>
          )}
          <div className="min-h-0 flex-1 overflow-auto">
            {!data && res.isLoading && <div className="space-y-2 p-3">{Array.from({ length: 8 }, (_, i) => <div key={i} className="h-8 animate-pulse rounded bg-[#F1F3F7]" />)}</div>}
            {data && data.total === 0 && (
              <div className="grid h-full place-items-center p-6 text-center text-[#64748B]" data-explore-empty>
                <div><p className="m-0 text-[13px] font-semibold text-[#334155]">No {ent?.plural ?? 'records'} match this query</p>
                  <button type="button" className={`${btn} mt-2`} onClick={() => run(data.text.split(' ')[0])}>Clear conditions</button></div>
              </div>
            )}
            {data && data.total > 0 && ent && <ResultTable data={data} columns={ent.columns} lens={lens} onLens={(id) => setParams({ lens: id === lens ? null : id }, 'replace')} onRelation={openRelation} />}
            {data && data.rows.length < data.total && (
              <div className="p-2 text-center"><button type="button" className={btn} onClick={() => setLimit((n) => n + PAGE * 4)}>Show more ({data.rows.length.toLocaleString()} of {data.total.toLocaleString()})</button></div>
            )}
          </div>
        </section>

        <aside className={`${card} flex w-[300px] shrink-0 flex-col gap-3 overflow-y-auto p-3`} aria-label="Relations and common specifications">
          {lensRow && (
            <div data-lens={lensRow.id}>
              <div className="flex items-center gap-1.5">
                <p className={head}>Relation lens</p>
                <button type="button" aria-label="Close the relation lens" onClick={() => setParams({ lens: null }, 'replace')} className="ml-auto grid h-5 w-5 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:text-[#0F172A]"><X size={13} /></button>
              </div>
              <Link href={lensRow.href} className="mt-1 flex items-center gap-1 truncate text-[12.5px] font-semibold text-[#005B96] hover:underline" title="Open the record">{lensRow.title}<ExternalLink size={11} /></Link>
              <ul className="m-0 mt-1.5 list-none p-0">
                {lensRow.relations.map((r) => (
                  <li key={r.rel}>
                    <button type="button" disabled={!r.count} onClick={() => openRelation(r)} data-lens-rel={r.rel} data-relation-count={r.count}
                      title={r.count ? `Open these ${r.label} ${relationOpensDrawer(r) ? 'as a drill-down' : 'in Explore'}` : undefined}
                      className="flex w-full cursor-pointer items-center gap-2 rounded-[6px] border-0 bg-transparent px-1.5 py-[5px] text-left text-[12px] capitalize text-[#334155] hover:bg-[#EFF5FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-transparent">
                      <span className="min-w-0 flex-1 truncate">{r.label}{r.note ? ` · ${r.note}` : ''}</span><b className="tabular-nums text-[#0F172A]">{r.count.toLocaleString()}</b>
                    </button>
                  </li>
                ))}
              </ul>
              <p className={`${head} mt-2`}>Cross-search from this record</p>
              <CrossSearch queries={recordQueries(data!.entity, lensRow.id)} className="mt-1" />
            </div>
          )}
          {data?.pivots && (
            <div data-pivots>
              <p className={head}>{data.total === 1 ? `This ${data.counting} relates to` : `These ${data.total.toLocaleString()} ${data.counting} relate to`}</p>
              <ul className="m-0 mt-1 list-none p-0">
                {data.pivots.map((p) => (
                  <li key={p.rel}>
                    <button type="button" disabled={!p.count || !p.q} onClick={() => p.q && run(p.q)} data-pivot={p.rel} data-pivot-count={p.count}
                      title={p.q ? `Turn the search around: list these ${p.label}` : 'This query is already as deep as it can go'}
                      className="flex w-full cursor-pointer items-center gap-2 rounded-[6px] border-0 bg-transparent px-1.5 py-[5px] text-left text-[12px] capitalize text-[#334155] hover:bg-[#EFF5FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-transparent">
                      <ArrowLeftRight size={12} className="shrink-0 text-[#94A3B8]" aria-hidden /><span className="min-w-0 flex-1 truncate">{p.label}</span><b className="tabular-nums text-[#0F172A]">{p.count.toLocaleString()}</b>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {!!data?.facets?.length && (
            <div data-common>
              <p className={head}>What they have in common</p>
              {data.facets.map((f) => (
                <div key={f.key} className="mt-2" data-facet={f.key}>
                  <p className="m-0 pb-0.5 text-[11.5px] font-semibold text-[#334155]">{f.label}</p>
                  <Bars values={f.values} total={data.total} onPick={(v) => addCond(v.cond)} />
                </div>
              ))}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}

/**
 * "Download" of the result table — the kit's own export path (image, CSV, Excel, PDF, print: every matching
 * row with the header block and the progress toast), plus "Add to a report" where the Report Builder has
 * a dataset for these records.
 */
function ResultTools({ ent, data, q, sort, reg }: { ent: SchemaEntity; data: ExploreResult; q: string; sort: string; reg: RegisterLink | null }) {
  const ref = useRef<HTMLButtonElement>(null);
  const overlays = useOverlays();
  const def = useMemo(() => exploreEntity(ent, sort || data.sort), [ent, sort, data.sort]);
  const tools = useTileTools(ref, { title: `Explore: ${data.counting}`, entity: def, filters: { query: q } });
  const open = () => {
    const r = ref.current!.getBoundingClientRect();
    const report: MenuItem = reg
      ? addToReportItem(reg.entity, reg.dropped.length ? { ...reg.filters, ...Object.fromEntries(reg.dropped.map((d) => [d, 'not applied'])) } : reg.filters, `Explore: ${data.words}`.slice(0, 120))
      : { label: 'Add to a report: no dataset for these records', disabled: true, onSelect: () => undefined };
    overlays.showMenu(r.right - 250, r.bottom + 4, [...tools.items.slice(0, 6), { separator: true }, report], 'Download, print or report these results');
  };
  return (
    <button ref={ref} type="button" className={btn} onClick={open} disabled={!data.total} aria-haspopup="menu" data-explore-download
      title="Download or print every matching row (image, CSV, Excel, PDF), or add this view to a report">
      <Download size={13} />Download
    </button>
  );
}

const labelOf = (ent: { relations: { key: string; label: string }[]; fields: { key: string; label: string }[] }, key: string) =>
  key === 'title' ? 'Name' : ent.relations.find((r) => r.key === key)?.label ?? ent.fields.find((f) => f.key === key)?.label ?? key;

/** Value rows with a share bar. A click narrows the query to that value. */
function Bars({ values, total, onPick, empty }: { values: FacetValue[]; total: number; onPick: (v: FacetValue) => void; empty?: string }) {
  if (!values.length) return <p className="m-0 text-[#94A3B8]">{empty ?? '—'}</p>;
  return (
    <ul className="m-0 list-none p-0">
      {values.map((v) => (
        <li key={v.value}>
          <button type="button" onClick={() => onPick(v)} data-facet-value={v.value} data-facet-count={v.count}
            title={`${v.count.toLocaleString()} of ${total.toLocaleString()} — click to narrow the query to “${v.value}”`}
            className="relative flex w-full cursor-pointer items-center gap-2 overflow-hidden rounded-[5px] border-0 bg-transparent px-1.5 py-[3px] text-left text-[11.5px] text-[#334155] hover:bg-[#EFF5FA] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
            <span aria-hidden className="absolute inset-y-[2px] left-0 rounded-[4px] bg-[#DCEAF4]" style={{ width: `${total ? Math.max(2, (v.count / total) * 100) : 0}%` }} />
            <span className="relative min-w-0 flex-1 truncate">{v.value}</span>
            <b className="relative tabular-nums text-[#0F172A]">{v.count.toLocaleString()}</b>
          </button>
        </li>
      ))}
    </ul>
  );
}

function ResultTable({ data, columns, lens, onLens, onRelation }: {
  data: ExploreResult; columns: { key: string; label: string }[]; lens: string; onLens: (id: string) => void; onRelation: (r: Hit['relations'][number]) => void;
}) {
  const overlays = useOverlays();
  /** Right-click / Shift+F10 on a row: open the record, its relation lens, each relation, cross-search, copy. */
  const rowMenu = (e: React.MouseEvent<HTMLElement>, r: Hit) => {
    e.preventDefault();
    const kb = e.clientX === 0 && e.clientY === 0, b = e.currentTarget.getBoundingClientRect();
    const items: MenuItem[] = [
      { label: 'Open record', onSelect: () => { navigate(r.href); } },
      { label: 'Open in new tab', onSelect: () => { window.open(r.href, '_blank', 'noopener'); } },
      { label: String(r.id) === lens ? 'Close relation lens' : 'Relation lens', hint: 'click', onSelect: () => onLens(String(r.id)) },
      { separator: true },
      ...r.relations.filter((x) => x.count > 0).map((x): MenuItem => ({ label: `Open ${x.count.toLocaleString()} ${x.label}`, hint: relationOpensDrawer(x) ? 'drill-down' : 'Explore', onSelect: () => onRelation(x) })),
      { separator: true },
      { label: 'Search everywhere for this name', onSelect: () => { navigate(exploreHref(r.title)); } },
      { label: 'Copy name', onSelect: () => { void navigator.clipboard?.writeText(r.title); } },
      { label: 'Copy link', onSelect: () => { void navigator.clipboard?.writeText(new URL(r.href, window.location.origin).toString()); } },
    ];
    overlays.showMenu(kb ? b.left + 24 : e.clientX, kb ? b.bottom : e.clientY, items, r.title);
  };
  const th = 'sticky top-0 z-[1] border-b border-[#E2E5EC] bg-[#F6F7FB] px-2 !py-[7px] text-left !text-[10.5px] !font-semibold uppercase tracking-[.04em] text-[#64748B] first:pl-3';
  return (
    <table className="w-full table-fixed border-collapse text-[12px]">
      <colgroup><col style={{ width: '23%' }} />{columns.map((c) => <col key={c.key} style={WIDE.includes(c.key) ? { width: '15%' } : undefined} />)}<col style={{ width: '33%' }} /></colgroup>
      <thead><tr><th className={th}>Name</th>{columns.map((c) => <th key={c.key} className={th}>{c.label}</th>)}<th className={th} title="Click a count to open those records">Related</th></tr></thead>
      <tbody>
        {data.rows.map((r) => {
          const on = String(r.id) === lens;
          return (
            <tr key={r.id} data-explore-row={r.id} aria-selected={on} tabIndex={0} onClick={() => onLens(String(r.id))} onContextMenu={(e) => rowMenu(e, r)}
              onKeyDown={(e) => { if (e.target === e.currentTarget && e.key === 'Enter') onLens(String(r.id)); }}
              title="Click the row for its relation lens · right-click for more"
              className={`cursor-pointer border-b border-[#F1F3F7] ${on ? 'bg-[#EFF5FA]' : 'hover:bg-[#F8FAFC]'}`}>
              <td className="!py-1.5 pl-3 pr-2">
                <span className="flex min-w-0 items-center gap-2">
                  {r.sev && <span aria-hidden className="h-2 w-2 shrink-0 rounded-full" style={{ background: SEV[sevOf(r.sev)].c }} />}
                  <span className="min-w-0">
                    <Link href={r.href} onClick={(e) => e.stopPropagation()} className="block truncate font-medium text-[#0F172A] hover:text-[#005B96] hover:underline" title={r.title}>{r.title}</Link>
                    {r.subtitle && <span className="block truncate text-[10.5px] text-[#94A3B8]">{r.subtitle}</span>}
                  </span>
                </span>
              </td>
              {columns.map((c) => <td key={c.key} className="truncate px-2 !py-1.5 capitalize text-[#334155]" title={r.cells?.[c.key]}>{c.key === 'sev' && r.cells?.sev ? <span className="font-semibold" style={{ color: SEV[sevOf(r.cells.sev)].ink }}>{r.cells.sev}</span> : r.cells?.[c.key] || <span className="text-[#CBD5E1]">—</span>}</td>)}
              <td className="px-2 !py-1.5"><RelationChips relations={r.relations} onOpen={onRelation} /></td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
