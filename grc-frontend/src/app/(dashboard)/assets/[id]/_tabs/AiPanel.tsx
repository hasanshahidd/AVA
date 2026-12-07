'use client';

/**
 * Asset -> AI tab: the AI tools, runtimes and models found on this host (GET /ai-inventory/by-host/{id}),
 * the same table as Inventory -> AI without the Host column, each with approval and "Track as asset".
 */
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { AiItemsTable } from '../../_ai/AiRegister';
import { AiAssetPanel, HostAiServiceStatus } from '../../_ai/AiAssetPanel';
import { aiByHost, aiByHostKey, categoryLabel } from '../../_ai/aiApi';
import { RepoAiTools } from '../../_ai/RepoAiTools';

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
        <h3 className="m-0 text-[13px] font-bold text-[#0F172A]">{isRepo ? 'AI in this repository' : 'AI on this host'}</h3>
        <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">{isRepo
          ? 'The AI libraries, models and MCP servers this code uses, and whether each is approved. Findings (keys, unsafe pickles) are on the Vulnerabilities tab.'
          : 'What runs here, what it listens on, its models and whether it is approved. Track one to give it its own asset page.'}</p>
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
        <RightSlidePanel isOpen onClose={() => setPick(null)} title={picked.name} subtitle={categoryLabel(picked.category)} width="w-full max-w-xl">
          <AiAssetPanel r={picked} canEdit={canEdit} canTrack={canTrack} onTracked={refresh} />
        </RightSlidePanel>
      )}
    </div>
  );
}
