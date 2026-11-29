'use client';
/**
 * Cross-search relations for the operational modules, each written in words.
 *
 * Where the related records are a registered entity, the relation opens the Drill Drawer with a count taken
 * from the same rows the drawer lists. Where they are not (or the bases differ), it links to Explore using
 * the public query format of the global search (docs/interactive/SEARCH.md: /search?q=<query text>).
 */
import { stopLink } from './nav';
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Drill } from '@/components/interactive/Drill';
import { loadAdvisories, loadPentest } from './cData';

/** The Explore URL (same format as lib/interactive/search-api.ts `exploreHref`; copied so this branch does not import it). */
export const exploreHref = (text: string) => `/search?${new URLSearchParams({ q: text }).toString()}`;

const stop = stopLink;   // stops the row and keeps the navigation client-side (Back knows the origin)
const link = 'text-[#005B96] hover:underline';

/** "2 advisories name this CVE" — advisories whose CVE list contains the CVE. Renders nothing when none does. */
export function CveAdvisories({ cve, className = '' }: { cve: string; className?: string }) {
  const q = useQuery({ queryKey: ['idash', 'advisories-all'], queryFn: loadAdvisories, staleTime: 60_000 });
  const n = (q.data ?? []).filter((a) => a.cve_ids.some((c) => c.toLowerCase() === cve.toLowerCase())).length;
  if (!n) return null;
  return (
    <Drill as="span" entity="advisories" scope="none" filters={{ cve: cve.toLowerCase() }} count={n} label={`Advisories that name ${cve}`} title={`Advisories · naming ${cve}`} variant="text"
      className={`cursor-pointer whitespace-nowrap text-[10.5px] ${link} ${className}`}>{n} advisor{n === 1 ? 'y' : 'ies'}</Drill>
  );
}

/** A relation that only Explore can answer: an ordinary link, with the relation in words as its title. */
export function ExploreLink({ q, words, children }: { q: string; words: string; children: ReactNode }) {
  return <a href={exploreHref(q)} onClick={stop} title={`${words} (opens Explore: ${q})`} data-explore={q} className={`whitespace-nowrap text-[10.5px] ${link}`}>{children}</a>;
}

/**
 * The chain for one pentest finding: its asset -> the pentest findings on that asset (drawer, counted from the
 * same rows) -> that asset's open findings in the register (Explore: the register counts on its own basis, and
 * for an uncredentialed host the `findings` drawer filter asset=<id> would wrongly show 0) -> advisories naming
 * the CVE -> every asset that has this CVE.
 */
export function PentestFindingRelations({ assetId, host, cve }: { assetId: number | null; host: string; cve: string | null }) {
  const q = useQuery({ queryKey: ['idash', 'pentest-all'], queryFn: loadPentest, staleTime: 15_000 });
  if (assetId == null && !cve) return null;
  const onAsset = assetId == null ? 0 : (q.data?.findings ?? []).filter((f) => f.asset_id === assetId).length;
  return (
    <span className="flex flex-wrap items-center gap-x-2 text-[10.5px] text-[#94A3B8]" data-relations>
      {assetId != null && onAsset > 0 && (
        <Drill as="span" entity="pentestFindings" scope="none" filters={{ asset: String(assetId) }} count={onAsset} label={`Pentest findings on ${host}, the asset of this finding`} title={`Pentest findings · on ${host}`} variant="text"
          className={`cursor-pointer whitespace-nowrap ${link}`}>{onAsset} pentest findings on this asset</Drill>
      )}
      {assetId != null && <ExploreLink q={`type:finding has:assets(id=${assetId})`} words={`Open findings in the register on ${host}`}>its open findings in the register</ExploreLink>}
      {cve && <CveAdvisories cve={cve} />}
      {cve && <ExploreLink q={`type:asset has:findings(cve:${cve})`} words={`Assets that have a finding with ${cve}`}>assets with this CVE</ExploreLink>}
    </span>
  );
}
