'use client';

/*
 * LifecyclePanel — asset-detail "Lifecycle" tab, restyled to the mint-teal
 * mock (asset-record-mocks/Lifecycle.html: stepper + current-state summary +
 * transition history card).
 *
 * PRESENTATION ONLY. Same props, same data sources, same capabilities (state
 * rail, lifecycle fields, "Transition state" action, the honest "not
 * journalled" note, and every GuideMarker) as the previous version — only the
 * render changed. Nothing is fetched or mutated here; the parent passes
 * `asset` and an optional `onTransition` callback exactly as before.
 *
 * The mock's stepper shows 5 illustrative stages; the real LIFECYCLE_ORDER
 * has 7 (it's kept verbatim from the prior panel), so the stepper below is
 * driven by the real constant, not the mock's literal labels. The mock also
 * shows a fabricated transition log — there is no backend journal for that,
 * so the "Transition history" card carries the same honest note the prior
 * panel had, instead of invented rows.
 */

import React, { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { GitBranch, Check } from 'lucide-react';
import { entityExtrasApi } from '@/lib/api';
import { ListBar, ListEmpty, SortBtn, useListSearch } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { LIFECYCLE_EVENTS } from '@/lib/interactive/pageLists';
import { actorOf, categoryOfField, fieldLabel, fieldsOf, fmtDate, fmtTime, fmtValue, sourceMeta, sourceOf, withUtc, type ChangeEntry } from '../_components/change-history/model';
import { GuideMarker, useGuide } from '@/components/guide';

/* eslint-disable @typescript-eslint/no-explicit-any */

// Lifecycle progression — kept identical to the prior panel so state ordering,
// "done" shading and the highlighted current step are unchanged.
const LIFECYCLE_ORDER = ['planned', 'procured', 'deployed', 'active', 'maintenance', 'decommissioned', 'disposed'];

/* ── mint-teal tokens, matching Lifecycle.html exactly ── */
const AC = '#005B96';
const AC_STRONG = '#014A81';
const AC_SOFT = '#EFF5FA';
const AMBER_BG = '#FBF2DF';
const AMBER_CHIP = '#9A6410';
const INK = '#0F1F2B';
const SEC = '#3A4653';
const MUTED = '#8A95A1';
const FAINT = '#AEB8C2';
const BORDER = '#E8ECEE';

const CARD = 'bg-white border border-[#E8ECEE] rounded-[15px] shadow-[0_1px_2px_rgba(16,24,40,.04)]';
const CH = 'flex items-center gap-2.5 px-4 py-[13px] border-b border-[#F0F3F5]';

function fmt(d?: string | null): string | null {
  if (!d) return null;
  const dt = new Date(d);
  if (Number.isNaN(dt.getTime())) return null;
  return dt.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
}

// Label-over-value tile, matching the mock's `.stat-tile`. Empty values
// render as an italic "Not set" in the faint tone — never fabricated.
function StatTile({ label, value, chip }: { label: React.ReactNode; value?: React.ReactNode; chip?: React.ReactNode }) {
  const empty = value == null || value === '';
  return (
    <div className="bg-[#F7F9FA] rounded-[11px] px-[13px] py-[11px] min-w-0">
      <span className="block text-[10.5px] mb-[3px]" style={{ color: MUTED }}>{label}</span>
      <b
        className="block text-[13px] truncate"
        style={empty ? { color: FAINT, fontWeight: 500, fontStyle: 'italic' } : { color: INK, fontWeight: 600 }}
      >
        {empty ? 'Not set' : value}
        {!empty && chip}
      </b>
    </div>
  );
}

export default function LifecyclePanel({ asset, onTransition }: { asset: any; onTransition?: () => void }) {
  const { enabled: guideEnabled } = useGuide();
  const current = (asset.lifecycle_state || asset.status || '').toLowerCase();
  const idx = LIFECYCLE_ORDER.indexOf(current);
  const n = LIFECYCLE_ORDER.length;
  const pct = (i: number) => ((i + 0.5) / n) * 100;

  const decommissioned = fmt(asset.decommissioned_at);
  const eol = fmt(asset.eol_date);
  const eolPastDue = !!(asset.eol_date && new Date(asset.eol_date).getTime() < Date.now());
  const replacedBy = asset.replacement_asset_name ?? (asset.replacement_asset_id ? `#${asset.replacement_asset_id}` : null);
  const currentLabel = current ? current.charAt(0).toUpperCase() + current.slice(1) : null;

  // Transition history = the lifecycle-category rows of this asset's change journal (same query as the History tab),
  // one row per changed field. Search + filters live in the URL (?c.lifecycle.*).
  const journal = useQuery({
    queryKey: ['entity-history', 'asset', asset?.id],
    queryFn: async () => withUtc((await entityExtrasApi.history('asset', asset.id)).data as ChangeEntry[]),
    enabled: !!asset?.id,
  });
  const events = useMemo(() => (journal.data ?? []).flatMap((e) => fieldsOf(e).filter((f) => categoryOfField(f) === 'lifecycle').map((f) => ({
    id: `${e.id}:${f.section ?? ''}:${f.field}`, at: e.created_at, when: `${fmtDate(e.created_at)} ${fmtTime(e.created_at)}`, field: fieldLabel(f),
    from: fmtValue(f.old, f.old_label), to: fmtValue(f.new, f.new_label), actor: actorOf(e), source: sourceMeta(sourceOf(e)).label,
  }))), [journal.data]);
  const L = useListSearch(LIFECYCLE_EVENTS, events);

  return (
    <div className="text-[13.5px] leading-[1.5]" style={{ fontFamily: 'var(--font-poppins), Poppins, system-ui, sans-serif', color: INK }}>

      {/* ===== LIFECYCLE STEPPER ===== */}
      <div className={CARD + ' mb-3.5'}>
        <div className={CH}>
          <GitBranch className="h-[18px] w-[18px] shrink-0" strokeWidth={1.7} style={{ color: AC_STRONG }} />
          <div className="flex-1 min-w-0">
            <h4 className="text-[13.5px] font-semibold flex items-center gap-1.5">
              Lifecycle state <GuideMarker id="asset.lifecycleWhy" n={1} />
            </h4>
            <span className="block text-[11px] mt-px" style={{ color: MUTED }}>
              Where this asset sits in its life, and how it got there.
            </span>
          </div>
          {onTransition && (
            <div className="flex items-center gap-2 shrink-0">
              <button
                onClick={onTransition}
                className="h-[34px] px-3.5 rounded-[10px] text-[12px] font-semibold whitespace-nowrap border"
                style={{ background: AC, borderColor: AC, color: '#fff' }}
              >
                Transition state
              </button>
              <GuideMarker id="asset.lifecycleTransition" n={2} />
            </div>
          )}
        </div>

        <div className="px-5 pt-[22px] pb-2">
          {guideEnabled && (
            <div className="flex items-center gap-1.5 mb-1.5">
              <GuideMarker id="asset.lifecycleStates" n={3} />
            </div>
          )}
          <div className="relative grid" style={{ gridTemplateColumns: `repeat(${n},1fr)` }}>
            <div
              className="absolute h-[2px] top-[14px]"
              style={{ left: `${pct(0)}%`, width: `${Math.max(0, (idx >= 0 ? pct(idx) : pct(0)) - pct(0))}%`, background: AC }}
            />
            <div
              className="absolute h-[2px] top-[14px]"
              style={{ left: `${idx >= 0 ? pct(idx) : pct(0)}%`, right: `${100 - pct(n - 1)}%`, background: BORDER }}
            />
            {LIFECYCLE_ORDER.map((s, i) => {
              const done = idx >= 0 && i < idx;
              const isNow = idx >= 0 && i === idx;
              return (
                <div key={s} className="relative z-10 text-center">
                  {done ? (
                    <span
                      className="w-7 h-7 rounded-full grid place-items-center mx-auto border-[3px] border-white"
                      style={{ background: AC, boxShadow: `0 0 0 1px ${BORDER}` }}
                    >
                      <Check className="w-[13px] h-[13px]" strokeWidth={2.8} style={{ color: '#fff' }} />
                    </span>
                  ) : isNow ? (
                    <span
                      className="w-8 h-8 rounded-full grid place-items-center mx-auto border-[3px] -mt-0.5"
                      style={{ background: '#fff', borderColor: AC, boxShadow: '0 2px 8px rgba(23,184,152,.32)' }}
                    >
                      <span className="w-[10px] h-[10px] rounded-full block" style={{ background: AC }} />
                    </span>
                  ) : (
                    <span className="w-7 h-7 rounded-full block mx-auto border-2" style={{ background: '#fff', borderColor: BORDER }} />
                  )}
                  <div
                    className="mt-2 capitalize"
                    style={isNow ? { fontSize: 11.5, fontWeight: 700, color: AC_STRONG } : done ? { fontSize: 11, fontWeight: 600, color: SEC } : { fontSize: 11, color: FAINT }}
                  >
                    {s}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* ===== CURRENT STATE SUMMARY ===== */}
      <div className={CARD + ' mb-3.5'}>
        <div className={CH}>
          <span className="w-[7px] h-[7px] rounded-[2px] shrink-0" style={{ background: AC_STRONG }} />
          <h4 className="text-[12.5px] font-semibold flex-1">Current state</h4>
        </div>
        <div className="px-[18px] pt-[14px] pb-4">
          <div className="flex items-center gap-3 rounded-[11px] px-4 py-3 mb-3" style={{ background: AC_SOFT }}>
            <span className="w-[10px] h-[10px] rounded-full shrink-0" style={{ background: AC_STRONG }} />
            {currentLabel ? (
              <div className="text-[18px] font-bold" style={{ color: AC_STRONG }}>{currentLabel}</div>
            ) : (
              <div className="text-[14px] font-medium italic" style={{ color: FAINT }}>Not set</div>
            )}
          </div>
          <div className="grid gap-2.5" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(140px,1fr))' }}>
            <StatTile label="Environment" value={asset.environment} />
            <StatTile
              label={<span className="inline-flex items-center gap-1.5">End of life <GuideMarker id="asset.lifecycleEol" n={4} /></span>}
              value={eol}
              chip={eol && eolPastDue ? (
                <span
                  className="ml-1.5 align-[1px] inline-block px-[6px] py-[1px] rounded-[6px] font-semibold"
                  style={{ fontSize: 9, background: AMBER_BG, color: AMBER_CHIP }}
                >
                  Past due
                </span>
              ) : null}
            />
            <StatTile label="Decommissioned at" value={decommissioned} />
            <StatTile label="Retirement reason" value={asset.retirement_reason} />
            <StatTile label="Replaced by" value={replacedBy} />
          </div>
        </div>
      </div>

      {/* ===== TRANSITION HISTORY =====
          The mock shows a fabricated timeline; there is no backend journal
          for lifecycle transitions (the transition endpoint writes no history
          row), so this card carries that fact plainly instead of invented
          rows — same honest note the prior panel had. */}
      <div className={CARD}>
        <div className={CH}>
          <span className="w-[7px] h-[7px] rounded-[2px] shrink-0" style={{ background: AC_STRONG }} />
          <h4 className="text-[12.5px] font-semibold flex-1">Transition history</h4>
        </div>
        <div className="px-5 py-4">
          <p className="m-0 mb-2 text-[11px]" style={{ color: MUTED }}>Lifecycle changes taken from this asset&apos;s change journal: state, status, decommissioning, retirement reason, replacement and discovery state.</p>
          {events.length > 0 && <ListBar def={LIFECYCLE_EVENTS} list={L} className="mb-2" />}
          {journal.isLoading
            ? <div className="text-[12px] text-slate-500">Loading the change journal…</div>
            : journal.isError
              ? <div className="text-[12px]" style={{ color: '#B23A3A' }}>Could not load the change journal.</div>
              : <>
                {events.length === 0 && <div className="text-[12px] text-slate-500">No lifecycle transitions recorded yet.</div>}
                <ListEmpty def={LIFECYCLE_EVENTS} list={L} />
              </>}
          {L.rows.length > 0 && (
            <div ref={L.box} className="overflow-x-auto">
              <table className="w-full border-separate border-spacing-0 text-[12px]">
                <thead>
                  <tr className="text-left text-[9.5px] font-bold uppercase tracking-[0.05em]" style={{ color: MUTED }}>
                    {([['when', 'When'], ['field', 'What changed'], ['from', 'From'], ['to', 'To'], ['actor', 'By']] as const).map(([k, h]) => (
                      <th key={k} className="border-b border-[#F0F3F5] py-[7px] pr-3"><SortBtn list={L} k={k}>{h}</SortBtn></th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {L.rows.map((e: any) => (
                    <tr key={e.id} data-lifecycle-event>
                      <td className="whitespace-nowrap border-b border-[#F0F3F5] py-[8px] pr-3" style={{ color: SEC }}>{e.when}</td>
                      <td className="border-b border-[#F0F3F5] py-[8px] pr-3 font-semibold"><Mark text={e.field} q={L.q} /></td>
                      <td className="border-b border-[#F0F3F5] py-[8px] pr-3" style={{ color: MUTED }}><Mark text={e.from} q={L.q} /></td>
                      <td className="border-b border-[#F0F3F5] py-[8px] pr-3"><Mark text={e.to} q={L.q} /></td>
                      <td className="border-b border-[#F0F3F5] py-[8px] pr-3" style={{ color: SEC }}><Mark text={e.actor} q={L.q} /> <span style={{ color: FAINT }}>· {e.source}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      {guideEnabled && (
        <div className="mt-2">
          <GuideMarker id="asset.lifecycleReplacement" n={5} />
        </div>
      )}
    </div>
  );
}
