'use client';

/**
 * Asset -> AI tab: the AI tools, runtimes and models found on this host (GET /ai-inventory/by-host/{id}),
 * the same table as Inventory -> AI without the Host column, each with approval and "Track as asset".
 */
import { useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { AiItemsTable } from '../../_ai/AiRegister';
import { AiAssetPanel, HostAiServiceStatus } from '../../_ai/AiAssetPanel';
import { aiByHost, aiByHostKey, catLabel } from '../../_ai/aiApi';
import { RepoAiTools } from '../../_ai/RepoAiTools';
import { QK as SYSTEMS_QK, getSystems, systemHref } from '../../../ai/systems/_api';
import { getShadow, shadowKey } from '../../../ai/shadow/_api';

/** The AI systems (AI Systems register) that say they run on this PC or server, each a link to it there. */
function AiSystemsLine({ assetId }: { assetId: number }) {
  const q = useQuery({ queryKey: SYSTEMS_QK.systems, queryFn: getSystems, staleTime: 60_000, retry: false });
  const mine = (q.data?.systems ?? []).filter((s) => s.hosts.some((h) => h.id === assetId));
  if (!mine.length) return null;
  return (
    <p className="m-0 mt-1 text-[11.5px] text-[#334155]" data-ai-systems-here>
      AI systems that run here:{' '}
      {mine.map((s, i) => <span key={s.id}>{i ? ', ' : ''}<Link href={systemHref(s.name)} className="font-semibold text-[#005B96] hover:underline">{s.name}</Link></span>)}
    </p>);
}

const WEB_DAYS = 30;

/** Unapproved AI websites used on this PC, from Shadow AI's own rows (its cached query): a count and a link there. The
 * AI register lists installed AI only, so web use would otherwise be missing from this tab. */
function AiWebsitesLine({ assetId }: { assetId: number }) {
  const q = useQuery({ queryKey: shadowKey(WEB_DAYS), queryFn: () => getShadow(WEB_DAYS), staleTime: 60_000 });
  const names = Array.from(new Set((q.data?.rows ?? []).filter((r) => r.host_id === assetId && r.where === 'browser_site').map((r) => r.name)));
  if (!names.length) return null;
  return (
    <p className="m-0 mt-1 text-[11.5px] text-[#334155]" data-ai-websites>
      Unapproved AI websites used on this PC (last {WEB_DAYS} days): <b>{names.length}</b> ({names.slice(0, 3).join(', ')}{names.length > 3 ? ` and ${names.length - 3} more` : ''}){' '}
      <Link href={`/ai/shadow?view=uses&where=browser_site&focus=pcs:${assetId}`} className="font-semibold text-[#005B96] hover:underline">open in Shadow AI →</Link>
    </p>);
}

/** isRepo: a code repository asset (§8.15) also gets the ML-BOM download and its GitHub push webhook. */
export default function AiPanel({ assetId, isRepo = false }: { assetId: number; isRepo?: boolean }) {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('assets:asset_inventory:edit');
  const canTrack = hasPermission('assets:asset_inventory:create');
  const q = useQuery({ queryKey: aiByHostKey(assetId), queryFn: () => aiByHost(assetId) });
  const rows = q.data ?? [];
  const [pick, setPick] = useState<string | null>(null);
  const picked = rows.find((r) => r.id === pick) ?? null;
  const refresh = () => { qc.invalidateQueries({ queryKey: ['ai-inventory'] }); qc.invalidateQueries({ queryKey: ['asset-detail', assetId] }); };

  return (
    <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" data-ai-panel={assetId}>
      <div className="border-b border-[#EEF1F4] bg-white px-3.5 py-2.5">
        <div className="flex items-baseline justify-between gap-3">
          <h3 className="m-0 text-[13px] font-bold text-[#0F172A]">{isRepo ? 'AI in this repository' : 'AI on this host'}</h3>
          {!isRepo && hasPermission('assets:ai_governance:view') && (
            <Link href={`/ai/shadow?view=uses&focus=pcs:${assetId}`} className="shrink-0 text-[11.5px] font-semibold text-[#005B96] hover:underline"
              title="Unapproved AI on this PC, and the same tools on every other PC">See across all PCs in Shadow AI</Link>)}
        </div>
        <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">{isRepo
          ? 'The AI libraries, models and MCP servers this code uses, and whether each is approved. Findings (keys, unsafe pickles) are on the Vulnerabilities tab.'
          : 'What runs here, what it listens on, its models and whether it is approved. Track one to give it its own asset page.'}</p>
        {!isRepo && hasPermission('assets:ai_governance:view') && <AiSystemsLine assetId={assetId} />}
        {!isRepo && hasPermission('assets:ai_governance:view') && <AiWebsitesLine assetId={assetId} />}
      </div>
      {isRepo && <RepoAiTools assetId={assetId} />}
      {/* a cloud account: what its AI read could see, so "permission denied" never reads as "no AI here" */}
      <div className="px-3.5 empty:hidden [&>section]:py-2.5"><HostAiServiceStatus hostId={assetId} /></div>
      {q.isLoading ? (
        <div className="flex items-center gap-2 px-4 py-6 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Reading the AI found on this host…</div>
      ) : q.isError ? (
        <div className="px-4 py-6 text-[12.5px] text-[#B23A3A]">The AI list could not be loaded. Reload the page to try again.</div>
      ) : rows.length ? (
        <AiItemsTable rows={rows} showHost={false} canEdit={canEdit} canTrack={canTrack} onOpen={(r) => setPick(r.id)} onTracked={refresh} />
      ) : (
        <p className="m-0 px-4 py-6 text-[12.5px] text-[#64748B]">{isRepo ? 'No AI libraries, models, keys or MCP servers have been found in this repository yet. A repository scan reads them.' : 'No AI tools, runtimes or models have been found on this host.'}</p>
      )}
      {picked && (
        <RightSlidePanel isOpen onClose={() => setPick(null)} title={picked.name} subtitle={catLabel(picked)} width="w-full max-w-2xl">
          <AiAssetPanel r={picked} canEdit={canEdit} canTrack={canTrack} onTracked={refresh} />
        </RightSlidePanel>
      )}
    </div>
  );
}
