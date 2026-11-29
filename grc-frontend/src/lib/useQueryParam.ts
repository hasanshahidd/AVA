"use client";

// URL-backed page state, so browser Back/Forward and reload return the user to where they were.
// The URL is the single source of truth: the value is read from useSearchParams (Next 14 keeps it in
// sync with history.pushState/replaceState and with Back), so nothing needs a popstate listener.
//
//   const [tab, setTab] = useQueryParam("tab", "general", TAB_KEYS);   // push: each tab is a Back step
//   setTab("email");                      // new history entry
//   setFilter("open", { replace: true }); // same entry (typing, minor filters)
import { useCallback, useEffect, useRef } from "react";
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

/**
 * The record open in a dialog, at `?<key>=<id>` (`?open=12`, or `?open=new` for a create form). open()
 * pushes a history entry, so browser Back closes the dialog and stays on the page with its tabs and
 * filters; close() pops that entry. A page loaded at `?open=12` (reload, shared link) reopens it, and
 * closing it then drops the param in place.
 */
export function useOpenParam(key = "open") {
  const [id, set] = useQueryParam<string>(key, "", (v) => v.length <= 64);
  const pushed = useRef(false);
  const open = useCallback((v: string | number) => { pushed.current = true; set(String(v)); }, [set]);
  const close = useCallback(() => {
    if (!id) return;
    if (pushed.current) { pushed.current = false; window.history.back(); }
    else set(null, { replace: true });
  }, [id, set]);
  return { id, open, close };
}

/**
 * useOpenParam plus the record it names, found in `rows` (undefined while they load). `isNew` for
 * `?open=new`. A link to a record that is not in `rows` once they load drops the param, so a deleted
 * record never leaves a dead URL.
 */
export function useOpenRecord<T extends { id?: unknown }>(rows: T[] | undefined, key = "open") {
  const p = useOpenParam(key);
  const isNew = p.id === "new";
  const row = p.id && !isNew ? rows?.find((r) => String(r.id) === p.id) : undefined;
  const { id, close } = p;
  useEffect(() => { if (rows && id && !isNew && !row) close(); }, [rows, id, isNew, row, close]);
  return { ...p, isNew, row };
}
