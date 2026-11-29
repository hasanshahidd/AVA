"use client";

// URL-backed page state, so browser Back/Forward and reload return the user to where they were.
// The URL is the single source of truth: the value is read from useSearchParams (Next 14 keeps it in
// sync with history.pushState/replaceState and with Back), so nothing needs a popstate listener.
//
//   const [tab, setTab] = useQueryParam("tab", "general", TAB_KEYS);   // push: each tab is a Back step
//   setTab("email");                      // new history entry
//   setFilter("open", { replace: true }); // same entry (typing, minor filters)
import { useCallback, useRef } from "react";
import { useSearchParams } from "next/navigation";
import { readParam, withParams } from "./queryString";

type Valid<T extends string> = readonly T[] | ((v: string) => boolean);

export function useQueryParam<T extends string>(
  key: string,
  fallback: T,
  valid?: Valid<T>,
): [T, (v: T | null, opts?: { replace?: boolean }) => void] {
  const sp = useSearchParams();
  const value = readParam(sp ? `?${sp.toString()}` : "", key, fallback, valid);
  const set = useCallback(
    (v: T | null, opts?: { replace?: boolean }) => {
      const { pathname, search, hash } = window.location;
      // the default value is left out of the URL so plain links stay canonical
      const next = withParams(search, { [key]: v === fallback ? null : v });
      if (next === search) return;
      const url = `${pathname}${next}${hash}`;
      if (opts?.replace) window.history.replaceState(null, "", url);
      else window.history.pushState(null, "", url);
    },
    [key, fallback],
  );
  return [value, set];
}

/**
 * An overlay (full-screen form, wizard) that lives at `?<key>=1`. Opening pushes a history entry, so
 * browser Back closes the overlay instead of leaving the page; close() pops that same entry, so the
 * next Back does not reopen it. A page loaded straight at `?key=1` closes by dropping the param.
 */
export function useOverlayParam(key: string) {
  const [v, set] = useQueryParam<string>(key, "");
  const pushed = useRef(false);
  const isOpen = v === "1";
  const open = useCallback(() => { pushed.current = true; set("1"); }, [set]);
  const close = useCallback(() => {
    if (!isOpen) return;
    if (pushed.current) { pushed.current = false; window.history.back(); }
    else set(null, { replace: true });
  }, [isOpen, set]);
  return { isOpen, open, close };
}
