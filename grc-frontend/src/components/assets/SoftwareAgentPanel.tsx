'use client';

/**
 * "Install its CAIVA agent" for software that is already tracked as its own asset (for example agentless):
 * the install panel bound to that asset, so the user can switch to the agent path at any time.
 */
import { useQueryClient } from '@tanstack/react-query';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { SoftwareAgentInstall } from './SoftwareAgentInstall';

export function SoftwareAgentPanel({ open, onClose, assetId, hostAssetId, softwareKey, softwareName }: {
  open: boolean; onClose: () => void; assetId: number; hostAssetId: number; softwareKey: string; softwareName?: string;
}) {
  const qc = useQueryClient();
  return (
    <RightSlidePanel isOpen={open} onClose={onClose} title={softwareName || softwareKey} subtitle={`Asset #${assetId} · install its CAIVA agent`} width="w-full max-w-lg">
      <div data-software-agent-panel={assetId}>
        <SoftwareAgentInstall softwareKey={softwareKey} softwareName={softwareName} hostAssetId={hostAssetId} childAssetId={assetId}
          onReported={() => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'asset-detail' })} />
      </div>
    </RightSlidePanel>
  );
}
