'use client';

/**
 * Relation chips on a finding (docs/interactive/KIT.md): the cross-module relations seen from one finding.
 * Each chip is a <Drill> whose drawer lists the siblings on the dashboard finding basis: the open findings
 * on the same asset, every finding with the same CVE (drawer "Group by → Asset" = the other assets that
 * carry it), the same finding type, the same assessment type. The number on a chip is the drawer total
 * (same endpoint, same filters); a chip is plain text until that number has arrived.
 */
import { useQueries } from '@tanstack/react-query';
import { Boxes, Bug, Layers, ScanLine } from 'lucide-react';
import { Drill } from '@/components/interactive';
import { findingsSummary } from '@/lib/interactive/api';
import { ASSESSMENT_OPTIONS, assessmentOf } from '@/lib/interactive/entities/findings';
import type { Filters } from '@/lib/interactive/filters';
import { deBrandDomain } from '../../_workspace/lib';

type Chip = { key: string; icon: JSX.Element; text: string; filters: Filters; title: string };
const MAX_ASSETS = 3;   // a finding on many hosts: the first three get a chip, the Affected assets card lists them all

export default function RelatedChips({ v, links }: { v: any; links?: any[] }) {
  const chips: Chip[] = [];
  for (const l of (links ?? []).slice(0, MAX_ASSETS)) {
    const name = l.asset_name || l.name || `Asset #${l.asset_id}`;
    chips.push({ key: `asset-${l.asset_id}`, icon: <Boxes size={12} />, text: `open on ${name}`, filters: { asset: String(l.asset_id) }, title: `Open findings on ${name}` });
  }
  if (v.cve_id) chips.push({ key: 'cve', icon: <Bug size={12} />, text: `with ${v.cve_id}`, filters: { cve: String(v.cve_id).toLowerCase(), state: 'all' }, title: `Findings with ${v.cve_id}, every state` });
  const family = (v.plugin_family || '').trim();
  // a pen-test engine family is folded under one de-branded label on the overview: its own count would not match that label
  if (family && deBrandDomain(family) === family) chips.push({ key: 'family', icon: <Layers size={12} />, text: `open of type ${deBrandDomain(family)}`, filters: { family: family.toLowerCase() }, title: `Open findings of type ${deBrandDomain(family)}` });
  const asm = assessmentOf(v.source);
  const asmLabel = ASSESSMENT_OPTIONS.find((o) => o.value === asm)?.label ?? asm;
  chips.push({ key: 'assessment', icon: <ScanLine size={12} />, text: `open from ${asmLabel.toLowerCase()}`, filters: { assessment: asm }, title: `Open findings from ${asmLabel.toLowerCase()}` });

  const counts = useQueries({
    queries: chips.map((c) => ({ queryKey: ['idash', 'finding-related', c.filters], queryFn: () => findingsSummary(c.filters), staleTime: 60_000, retry: 1 })),
  });

  return (
    <div data-related-chips style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginTop: 7 }}>
      <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: '.07em', textTransform: 'uppercase', color: '#7B8795' }}>Related</span>
      {chips.map((c, i) => {
        const n = counts[i]?.data?.total;
        // 0 on an asset chip = the host is outside the finding basis (an uncredentialed sweep host, not inventory): no chip
        if (n === 0 && c.key.startsWith('asset-')) return null;
        return (
          <Drill key={c.key} entity="findings" scope="none" variant="none" filters={c.filters} count={n} label={c.title} title={c.title} disabled={n == null}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 5, maxWidth: 320, border: '1px solid #D7E6F2', background: '#EFF5FA', color: '#014A81', borderRadius: 999, padding: '2px 9px', fontSize: 11.5, fontWeight: 600 }}>
            {c.icon}<b style={{ fontVariantNumeric: 'tabular-nums' }}>{n == null ? '…' : n}</b>
            <span style={{ fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{c.text}</span>
          </Drill>
        );
      })}
    </div>
  );
}
