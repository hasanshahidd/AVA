'use client';

/*
 * One search for the whole asset: every telemetry card and the list tabs at once.
 * Results are grouped by where they were found; a group's count is the number of rows its own card
 * shows for the same text (both use filterList with the card's ListDef), and a click jumps to that
 * card / tab with its search pre-filled. Scalar specifications (CPU model, BIOS, OS build...) are found
 * in the collected sections and highlighted in place.
 *
 * URL: ?a.q=<text> (search) · a.open=1 (results open) · a.ov=<telemetry page> · a.card=<list jumped to>
 *
 * Where the user is wins: on a tab with its own list (Software, Vulnerabilities, Advisories, Notes, …) the text
 * also filters THAT list in place (its own URL search, c.<list>.q), Enter closes the results and shows the list,
 * and the results still offer the matches on other tabs. On Overview it searches everything, as before.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { ChevronRight } from 'lucide-react';
import { SmartSearch, EMPTY_SEARCH } from '@/components/interactive/SmartSearch';
import { Mark, matches } from '@/lib/interactive/mark';
import { filterList } from '@/lib/interactive/cardSearch';
import { useUrlFilters, updateUrl } from '@/lib/interactive/useUrlFilters';
import { entityExtrasApi } from '@/lib/api';
import { LISTS, telemetryRows, distinctFindings, jumpInAsset, type AssetList } from './_card-defs';
import { NO_FILTERS, CATEGORY_ORDER, applyFilters, categoriesOf, categoryMeta, withUtc, type ChangeEntry } from './_components/change-history/model';

/* eslint-disable @typescript-eslint/no-explicit-any */

type Item = { label: string; sub?: string; go: () => void };
type Group = { key: string; title: string; where: string; count: number; items: Item[]; all?: () => void };
const SHOW = 6;

/** Telemetry page that renders a collected section group (same mapping as _overview-design). */
const ovOf = (A: any, groupKey: string) => (!A?.server ? 'g:' + groupKey
  : ['hardware', 'network'].includes(groupKey) ? 'hardware'
  : ['security', 'accountsaccess', 'accounts'].includes(groupKey) ? 'security' : 'software');
const OV_LABEL: Record<string, string> = { hardware: 'Hardware telemetry', software: 'Software telemetry', security: 'Security telemetry' };

/** Every scalar value of the collected sections: { section, label, value, ov }. Lists with their own card are skipped (they are searched as lists). */
function specRows(A: any): { section: string; label: string; value: string; ov: string }[] {
  const out: { section: string; label: string; value: string; ov: string }[] = [];
  const listed = new Set(['services', 'network', 'local_users', 'users']);
  const push = (section: string, ov: string, it: any) => {
    const v = it?.value;
    if (v == null || v === '' || v === '—' || typeof v === 'object') return;
    out.push({ section, ov, label: String(it.label ?? ''), value: String(v) });
  };
  for (const g of A?.deep ?? []) {
    const ov = ovOf(A, g.key);
    for (const s of g.sections ?? []) {
      if (listed.has(s.key)) continue;
      for (const r of s.rows ?? []) if (Array.isArray(r)) out.push({ section: s.title, ov, label: '', value: r.filter((c: any) => c != null && typeof c !== 'object' && c !== '—').join(' · ') });
      for (const b of s.blocks ?? []) {
        if (b.items) for (const it of b.items) push(s.title, ov, it);
        for (const o of b.objects ?? []) for (const it of o) push(s.title, ov, it);
        if (b.type === 'table') for (const r of b.rows ?? []) out.push({ section: s.title, ov, label: b.label ?? '', value: (r as any[]).filter((c) => c != null && typeof c !== 'object' && c !== '—').join(' · ') });
      }
    }
  }
  return out;
}

/** The list of the tab the user is on: the first list bar of the page outside this search (none on Overview). */
function tabList(tab: string): { key: string; scope: string } | null {
  if (!tab || tab === 'overview' || typeof document === 'undefined') return null;
  const el = Array.from(document.querySelectorAll('main [data-list]')).find((e) => !e.closest('[data-asset-search]'));
  const key = el?.getAttribute('data-list');
  return key ? { key, scope: el!.getAttribute('data-list-scope') || 'the list on this tab' } : null;
}

export default function AssetSearch({ A, asset, advisories, software }: { A: any; asset: any; advisories?: any[]; software?: boolean }) {
  const a = useUrlFilters('a');
  const tab = useSearchParams()?.get('tab') ?? 'overview';
  const [here, setHere] = useState<{ key: string; scope: string } | null>(null);
  useEffect(() => {        // the tab's list mounts after the tab switch: look for it once it has rendered
    const t = window.setTimeout(() => setHere(tabList(tab)), 400);
    return () => window.clearTimeout(t);
  }, [tab]);
  const q = a.text('q');
  const open = a.text('open') === '1' && !!q.trim();
  const wrap = useRef<HTMLDivElement>(null);

  // a software asset has no hardware of its own: its search never offers the host's NICs, memory or disks
  const T = useMemo(() => { const t = telemetryRows(A); return software ? { ...t, nics: [], dimms: [], storage: [] } : t; }, [A, software]);
  const specs = useMemo(() => specRows(A), [A]);
  const findings = useMemo(() => distinctFindings(asset?.linked_vulnerabilities), [asset?.linked_vulnerabilities]);
  // the change journal is only fetched once the user searches (same query key as the History tab)
  const history = useQuery({
    queryKey: ['entity-history', 'asset', asset?.id],
    queryFn: async () => withUtc((await entityExtrasApi.history('asset', asset.id)).data as ChangeEntry[]),
    enabled: !!q.trim() && !!asset?.id, staleTime: 60_000,
  });

  const groups = useMemo<Group[]>(() => {
    if (!q.trim()) return [];
    const s = { ...EMPTY_SEARCH, q };
    const out: Group[] = [];
    const add = (def: AssetList, rows: any[]) => {
      const hit = filterList(def, rows, s);
      if (!hit.length) return;
      const go = () => jumpInAsset({ tab: def.tab, ov: def.ov, list: def.key, q });
      out.push({
        key: def.key, title: def.title, count: hit.length, all: go,
        where: def.ov ? `Overview › ${OV_LABEL[def.ov] ?? def.ov}` : `${def.title} tab`,
        items: hit.slice(0, SHOW).map((r) => ({ label: String(def.label(r) ?? ''), sub: def.sub?.(r) ? String(def.sub(r)) : undefined, go })),
      });
    };
    add(LISTS.packages, T.packages); add(LISTS.services, T.services); add(LISTS.nics, T.nics); add(LISTS.dimms, T.dimms);
    add(LISTS.storage, T.storage); add(LISTS.users, T.users);
    // specifications: one group per collected section
    const bySection = new Map<string, typeof specs>();
    for (const r of specs) if (matches(q, r.value, r.label)) bySection.set(r.section, [...(bySection.get(r.section) ?? []), r]);
    bySection.forEach((rows, section) => out.push({
      key: 'spec:' + section, title: section, count: rows.length, where: `Overview › ${OV_LABEL[rows[0].ov] ?? 'Telemetry'}`,
      items: rows.slice(0, SHOW).map((r) => ({ label: r.value, sub: r.label, go: () => { jumpInAsset({ tab: 'overview', ov: r.ov }); updateUrl((p) => { p.delete('a.card'); p.set('a.hl', String(Date.now() % 100000)); }, 'replace'); } })),
    }));
    add(LISTS.vulns, findings);
    add(LISTS.advisories, advisories ?? []);
    // History shows one change category at a time, so its matches are grouped the same way (same applyFilters as the tab)
    const items = history.data ?? [];
    for (const c of CATEGORY_ORDER) {
      // a software asset's own search skips host-hardware changes (an earlier release copied, then removed, them);
      // they stay listed on its History tab
      if (software && c === 'hardware') continue;
      if (!items.some((e) => categoriesOf(e).includes(c))) continue;
      const hit = applyFilters(items, { ...NO_FILTERS, query: q, category: c });
      if (!hit.length) continue;
      const go = () => { jumpInAsset({ tab: 'history', list: 'history', q }); updateUrl((p) => { p.set('c.history.category', c); p.set('c.history.mode', 'activity'); }, 'replace'); };
      out.push({ key: 'history:' + c, title: `Changes · ${categoryMeta(c).label}`, count: hit.length, where: 'History tab', all: go,
        items: hit.slice(0, SHOW).map((e) => ({ label: e.detail || e.action, sub: [e.actor_name, String(e.created_at ?? '').slice(0, 10)].filter(Boolean).join(' · '), go })) });
    }
    return out;
  }, [q, T, specs, findings, advisories, history.data, software]);
  const total = groups.reduce((n, g) => n + g.count, 0);

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!wrap.current?.contains(e.target as Node)) a.set('open', null, 'replace'); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') a.set('open', null, 'replace'); };
    window.addEventListener('mousedown', away);
    window.addEventListener('keydown', esc);
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc); };
  }, [open, a]);

  const pick = (go: () => void) => { go(); a.set('open', null, 'replace'); };
  const showHere = () => { a.set('open', null, 'replace'); if (here) document.querySelector(`[data-list="${here.key}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); };
  const scope = software ? 'this software: its settings, findings, advisories, history' : 'this asset: hardware, software and security telemetry, findings, advisories, history';

  return (
    <div ref={wrap} className="relative mb-2.5" data-asset-search data-list-scope={scope} role="search" aria-label={`Search ${scope}`}
      onFocus={() => { if (q.trim() && !open) a.set('open', '1', 'replace'); }}
      onKeyDown={(e) => { if (e.key === 'Enter' && here) { e.preventDefault(); showHere(); } }}>
      <SmartSearch value={{ ...EMPTY_SEARCH, q }} onChange={(n) => {
          const L = tabList(tab) ?? here;
          if (L && L.key !== here?.key) setHere(L);
          updateUrl((p) => {
            const v = n.q || '';
            if (v) p.set('a.q', v); else p.delete('a.q');
            if (v.trim()) p.set('a.open', '1'); else p.delete('a.open');
            if (L) { if (v) p.set(`c.${L.key}.q`, v); else p.delete(`c.${L.key}.q`); }   // filter the list on this tab, in place
          }, 'replace');
        }}
        placeholder={software ? 'Search this software: setting, database, user, CVE, change…' : 'Search this asset: package, service, IP, MAC, CPU, account, CVE, change…'}>
        {q.trim() && <span className="shrink-0 whitespace-nowrap text-[11.5px] tabular-nums text-[#64748B]" data-asset-search-total={total}><b className="font-semibold text-[#0F172A]">{total.toLocaleString()}</b> match{total === 1 ? '' : 'es'} in this asset</span>}
      </SmartSearch>
      {open && (
        <div data-asset-results role="listbox" aria-label={`Matches in this asset for ${q}`}
          className="absolute left-0 right-0 top-[calc(100%+6px)] z-[70] max-h-[min(62vh,560px)] overflow-y-auto rounded-[12px] border border-[#E2E5EC] bg-white p-2 text-[12px] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
          {here && (
            <div className="mb-1.5 flex items-center gap-2 rounded-[8px] border border-[#C9DCEA] bg-[#EFF5FA] px-2.5 py-1.5" data-asset-search-here={here.key}>
              <span className="min-w-0 text-[12px] text-[#014A81]">Filtering <b>{here.scope}</b> on this tab.</span>
              <button type="button" onClick={showHere} className="ml-auto shrink-0 cursor-pointer rounded-[7px] border border-[#005B96] bg-white px-2 py-[2px] text-[11.5px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">Show the list (Enter)</button>
            </div>
          )}
          {here && groups.length > 0 && <div className="px-2 pb-1 text-[10.5px] font-semibold uppercase tracking-[.04em] text-[#94A3B8]">Also in other parts of this asset</div>}
          {!groups.length && (
            <div className="px-2 py-5 text-center text-[#64748B]">
              {history.isFetching ? 'Searching…' : <>Nothing on this asset matches “{q}”. <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] hover:underline" onClick={() => a.patch({ q: null, open: null }, 'replace')}>Clear search</button></>}
            </div>
          )}
          {groups.length > 0 && (
            <div className="mb-1.5 flex flex-wrap gap-1.5 px-1">
              {groups.map((g) => (
                <button key={g.key} type="button" onClick={() => document.getElementById('as-g-' + g.key)?.scrollIntoView({ block: 'nearest' })}
                  className="cursor-pointer rounded-full border border-[#C9DCEA] bg-[#EFF5FA] px-2 py-[2px] text-[11.5px] font-medium text-[#014A81] hover:border-[#005B96]">{g.title} <b className="tabular-nums">{g.count}</b></button>
              ))}
            </div>
          )}
          {groups.map((g) => (
            <section key={g.key} id={'as-g-' + g.key} data-asset-hit-group={g.key} data-count={g.count} className="mb-1">
              <div className="flex items-baseline gap-2 px-2 pb-0.5 pt-1.5">
                <h5 className="m-0 text-[11px] font-bold uppercase tracking-[0.04em] text-[#3a4653]">{g.title} · <span className="tabular-nums">{g.count}</span></h5>
                <span className="text-[10.5px] text-[#94A3B8]">{g.where}</span>
                {g.all && <button type="button" onClick={() => pick(g.all!)} className="ml-auto inline-flex cursor-pointer items-center gap-0.5 border-0 bg-transparent p-0 text-[11.5px] font-semibold text-[#005B96] hover:underline" data-asset-hit-all>Show all {g.count} in {g.title}<ChevronRight size={12} /></button>}
              </div>
              {g.items.map((it, i) => (
                <button key={i} type="button" role="option" aria-selected={false} onClick={() => pick(it.go)}
                  className="flex w-full cursor-pointer items-baseline gap-2 rounded-[7px] border-0 bg-transparent px-2 py-[5px] text-left hover:bg-[#F2F6FA] outline-none focus-visible:bg-[#EAF2F8]">
                  <span className="min-w-0 truncate font-medium text-[#0F172A]"><Mark text={it.label} q={q} /></span>
                  {it.sub && <span className="min-w-0 shrink truncate text-[11px] text-[#64748B]"><Mark text={it.sub} q={q} /></span>}
                </button>
              ))}
              {g.count > g.items.length && <div className="px-2 pb-1 text-[10.5px] text-[#94A3B8]">+ {g.count - g.items.length} more{g.all ? '' : ' on that page'}</div>}
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
