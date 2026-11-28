'use client';

/**
 * <CrossSearch> — from where you are, the related records in the other modules, with the relation in
 * words and the count at each hop. Every line is one Explore query; a click opens exactly those records.
 *
 *   // inside an asset: Software telemetry -> Installed packages, on the "openssl 3.0.2" row
 *   <CrossSearch queries={specQueries('pkg="openssl"=3.0.2')} />
 *   // from one record (what the Explore relation lens shows)
 *   <CrossSearch queries={recordQueries('packages', 'openssl@3.0.2')} />
 *
 * The words and the numbers come from the search engine (POST /search/explore), so a line reads the same
 * and counts the same as the page it opens. Guide: docs/interactive/SEARCH.md §6.
 */
import Link from 'next/link';
import { useQueries } from '@tanstack/react-query';
import { explore, exploreHref, searchError } from '@/lib/interactive/search-api';

const quote = (v: string | number) => `"${String(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;

/** One specification (an asset condition such as `cpu:"i5-1145G7"`, `pkg="openssl"<3.0.8`, `port:445`) -> both directions. */
export const specQueries = (cond: string): string[] => [
  `type:asset ${cond}`,
  `type:finding has:assets(${cond})`,
  `type:cve has:assets(${cond})`,
  `type:advisory has:assets(${cond})`,
];

const VIA_ASSETS = ['packages', 'services', 'hosts', 'agents', 'pentest_runs'];
/** One record -> its neighbours and the next hop behind them. */
export function recordQueries(entity: string, id: string | number): string[] {
  const me = `has:${entity}(id=${quote(id)})`;
  if (entity === 'assets') return ['finding', 'cve', 'advisory', 'package', 'service', 'host'].map((t) => `type:${t} has:assets(id=${quote(id)})`);
  if (VIA_ASSETS.includes(entity)) return [`type:asset ${me}`, `type:finding has:assets(${me})`, `type:cve has:assets(${me})`, `type:advisory has:assets(${me})`];
  if (entity === 'findings' || entity === 'cves') return [`type:asset ${me}`, `type:package has:assets(${me})`, `type:advisory ${me}`, ...(entity === 'cves' ? [`type:finding ${me}`] : [`type:cve ${me}`])];
  if (entity === 'advisories') return [`type:asset ${me}`, `type:finding ${me}`, `type:cve ${me}`, `type:package has:assets(${me})`];
  return [];
}

export function CrossSearch({ queries, className = '' }: { queries: string[]; className?: string }) {
  const res = useQueries({
    queries: queries.map((q) => ({
      queryKey: ['idash', 'cross-search', q], staleTime: 30_000, retry: false,
      queryFn: ({ signal }: { signal: AbortSignal }) => explore({ q, limit: 1, extras: false }, signal),
    })),
  });
  if (!queries.length) return null;
  return (
    <ul className={`m-0 list-none p-0 ${className}`} data-cross-search>
      {res.map((r, i) => {
        const n = r.data?.total;
        return (
          <li key={queries[i]}>
            {r.isError ? <span className="block px-1.5 py-[5px] text-[11.5px] text-[#B45309]" title={queries[i]}>{searchError(r.error)}</span> : (
              <Link href={exploreHref(queries[i])} data-cross={queries[i]} data-cross-count={n ?? ''} aria-disabled={n === 0}
                title={r.data ? `${r.data.words} — open these ${n?.toLocaleString()} in Explore` : 'Counting…'}
                className={`flex items-start gap-2 rounded-[6px] px-1.5 py-[5px] text-[12px] leading-[1.35] no-underline outline-none hover:bg-[#EFF5FA] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] ${n === 0 ? 'text-[#94A3B8]' : 'text-[#334155]'}`}>
                <b className={`min-w-[34px] shrink-0 text-right tabular-nums ${n ? 'text-[#0F172A]' : ''}`}>{n == null ? '…' : n.toLocaleString()}</b>
                <span className="min-w-0 flex-1">{r.data?.words ?? <span className="text-[#94A3B8]">counting…</span>}</span>
              </Link>
            )}
          </li>
        );
      })}
    </ul>
  );
}
