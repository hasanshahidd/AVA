"use client";

/**
 * Back to a dashboard lands where the user was, not at the top. Before a drill link
 * (any in-app link) inside `root` is followed, the scroll offset of the page's scroll
 * container (the dashboard layout's <main>) is saved in sessionStorage under the
 * dashboard URL; when the dashboard is shown again and its data has loaded (`ready`), the
 * offset is restored once and forgotten, so a fresh visit still starts at the top.
 * Private file: not a route.
 */
import { useEffect, useRef, type RefObject } from "react";
import { usePathname, useSearchParams } from "next/navigation";

const PREFIX = "hd-scroll:";

const scroller = (el: HTMLElement | null): HTMLElement | null =>
  (el?.closest("main") as HTMLElement | null) ?? (document.scrollingElement as HTMLElement | null);

export function useScrollRestore(root: RefObject<HTMLElement>, ready: boolean) {
  const path = usePathname();
  const qs = useSearchParams()?.toString() || "";
  const key = `${PREFIX}${path}${qs ? `?${qs}` : ""}`;
  const done = useRef(false);

  // save on the way out: capture phase, so it runs before Next's router handles the click
  useEffect(() => {
    const el = root.current;
    if (!el) return;
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement | null)?.closest?.("a[href]");
      if (!a || !(a.getAttribute("href") || "").startsWith("/")) return;
      const top = scroller(el)?.scrollTop ?? 0;
      try { window.sessionStorage.setItem(key, String(Math.round(top))); } catch { /* storage blocked: Back lands at the top */ }
    };
    el.addEventListener("click", onClick, true);
    return () => el.removeEventListener("click", onClick, true);
  }, [root, key]);

  // restore once the cards have their real height
  useEffect(() => {
    if (!ready || done.current) return;
    done.current = true;
    let saved: string | null = null;
    try { saved = window.sessionStorage.getItem(key); window.sessionStorage.removeItem(key); } catch { return; }
    const top = Number(saved);
    if (!saved || !Number.isFinite(top) || top <= 0) return;
    // not cancelled on cleanup: the saved offset is already consumed (StrictMode re-runs effects)
    const apply = () => { const s = scroller(root.current); if (s && s.scrollTop < top) s.scrollTop = top; };
    window.requestAnimationFrame(apply);
    window.setTimeout(apply, 400); // a late card (charts, TAT) may still be growing the page on the first frame
  }, [ready, key, root]);
}
