/**
 * Which asset rows a filter set starts from, before any other filter runs (see the bases in assetBasis.ts).
 * No imports on purpose: assetScope.selfcheck.mjs runs this file directly under Node.
 *
 * All rows (sweep-only hosts included) when: scope=all · the filter NAMES assets (id=3,4) · it asks for
 * uncredentialed hosts. EXCLUDING assets (id=!3,!4) does not widen the basis: "everything except these"
 * stays on the basis it was asked on (managed hosts unless scope=all).
 */
const included = (s?: string | null) => (s ?? '').split(',').map((x) => x.trim()).filter((x) => x && !x.startsWith('!'));
export const startsFromAllRows = (f: { scope?: string; id?: string; scan_mode?: string }): boolean =>
  f.scope === 'all' || included(f.id).length > 0 || included(f.scan_mode).includes('uncredential');
