/**
 * Navigation model — the pure part (no DOM, no React). See docs/interactive/NAVIGATION.md.
 * Self-check: node src/lib/interactive/nav.selfcheck.mjs
 */
export const FROM_PARAM = 'from';

/** What the kit keeps on every history entry (next to Next's own keys). */
export type NavState = {
  /** position in this tab's in-app history; 0 = the entry the app was opened on */
  __navIdx?: number;
  /** id of the entry: scroll positions are kept under it */
  __navKey?: string;
  /** the URL (path + query) of the page the user came from, set when a push changes the pathname */
  __navFrom?: string;
  /** same-page pushes (tab, drawer, filter) since the user arrived on this page */
  __navDepth?: number;
  /** the URL of the previous entry in this tab (any push): lets "up one level" be a real Back when it is one */
  __navPrev?: string;
};

/** Only a same-origin path is ever accepted as an origin: never an absolute or protocol-relative URL (open redirect). */
export function safeFrom(v?: string | null): string | null {
  if (!v || v.length > 4000) return null;
  if (!v.startsWith('/') || v.startsWith('//') || v.includes('\\') || /[\u0000-\u001f]/.test(v)) return null;
  return v;
}

const split = (url: string) => {
  const h = url.indexOf('#'), hash = h >= 0 ? url.slice(h) : '', rest = h >= 0 ? url.slice(0, h) : url;
  const q = rest.indexOf('?');
  return { path: q >= 0 ? rest.slice(0, q) : rest, params: new URLSearchParams(q >= 0 ? rest.slice(q + 1) : ''), hash };
};

/** Drop `from=` from a URL: an origin never carries its own origin, so links do not grow. The rest is left byte-for-byte. */
export function stripFrom(url: string): string {
  const h = url.indexOf('#'), hash = h >= 0 ? url.slice(h) : '', rest = h >= 0 ? url.slice(0, h) : url;
  const q = rest.indexOf('?');
  if (q < 0) return url;
  const kept = rest.slice(q + 1).split('&').filter((kv) => kv && kv.split('=')[0] !== FROM_PARAM);
  return `${rest.slice(0, q)}${kept.length ? `?${kept.join('&')}` : ''}${hash}`;
}

/** `href` with `from=<origin>` added (for a link that may open in a new tab). */
export function withFrom(href: string, origin: string): string {
  const o = safeFrom(stripFrom(origin));
  if (!o || !href.startsWith('/') || href.startsWith('//')) return href;
  const u = split(href);
  if (u.params.has(FROM_PARAM)) return href;
  const base = u.hash ? href.slice(0, -u.hash.length) : href;
  return `${base}${base.includes('?') ? '&' : '?'}${FROM_PARAM}=${encodeURIComponent(o)}${u.hash}`;
}

const pathOf = (url: string) => split(url).path;

/** The state of the entry a pushState / replaceState is about to write. */
export function nextState(kind: 'push' | 'replace', cur: NavState | null | undefined, curUrl: string, nextUrl: string, newKey: string): Required<Pick<NavState, '__navIdx' | '__navKey' | '__navDepth'>> & Pick<NavState, '__navFrom' | '__navPrev'> {
  const idx = cur?.__navIdx ?? 0, depth = cur?.__navDepth ?? 0;
  if (kind === 'replace') return { __navIdx: idx, __navKey: cur?.__navKey ?? newKey, __navDepth: depth, __navFrom: cur?.__navFrom, __navPrev: cur?.__navPrev };
  const cross = pathOf(nextUrl) !== pathOf(curUrl);
  return { __navIdx: idx + 1, __navKey: newKey, __navDepth: cross ? 0 : depth + 1, __navFrom: cross ? stripFrom(curUrl) : cur?.__navFrom, __navPrev: curUrl };
}

/* ----- wording: the name of the place a URL points at ----- */
type Namer = (m: RegExpExecArray, p: URLSearchParams) => string;
const tabName = (p: URLSearchParams, names: Record<string, string>, fallback: string) => names[p.get('tab') ?? ''] ?? fallback;
const PAGES: [RegExp, Namer][] = [
  [/^\/dashboard$/, () => 'Performance'],
  [/^\/assets$/, (_m, p) => tabName(p, { overview: 'Inventory overview', inventory: 'Inventory register', history: 'Inventory changes', compare: 'Compare assets', compliance: p.get('cis') === 'hierarchy' ? 'Benchmark hierarchy' : 'CIS dashboard', cis: 'CIS dashboard' }, 'IT Asset Inventory')],
  [/^\/assets\/([^/]+)\/history$/, (m) => `Asset #${m[1]} history`],
  [/^\/assets\/criticality-assessments/, () => 'Criticality assessments'],
  [/^\/assets\/ai-overview$/, () => 'AI & LLM Overview'],
  [/^\/assets\/([^/]+)$/, (m) => `Asset #${m[1]}`],
  [/^\/asset-discovery$/, () => 'IT Asset Discovery'],
  [/^\/vulnerabilities$/, (_m, p) => ({ reg: 'Vulnerability register', cmd: 'Vulnerabilities overview', menu: 'Vulnerabilities menu' } as Record<string, string>)[p.get('pane') ?? ''] ?? 'Vulnerabilities'],
  [/^\/vulnerabilities\/ctem-scopes$/, () => 'CTEM'],
  [/^\/vulnerabilities\/sla$/, () => 'SLA'],
  [/^\/vulnerabilities\/dashboard$/, () => 'Vulnerability dashboard'],
  [/^\/vulnerabilities\/nca\/([^/]+)$/, (m) => `NCA entry #${m[1]}`],
  [/^\/vulnerabilities\/(\d+)$/, (m) => `Finding #${m[1]}`],
  [/^\/risk-posture$/, () => 'Risk Posture'],
  [/^\/risk-posture\/asset\/([^/]+)$/, (m) => `Risk breakdown #${m[1]}`],
  [/^\/compliance-plugins$/, () => 'CIS Benchmark Plugins'],
  [/^\/compliance-plugins\/library$/, () => 'CIS rule library'],
  [/^\/compliance-plugins\/asset\/([^/]+)$/, (m) => `CIS scans of asset #${m[1]}`],
  [/^\/compliance-plugins\/([^/]+)$/, (m) => `CIS rule #${m[1]}`],
  [/^\/pentest$/, () => 'AI Pentest'],
  [/^\/pentest\/runs\/([^/]+)$/, (m) => `Pentest run #${m[1]}`],
  [/^\/advisories$/, () => 'Advisories'],
  [/^\/advisories\/history$/, () => 'Advisory match history'],
  [/^\/advisories\/([^/]+)$/, (m) => `Advisory #${m[1]}`],
  [/^\/search$/, (_m, p) => (p.get('q') ? `Search results for “${p.get('q')!.slice(0, 40)}”` : 'Search results')],
  [/^\/reports$/, () => 'Reports'],
  [/^\/licenses$/, () => 'Licenses'],
  [/^\/admin\/audit-logs$/, () => 'Audit log'],
  [/^\/admin\/agents$/, () => 'Agents'],
  [/^\/admin/, () => 'Administration'],
  [/^\/integrations/, () => 'Integrations'],
];

/** Name of the page behind an in-app URL: "/assets?tab=overview" -> "Inventory overview". */
export function pageLabel(url: string): string {
  const { path, params } = split(url);
  for (const [re, name] of PAGES) { const m = re.exec(path); if (m) return name(m, params); }
  const seg = path.split('/').filter(Boolean).pop() ?? 'page';
  return seg.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase());
}

/** The `drill=` value of an in-app URL (nav.tsx names the drawer the user came from with it). */
export const drillOf = (url: string) => split(url).params.get('drill');
