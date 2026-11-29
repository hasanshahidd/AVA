'use client';

/*
 * Inventory → Asset history (/assets?tab=history): estate-wide change journal,
 * three views:
 *   Dashboard (default) — KPIs, daily volume, categories, sources, most-changed
 *            assets / fields and recent security changes (AssetHistoryDashboard).
 *   Assets   — every asset with what changed on it (changes, fields, category mix,
 *            sources, last change); picking one opens its field-by-field history
 *            in place (AssetChangesOverview).
 *   Activity — KPI strip, filters and a day-grouped feed; each item names its
 *            asset and uses the same ChangeEntryCard as the per-asset history.
 */

import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { entityExtrasApi } from '@/lib/api';
import AssetChangesOverview from './AssetChangesOverview';
import AssetHistoryDashboard from './AssetHistoryDashboard';
import { FilterChips } from '@/components/interactive';
import { useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { useUrlState } from '@/lib/interactive/nav';
import { applyChangeFilters } from '@/lib/interactive/entities/assetChanges';
import {
  CategoryTabs, EmptyCard, FilterBar, KpiStrip, StateMessage, Timeline, csvOf, download, pickCategory,
} from '../[id]/_components/change-history/ChangeHistory';
import {
  NO_FILTERS, SEC, withUtc, type ChangeEntry, type Filters, applyFilters, fmtDate, relTime, summarise,
} from '../[id]/_components/change-history/model';

const WINDOWS = [{ key: '7', label: '7 days' }, { key: '30', label: '30 days' }, { key: '90', label: '90 days' }];
const LIMIT = 300;          // Activity feed
const FIELDS_LIMIT = 1000;  // Dashboard and Assets views count every change, so they read the most the API returns
const FOCUS = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#19A8E6]';

export default function AssetHistoryFeed() {
  // ?f.* = filters handed over by a drill ("Open in register"): they open the Activity list, filtered, with removable chips.
  const uf = useUrlFilters('f');
  // Mode and window live in the URL (h.mode / h.days), so Back from an asset returns to the same list. A drill's
  // f.* filters still open the Activity list on their own window until the user picks another.
  const [days, setDays] = useUrlState<string>('h.days', ['7', '30', '90'].includes(uf.filters.days) ? uf.filters.days : '30', ['7', '30', '90']);
  const [mode, setMode] = useUrlState<'dashboard' | 'assets' | 'activity'>('h.mode', uf.active ? 'activity' : 'dashboard', ['dashboard', 'assets', 'activity']);
  const [assetCategory, setAssetCategory] = useState<string | undefined>();   // set by a dashboard category click
  const limit = mode === 'activity' && !uf.active ? LIMIT : FIELDS_LIMIT;   // a drilled list reads what the dashboard counted
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const patch = (p: Partial<Filters>) => setFilters((f) => ({ ...f, ...p }));

  const q = useQuery({
    queryKey: ['asset-change-log', Number(days), limit],
    queryFn: async () => withUtc((await entityExtrasApi.assetChangeLog(Number(days), limit)).data as ChangeEntry[]),
  });
  const items = useMemo(() => q.data ?? [], [q.data]);
  const summary = useMemo(() => summarise(items), [items]);
  // Arriving with register filters (?f.*, e.g. "Open in register" from a drawer): the chips are the whole filter, so the
  // per-category tab must not narrow the list any further (it used to show only the first category's changes).
  const view = useMemo(() => ({ ...filters, category: uf.active ? 'all' : pickCategory(summary, filters.category) }), [filters, summary, uf.active]);
  const shown = useMemo(() => applyChangeFilters(applyFilters(items, view), uf.filters), [items, view, uf.filters]);

  const switcher = (
    <div className="segwrap" role="group" aria-label="History view">
      {([['dashboard', 'Dashboard'], ['assets', 'Assets'], ['activity', 'Activity']] as const).map(([k, l]) => (
        <button key={k} type="button" aria-pressed={mode === k} onClick={() => { setMode(k); if (k === 'assets') setAssetCategory(undefined); }}
          className={`${mode === k ? 'seg on' : 'seg'} ${FOCUS}`} style={{ height: 28, padding: '0 12px', fontSize: 12.5 }}>{l}</button>
      ))}
    </div>
  );
  const period = { label: 'Period', value: days, options: WINDOWS, onChange: setDays };

  if (mode === 'dashboard') {
    return (
      <div className="inv2 space-y-2.5" style={{ color: SEC }}>
        <div className="flex flex-wrap items-center gap-2">
          {switcher}
          <div className="segwrap" role="group" aria-label={period.label}>
            {WINDOWS.map((o) => (
              <button key={o.key} type="button" aria-pressed={days === o.key} onClick={() => setDays(o.key)}
                className={`${days === o.key ? 'seg on' : 'seg'} ${FOCUS}`} style={{ height: 28, padding: '0 11px', fontSize: 12 }}>{o.label}</button>
            ))}
          </div>
        </div>
        {q.isLoading ? <StateMessage>Loading asset history…</StateMessage>
          : q.isError ? <StateMessage tone="error">Could not load asset history. Refresh the page to try again.</StateMessage>
            : !items.length ? (
              <EmptyCard title={`No asset changes in the last ${days} days`}>
                Edits, scans, network discovery, connector syncs, agent reports and imports that change an asset appear here. Try a longer period.
              </EmptyCard>
            ) : <AssetHistoryDashboard items={items} days={Number(days)} capped={items.length >= FIELDS_LIMIT}
              onCategory={(c) => { setAssetCategory(c); setMode('assets'); }} />}
      </div>
    );
  }

  if (mode === 'assets') {
    return (
      <div className="inv2 space-y-2.5" style={{ color: SEC }}>
        <div className="flex flex-wrap items-center gap-2">
          {switcher}
          <div className="segwrap" role="group" aria-label={period.label}>
            {WINDOWS.map((o) => (
              <button key={o.key} type="button" aria-pressed={days === o.key} onClick={() => setDays(o.key)}
                className={`${days === o.key ? 'seg on' : 'seg'} ${FOCUS}`} style={{ height: 28, padding: '0 11px', fontSize: 12 }}>{o.label}</button>
            ))}
          </div>
        </div>
        {q.isLoading ? <StateMessage>Loading asset history…</StateMessage>
          : q.isError ? <StateMessage tone="error">Could not load asset history. Refresh the page to try again.</StateMessage>
            : <AssetChangesOverview key={assetCategory ?? 'all'} items={items} initialCategory={assetCategory}
              periodLabel={`Last ${days} days`} />}
      </div>
    );
  }

  let body;
  if (q.isLoading) body = <StateMessage>Loading asset history…</StateMessage>;
  else if (q.isError) body = <StateMessage tone="error">Could not load asset history. Refresh the page to try again.</StateMessage>;
  else if (!items.length) {
    body = (
      <EmptyCard title={`No asset changes in the last ${days} days`}>
        Edits, scans, network discovery, connector syncs, agent reports and imports that change an asset appear here. Try a longer period.
      </EmptyCard>
    );
  } else {
    body = shown.length
      ? <Timeline items={shown} preview={3} showAsset />
      : <StateMessage>No changes match these filters.</StateMessage>;
  }

  return (
    <div className="inv2 space-y-2.5" style={{ color: SEC }}>
      {switcher}
      <KpiStrip items={[
        { label: 'Changes', value: summary.entries, sub: items.length >= limit ? `Latest ${limit} shown` : `Last ${days} days` },
        { label: 'Assets changed', value: summary.assets },
        { label: 'Fields changed', value: summary.fieldChanges, sub: `${summary.bySource.length} source${summary.bySource.length === 1 ? '' : 's'}` },
        { label: 'Last change', value: relTime(summary.last), sub: summary.last ? fmtDate(summary.last) : undefined },
      ]} />
      {!uf.active && <CategoryTabs summary={summary} value={view.category} onChange={(c) => patch({ category: c })} />}
      <FilterBar filters={view} patch={patch} summary={summary} showActor={false}
        placeholder="Search asset, field or value"
        period={period}
        shown={shown.length} total={items.length}
        onExport={() => download(`asset-history-${days}d.csv`, csvOf(shown, true))} />
      {uf.active && (
        <FilterChips entity="assetChanges" filters={uf.filters} onRemove={(k) => uf.set(k, null)} onClear={() => uf.clear()}>
          <b data-register-total={q.isLoading ? undefined : shown.length}>{shown.length.toLocaleString()}</b> changes
        </FilterChips>
      )}
      {body}
    </div>
  );
}
