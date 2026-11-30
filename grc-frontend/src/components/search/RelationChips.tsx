'use client';

/**
 * The relations of a search result as counts you can click ("58 findings · 3 advisories").
 * A click opens the Drill Drawer when the backend sent a drawer target whose total equals the count
 * (and the kit entity is implemented); otherwise it opens the same set in Explore. Either way the
 * number on the chip is the total of what opens.
 */
import { useRef } from 'react';
import { useRouter } from 'next/navigation';
import { PEEK_DELAY_MS, getEntity, useDrill, useOverlays, type DrillTarget, type EntityKey } from '@/components/interactive';
import { exploreHref, type Relation } from '@/lib/interactive/search-api';

export function useOpenRelation(after?: () => void) {
  const drill = useDrill();
  const router = useRouter();
  return (r: Relation) => {
    after?.();
    const t = drawerTarget(r);
    if (t) drill.open(t);
    else router.push(exploreHref(r.q));
  };
}

/** Packages and services are answered by the search engine itself: the drawer runs the chip's own query, so its total is the chip's count. */
const BY_QUERY: Record<string, EntityKey> = { packages: 'packages', services: 'services' };
function drawerTarget(r: Relation): DrillTarget | null {
  if (!r.count) return null;
  if (BY_QUERY[r.rel]) return { entity: BY_QUERY[r.rel], filters: { query: r.q }, title: r.drill?.title ?? r.label.replace(/^./, (c) => c.toUpperCase()) };
  return r.drill && getEntity(r.drill.entity)?.implemented ? r.drill : null;
}
export const relationOpensDrawer = (r: Relation) => !!drawerTarget(r);
export const relationTarget = drawerTarget;

export function RelationChips({ relations, focused = -1, onOpen, showZero = false, className = '' }: {
  relations: Relation[]; focused?: number; onOpen: (r: Relation) => void; showZero?: boolean; className?: string;
}) {
  const shown = relations.filter((r) => showZero || r.count > 0);
  const overlays = useOverlays();
  const timer = useRef<number | null>(null);
  const stopPeek = () => { if (timer.current) window.clearTimeout(timer.current); timer.current = null; overlays.hidePeek(); };
  const startPeek = (r: Relation, x: number, y: number) => {
    const t = drawerTarget(r);
    if (!t) return;
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => overlays.showPeek(x, y, t, r.count), PEEK_DELAY_MS);
  };
  if (!shown.length) return null;
  return (
    <span className={`inline-flex min-w-0 flex-wrap items-center gap-1 ${className}`}>
      {shown.map((r, i) => (
        <button
          key={r.rel} type="button" disabled={!r.count} tabIndex={-1}
          data-relation={r.rel} data-relation-count={r.count} data-relation-drawer={relationOpensDrawer(r) ? '1' : '0'}
          onClick={(e) => { e.stopPropagation(); e.preventDefault(); stopPeek(); onOpen(r); }}
          onMouseEnter={(e) => startPeek(r, e.clientX, e.clientY)} onMouseLeave={stopPeek}
          aria-label={`${r.count.toLocaleString()} ${r.label}${r.note ? `, ${r.note}` : ''}. Open ${relationOpensDrawer(r) ? 'as a drill-down' : 'in Explore'}.`}
          title={`${r.count.toLocaleString()} ${r.label} — click to open ${relationOpensDrawer(r) ? 'the drill-down' : 'in Explore'}`}
          className={`inline-flex h-[20px] shrink-0 cursor-pointer items-center gap-1 rounded-full border px-2 text-[11px] leading-none text-[#334155] disabled:cursor-default disabled:opacity-50 ${
            i === focused ? 'border-[#005B96] bg-[#EFF5FA] outline outline-2 outline-offset-1 outline-[#005B96]' : 'border-[#E2E5EC] bg-white hover:border-[#005B96] hover:bg-[#EFF5FA]'}`}
        >
          <b className="font-semibold tabular-nums text-[#0F172A]">{r.count.toLocaleString()}</b>{r.label}
          {r.note && <span className="text-[#64748B]">· {r.note}</span>}
        </button>
      ))}
    </span>
  );
}
