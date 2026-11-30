/**
 * Names for id-valued filters, so chips and drawer titles read "Asset: demo.testfire.net", not "Asset: 304".
 * Whoever fetches a list that carries names remembers them here (the findings summary does, for assets and
 * departments); chip / title wording looks them up and falls back to the raw value when a name is not known
 * yet (e.g. a deep link opened cold, before any summary has loaded).
 */
const names = new Map<string, string>();
export function rememberName(facet: string, value: string | number, label?: string | null) {
  if (label) names.set(`${facet}:${value}`, label);
}
/** 'a,b' -> "Name A, Name B" ('!x' keeps its "not"). Unknown values pass through unchanged. */
export function nameOf(facet: string, value: string): string {
  return value.split(',').map((v) => (v.startsWith('!') ? `not ${names.get(`${facet}:${v.slice(1)}`) ?? v.slice(1)}` : names.get(`${facet}:${v}`) ?? v)).join(', ');
}
