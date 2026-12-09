'use client';

/**
 * The register table without a scroll box of its own (owner 2026-12-07): the whole page scrolls, the column header
 * stays stuck to the top, and a wide table scrolls sideways with a bar stuck to the bottom of the screen.
 * A sticky header cannot live inside a sideways-scrolling box, so the header is drawn twice: once in the table
 * (hidden, it keeps the column widths) and once in a sticky strip above it, sized to the measured columns and moved
 * with the table's sideways scroll.
 */
import { useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';

export function StickyTable({ head, children, tableStyle }: { head: ReactNode; children: ReactNode; tableStyle: CSSProperties }) {
  const strip = useRef<HTMLDivElement>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  const table = useRef<HTMLTableElement>(null);
  const [m, setM] = useState({ cols: [] as number[], width: 0, view: 0, headH: 0, pad: 0 });

  useLayoutEffect(() => {
    const t = table.current;
    if (!t) return;
    const measure = () => {
      const cells = t.tHead?.rows[0]?.cells;
      // the app scales pages with CSS zoom: rects come back zoomed, widths are set unzoomed, so divide by the zoom
      const z = t.offsetWidth ? t.getBoundingClientRect().width / t.offsetWidth : 1;
      setM({
        cols: cells ? Array.from(cells).map((c) => c.getBoundingClientRect().width / z) : [],
        width: t.offsetWidth, view: wrap.current?.clientWidth ?? 0,
        headH: t.tHead?.offsetHeight ?? 0,
        // stick flush under the page's top bar: the page scroller's own top padding would leave a band rows show through
        pad: parseFloat(getComputedStyle(t.closest('main') ?? document.body).paddingTop) || 0,
      });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(t);
    if (wrap.current) ro.observe(wrap.current);
    // rows loading re-share the columns inside the same table width: watch every header cell, not only the table
    for (const c of Array.from(t.tHead?.rows[0]?.cells ?? [])) ro.observe(c);
    return () => ro.disconnect();
  }, []);

  const follow = (x: number, from: HTMLElement) => {
    for (const el of [strip.current, wrap.current, bar.current]) if (el && el !== from && el.scrollLeft !== x) el.scrollLeft = x;
  };
  const wide = m.width > m.view + 1;
  return (
    <div data-sticky-table>
      <div ref={strip} style={{ position: 'sticky', top: -m.pad, zIndex: 6, overflow: 'hidden' }}>
        <table style={{ ...tableStyle, width: m.width || '100%', tableLayout: 'fixed' }}>
          <colgroup>{m.cols.map((w, i) => <col key={i} style={{ width: w }} />)}</colgroup>
          <thead>{head}</thead>
        </table>
      </div>
      <div ref={wrap} onScroll={(e) => follow(e.currentTarget.scrollLeft, e.currentTarget)} style={{ overflowX: 'auto', scrollbarWidth: 'none' }}>
        <table ref={table} style={{ ...tableStyle, marginTop: -m.headH }}>
          <thead aria-hidden style={{ visibility: 'hidden' }}>{head}</thead>
          <tbody>{children}</tbody>
        </table>
      </div>
      {wide && (
        <div ref={bar} onScroll={(e) => follow(e.currentTarget.scrollLeft, e.currentTarget)} data-sticky-hbar
          style={{ position: 'sticky', bottom: -m.pad, zIndex: 6, overflowX: 'auto', overflowY: 'hidden', background: 'rgba(255,255,255,.92)' }}>
          <div style={{ width: m.width, height: 1 }} />
        </div>
      )}
    </div>
  );
}
