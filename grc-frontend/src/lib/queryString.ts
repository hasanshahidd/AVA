// Pure query-string helpers shared by URL-stateful pages (no React, so they can be self-tested in node).

/** Return `search` with each key set (string) or removed (null/""), as "?a=1&b=2" or "" when empty. */
export function withParams(search: string, updates: Record<string, string | null | undefined>): string {
  const p = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  for (const [k, v] of Object.entries(updates)) {
    if (v == null || v === "") p.delete(k);
    else p.set(k, v);
  }
  const qs = p.toString();
  return qs ? `?${qs}` : "";
}

/** Read `key` from `search`; returns `fallback` when missing or rejected by `valid`. */
export function readParam<T extends string>(
  search: string,
  key: string,
  fallback: T,
  valid?: readonly T[] | ((v: string) => boolean),
): T {
  const raw = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search).get(key);
  if (raw == null || raw === "") return fallback;
  if (!valid) return raw as T;
  const ok = typeof valid === "function" ? valid(raw) : (valid as readonly string[]).includes(raw);
  return ok ? (raw as T) : fallback;
}
