'use client';

/**
 * <PeekCard> — the hover preview of a drill target: exact count, the top records and a mini breakdown,
 * without clicking. Shown by <Drill> after ~400 ms (through useOverlays().showPeek). pointer-events:none,
 * so it never steals the hover it describes.
 */
import { useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQuery } from '@tanstack/react-query';
import { encodeTarget, type DrillTarget } from '@/lib/interactive/filters';
import { getEntity, titleFor } from '@/lib/interactive/entities';
import { nfmt } from '@/lib/interactive/tokens';
import { FONT } from './styles';

export const PEEK_ROWS = 5;

export function PeekCard({ x, y, target, count, hint }: { x: number; y: number; target: DrillTarget; count?: number | null; hint?: string }) {
  const entity = getEntity(target.entity);
  const key = encodeTarget({ entity: target.entity, filters: target.filters });
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ left: x + 14, top: y + 16 });

  const rows = useQuery({
    queryKey: ['idash', 'peek-rows', key],
    queryFn: () => entity!.fetch(target.filters, { skip: 0, limit: PEEK_ROWS, sort: entity!.defaultSort }),
    enabled: !!entity?.implemented && count !== 0, staleTime: 60_000, retry: false,
  });
  // first group-by that the target does not already pin to one value
  const by = entity?.groupBys.find((g) => !((g.facet ?? g.key) in target.filters));
  const groups = useQuery({
    queryKey: ['idash', 'peek-groups', key, by?.key],
    queryFn: () => entity!.groups!(target.filters, by!.key),
    enabled: !!entity?.implemented && !!entity.groups && !!by && count !== 0, staleTime: 60_000, retry: false,
  });

  useLayoutEffect(() => {
    const r = ref.current?.getBoundingClientRect();
    if (!r) return;
    const left = x + 14 + r.width > window.innerWidth - 8 ? Math.max(8, x - r.width - 14) : x + 14;
    const top = y + 16 + r.height > window.innerHeight - 8 ? Math.max(8, y - r.height - 12) : y + 16;
    setPos({ left, top });
  }, [x, y, rows.data, groups.data]);

  if (!entity) return null;
  const total = rows.data?.total ?? count ?? null;
  const first = entity.columns[0];
  const second = entity.columns[1];
  const gs = (groups.data ?? []).slice(0, 4);
  const gMax = Math.max(1, ...gs.map((g) => g.count));

  return createPortal(
    <div ref={ref} role="tooltip" data-idash-peek
      className="pointer-events-none fixed z-[85] w-[300px] rounded-[12px] border border-[#E2E5EC] bg-white p-3 text-[12px] text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]"
      style={{ ...pos, fontFamily: FONT }}>
      <div className="flex items-baseline gap-2">
        <b className="text-[18px] font-semibold leading-none tabular-nums" data-peek-total>{total == null ? '…' : nfmt(total)}</b>
        <span className="min-w-0 flex-1 truncate text-[11.5px] text-[#475569]">{target.title ?? titleFor(entity, target.filters)}</span>
      </div>

      {count === 0 ? (
        <p className="m-0 mt-2 text-[11.5px] text-[#64748B]">No {entity.plural} here.</p>
      ) : rows.isLoading ? (
        <div className="mt-2.5 flex flex-col gap-1.5">{[88, 72, 80].map((w) => <span key={w} className="block h-[10px] animate-pulse rounded bg-[#EEF1F5]" style={{ width: `${w}%` }} />)}</div>
      ) : rows.isError ? (
        <p className="m-0 mt-2 text-[11.5px] text-[#B45309]">Preview unavailable — click to open the list.</p>
      ) : (
        <ul className="m-0 mt-2 flex list-none flex-col gap-[3px] p-0">
          {(rows.data?.rows ?? []).map((r) => (
            <li key={entity.rowKey(r)} className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate">{first?.text(r)}</span>
              {second && <span className="shrink-0 text-[10.5px] text-[#64748B]">{second.text(r)}</span>}
            </li>
          ))}
          {total != null && total > PEEK_ROWS && <li className="text-[10.5px] text-[#94A3B8]">+ {nfmt(total - Math.min(PEEK_ROWS, rows.data?.rows.length ?? 0))} more</li>}
        </ul>
      )}

      {by && gs.length > 1 && (
        <div className="mt-2.5 border-t border-[#F1F3F7] pt-2">
          <p className="m-0 mb-1 text-[10px] font-semibold uppercase tracking-[.06em] text-[#64748B]">By {by.label.toLowerCase()}</p>
          {gs.map((g) => (
            <div key={g.key} className="flex items-center gap-2 py-[1px] text-[11px]">
              <span className="w-[104px] shrink-0 truncate text-[#334155]">{g.label}</span>
              <span className="relative block h-[5px] flex-1 rounded bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 block rounded bg-[#005B96]" style={{ width: `${(g.count / gMax) * 100}%`, minWidth: 2 }} /></span>
              <b className="w-[38px] shrink-0 text-right font-semibold tabular-nums">{nfmt(g.count)}</b>
            </div>
          ))}
        </div>
      )}

      <p className="m-0 mt-2.5 border-t border-[#F1F3F7] pt-2 text-[10.5px] leading-[1.45] text-[#64748B]">
        {hint ?? <><b className="font-semibold text-[#334155]">Click</b> to open the list · <b className="font-semibold text-[#334155]">Ctrl+click</b> filters the page · <b className="font-semibold text-[#334155]">Right-click</b> for more</>}
      </p>
    </div>,
    document.body,
  );
}
