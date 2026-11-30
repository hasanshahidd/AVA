/**
 * Pure Governance rules (no React), so scripts/helpdesk-subpages.selfcheck.mjs can test them:
 * how matrix axes are ordered, how a stored risk level reads, how a status moves in the order,
 * and how the incident-category tree is counted and searched. Private file: not a route.
 */

const norm = (v: string) => v.toLowerCase().replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();

// Ordinal scale, lowest first. One list covers the impact, urgency and likelihood words the
// workbook and the house vocabulary use; each axis only ever uses one family of them.
const ASCENDING = [
  "negligible", "very low", "rare", "minor", "low", "unlikely", "possible", "moderate", "medium",
  "significant", "likely", "high", "almost certain", "certain", "very high", "extensive", "critical",
];

/** Axis levels, lowest first (Very low → Very high), the order the new-ticket form uses too. Unknown words go last, A–Z. */
export function axisOf(values: string[], fallback: string[]): string[] {
  const uniq = Array.from(new Set(values.filter(Boolean)));
  const base = uniq.length ? uniq : fallback;
  const rank = (v: string) => { const i = ASCENDING.indexOf(norm(v)); return i < 0 ? 99 : i; };
  return [...base].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

/** Risk levels offered in the risk matrix, as stored by the seed and the workbook import. */
export const RISK_LEVELS = ["very_low", "low", "medium", "high", "very_high"];

/** The stored code of a risk level, however it was written ("Very high", "very-high" → "very_high"). */
export const riskKey = (v?: string | null): string => norm(v || "").replace(/ /g, "_");

/** "very_high" → "Very high"; "Critical" → "Critical". Never a raw code. */
export function levelLabel(v?: string | null): string {
  const s = norm(v || "");
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
}

// ── ticket statuses ─────────────────────────────────────────────────────────
export const STATUS_CATEGORIES = ["Open", "Paused", "Resolved"];
type StatusRow = { name: string; category: string; order?: number | null };

/** Statuses in the order a ticket meets them: by category (Open, Paused, Resolved), then order, then name. */
export function sortStatuses<T extends StatusRow>(rows: T[]): T[] {
  const cat = (r: StatusRow) => { const i = STATUS_CATEGORIES.indexOf(r.category); return i < 0 ? 9 : i; };
  return [...rows].sort((a, b) => cat(a) - cat(b) || (a.order ?? 1e9) - (b.order ?? 1e9) || a.name.localeCompare(b.name));
}

/**
 * Move one status up or down inside its category. Returns only the rows whose `order` must change,
 * renumbering the whole list 10, 20, 30 … so blank or duplicate orders are fixed on the first move.
 * An impossible move (first row up, last row down) returns [].
 */
export function moveStatus(rows: StatusRow[], name: string, dir: -1 | 1): { name: string; order: number }[] {
  const list = sortStatuses(rows);
  const i = list.findIndex((r) => r.name === name);
  const j = i + dir;
  if (i < 0 || j < 0 || j >= list.length || list[j].category !== list[i].category) return [];
  [list[i], list[j]] = [list[j], list[i]];
  return list.map((r, k) => ({ name: r.name, order: (k + 1) * 10, was: r.order }))
    .filter((r) => r.order !== r.was).map(({ name: n, order }) => ({ name: n, order }));
}

// ── incident categories ─────────────────────────────────────────────────────
export type CatNode = { id: number; name: string; level: string; enabled: boolean; children?: CatNode[] };

/** Live (or all, with retired) descendants under a node: the count shown next to it. */
export function countBelow(n: CatNode, showRetired: boolean): number {
  return (n.children || []).filter((c) => showRetired || c.enabled)
    .reduce((s, c) => s + 1 + countBelow(c, showRetired), 0);
}

/**
 * Search the tree by name. Returns the ids to show (matches plus their ancestors, so a hit is
 * always seen in place) and the ids to open (the ancestors). Empty query → null (show all).
 */
export function searchTree(roots: CatNode[], q: string, showRetired: boolean): { show: Set<number>; open: Set<number>; hits: number } | null {
  const needle = norm(q);
  if (!needle) return null;
  const show = new Set<number>(); const open = new Set<number>(); let hits = 0;
  const walk = (n: CatNode, up: number[]): boolean => {
    if (!showRetired && !n.enabled) return false;
    const self = norm(n.name).includes(needle);
    let below = false;
    for (const c of n.children || []) below = walk(c, [...up, n.id]) || below;
    if (self) hits += 1;
    if (self || below) { show.add(n.id); up.forEach((a) => open.add(a)); if (below) open.add(n.id); }
    return self || below;
  };
  roots.forEach((r) => walk(r, []));
  return { show, open, hits };
}

/** "Hardware › Laptop / Desktop": the names above a node, for a muted breadcrumb (never the slug key). */
export function pathOf(roots: CatNode[], id: number): string[] {
  const find = (n: CatNode, up: string[]): string[] | null => {
    if (n.id === id) return up;
    for (const c of n.children || []) { const r = find(c, [...up, n.name]); if (r) return r; }
    return null;
  };
  for (const r of roots) { const p = find(r, []); if (p) return p; }
  return [];
}
