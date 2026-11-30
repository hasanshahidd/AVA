/**
 * Links from one specification value (a CPU model, a package + version, a MAC, a local account...) to
 * the estate: "assets with this" and "open findings on assets with this", answered by Explore (agent D).
 *
 * The URL and query format are the public ones in docs/interactive/SEARCH.md section 1. This file is the
 * ONE place that builds them: when branches merge, `exploreHref` here can re-export
 * `@/lib/interactive/search-api`'s and nothing else changes.
 */
export type SpecKind =
  | 'cpu' | 'ram' | 'bios' | 'gpu' | 'mac' | 'ip' | 'os' | 'build' | 'kernel' | 'pkg' | 'service' | 'user' | 'port'
  | 'vendor' | 'model' | 'serial' | 'name';

export const SPEC_LABEL: Record<SpecKind, string> = {
  cpu: 'CPU', ram: 'memory size', bios: 'BIOS version', gpu: 'GPU', mac: 'MAC address', ip: 'IP address', os: 'operating system',
  build: 'OS build', kernel: 'kernel', pkg: 'package', service: 'service', user: 'local account', port: 'open port',
  vendor: 'manufacturer', model: 'model', serial: 'serial number', name: 'name',
};

/** Quote a value the way the query language wants it (SEARCH.md: spaces or ( ) " < > = need quotes). */
export const quote = (v: string) => (/[\s()"<>=,]/.test(v) ? `"${v.replace(/(["\\])/g, '\\$1')}"` : v);

/** The asset-side condition for a spec: `cpu:"Intel Xeon"`, `pkg="openssl"=3.0.2`, `port:22`. */
export function specCondition(kind: SpecKind, value: string, version?: string): string {
  const v = value.trim();
  if (kind === 'pkg') return `pkg="${v.replace(/(["\\])/g, '\\$1')}"${version ? `=${quote(version.trim())}` : ''}`;
  if (kind === 'ram' || kind === 'port') return `${kind}:${v.replace(/[^\d.]/g, '')}`;
  return `${kind}:${quote(v)}`;
}

export const exploreHref = (q: string) => `/search?q=${encodeURIComponent(q)}`;
export const assetsWithHref = (kind: SpecKind, value: string, version?: string) => exploreHref(`type:asset ${specCondition(kind, value, version)}`);
export const findingsOnAssetsWithHref = (kind: SpecKind, value: string, version?: string) => exploreHref(`type:finding has:assets(${specCondition(kind, value, version)})`);
/** Advisories whose product / title names this (advisory field `product`, SEARCH.md section 2). */
export const advisoriesNamingHref = (name: string) => exploreHref(`type:advisory product:${quote(name.trim())}`);
/**
 * The real "search everywhere": opens the global palette (Ctrl+K) with the text already typed, so the value is
 * searched in EVERY module at once (assets, findings, CVEs, advisories, hosts, packages, services, CIS rules…).
 * The event is the kit's GLOBAL_SEARCH_EVENT; components/search/GlobalSearch.tsx listens for it.
 */
/** Plain text as the search parser takes it: a value with parentheses or quotes ("Intel(R) Core(TM)") goes as one quoted phrase, or the parser rejects it; a MAC or IP stays bare so it is still recognised as one. */
export const plainText = (text: string) => { const t = text.trim(); return /[()"]/.test(t) ? `"${t.replace(/(["\\])/g, '\\$1')}"` : t; };
export const searchEverywhere = (text: string) => { window.dispatchEvent(new CustomEvent('idash:global-search', { cancelable: true, detail: { q: plainText(text) } })); };
/** Plain text in Explore (Explore lists ONE entity: plain text there means assets matching it). */
export const searchEverywhereHref = (text: string) => exploreHref(plainText(text));
