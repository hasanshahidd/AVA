'use client';

import { useEffect, useRef, type CSSProperties, type ReactNode } from 'react';

/** One-window region: stretches from where it starts to the bottom of the app shell's <main> and scrolls
    INSIDE itself, so the page never scrolls as a whole. Drop it around a page body (or the part under a
    fixed header). Measures what the height really takes on screen and corrects once, so it survives CSS
    zoom on itself or an ancestor. position:relative makes it the containing block, so absolutely-positioned
    content inside (floating filter chips) scrolls with the region instead of stretching <main>. */
export function OneWindow({ children, className = '', style }: { children: ReactNode; className?: string; style?: CSSProperties }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current, main = el?.closest('main');
    if (!el || !main) return;
    const fit = () => {
      const bottom = main.getBoundingClientRect().bottom - parseFloat(getComputedStyle(main).paddingBottom);
      const want = bottom - (el.getBoundingClientRect().top + main.scrollTop);
      if (want < 120) return; // shell not laid out yet (or absurdly short): leave the natural height
      el.style.height = `${want}px`;
      const got = el.getBoundingClientRect().height;
      if (got > 0 && Math.abs(got - want) > 1) el.style.height = `${(want * want) / got}px`;
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(main);
    if (el.parentElement) ro.observe(el.parentElement); // something above grew (chips, a sub-tab row)
    window.addEventListener('resize', fit);
    // something mounted ABOVE this region later (the module search bar after its count loads) moves its top without
    // resizing main or the parent: refit on DOM changes in main, once per frame (was 22px over on CIS / History)
    let raf = 0;
    const mo = new MutationObserver(() => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; fit(); }); });
    mo.observe(main, { childList: true, subtree: true });
    return () => { ro.disconnect(); mo.disconnect(); if (raf) cancelAnimationFrame(raf); window.removeEventListener('resize', fit); };
  });
  return (
    <div ref={ref} data-one-window className={`scrollbar-thin ${className}`} style={{ position: 'relative', minHeight: 0, overflowY: 'auto', overflowX: 'hidden', ...style }}>
      {children}
    </div>
  );
}
