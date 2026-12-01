'use client';

/**
 * "Track as asset" for one installed software entry on one host: the visible way into SoftwareSetupDrawer
 * (POST /assets/{host}/setup-software, whose gates stay in the backend). Any software can be tracked: an entry
 * no scan identified is sent by name and version, and the backend derives its key.
 *
 *   already tracked      -> "Asset #N", a link to that asset
 *   no permission to add -> a short reason
 *   otherwise            -> a "Track as asset" button; the drawer asks how the software is reached
 */
import { useState } from 'react';
import Link from 'next/link';
import { Plus } from 'lucide-react';
import { SoftwareSetupDrawer, type SoftwareSetupEntry } from './SoftwareSetupDrawer';
import { SoftwareAgentPanel } from './SoftwareAgentPanel';

export type TrackTarget = {
  hostId: number; hostName?: string; hostIp?: string;
  softwareKey: string | null; name: string; version?: string;
  trackedAssetId?: number | null;
  /** tracked, but the login its connection wizard was opened for was never finished */
  loginPending?: boolean;
  /** tracked, and its own CAIVA agent is active: "Agent connected" instead of the install button */
  agentConnected?: boolean;
  /** kept for callers that have the detected-software row; only name / version / key are used */
  entry?: SoftwareSetupEntry;
};

/* eslint-disable @typescript-eslint/no-explicit-any */
export const toSetupEntry = (s: any): SoftwareSetupEntry => ({
  software_key: (s.software_key ?? s.key) || null,
  name: s.name ?? s.product ?? String(s.software_key ?? s.key ?? ''),
  version: s.version ?? undefined, publisher: s.publisher ?? s.vendor,
  promoted_asset_id: s.promoted_asset_id ?? null,
});

const REASON = 'cursor-help whitespace-normal text-[11px] leading-snug text-[#64748B]';

export function TrackSoftware({ t, canTrack, onDone }: { t: TrackTarget; canTrack: boolean; onDone?: () => void }) {
  const [open, setOpen] = useState(false);
  const [agentOpen, setAgentOpen] = useState(false);
  // the drawer stays mounted after a successful setup: the row flips to "Asset #N" behind it, the drawer keeps its link
  const status = t.trackedAssetId ? (
    <Link href={`/assets/${t.trackedAssetId}`} data-track-asset={t.trackedAssetId} onClick={(e) => e.stopPropagation()}
      title={`${t.name} is tracked as its own asset: open asset #${t.trackedAssetId}`}
      className="inline-flex items-center rounded-md bg-[#E7F5EE] px-2 py-[2px] text-[11px] font-semibold text-[#1F7A54] whitespace-nowrap hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
      Asset #{t.trackedAssetId}
    </Link>
  ) : !canTrack ? (
    <span data-track-reason="permission" className={REASON} title="Tracking software as an asset adds an asset to the inventory. Ask an administrator for the permission to add assets.">Can’t track: you can’t add assets</span>
  ) : null;
  const entry: SoftwareSetupEntry = { ...(t.entry ?? {}), software_key: t.softwareKey, name: t.name, version: t.version ?? t.entry?.version };
  return (
    <>
      {t.trackedAssetId && t.loginPending && canTrack && (
        <button type="button" onClick={(e) => { e.stopPropagation(); setOpen(true); }} data-track-finish={t.trackedAssetId}
          className="ml-1.5 whitespace-nowrap rounded-[7px] border border-[#005B96] bg-white px-2 py-[2px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">
          Finish adding its login
        </button>
      )}
      {status ?? (
        <button type="button" onClick={(e) => { e.stopPropagation(); setOpen(true); }} data-track-software={t.softwareKey ?? t.name}
          title={`Track ${t.name} on ${t.hostName ?? `asset #${t.hostId}`} as its own asset`}
          className="inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#005B96] bg-white px-2 py-[3px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]">
          <Plus className="h-3 w-3" />Track as asset
        </button>
      )}
      {t.trackedAssetId && !t.loginPending && t.agentConnected && (
        <Link href={`/assets/${t.trackedAssetId}`} data-track-agent-connected={t.trackedAssetId} onClick={(e) => e.stopPropagation()}
          title={`${t.name}'s CAIVA agent is connected and reports into asset #${t.trackedAssetId}`}
          className="ml-1.5 inline-flex items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#CDEBDD] bg-[#F1FAF5] px-2 py-[2px] text-[11px] font-semibold text-[#1F7A54] hover:underline">
          <span className="h-1.5 w-1.5 rounded-full bg-[#1F7A54]" aria-hidden />Agent connected
        </Link>
      )}
      {t.trackedAssetId && !t.loginPending && !t.agentConnected && canTrack && (
        <button type="button" onClick={(e) => { e.stopPropagation(); setAgentOpen(true); }} data-track-agent={t.trackedAssetId}
          title={`Install the CAIVA agent for ${t.name} (asset #${t.trackedAssetId}); it reports straight into that asset`}
          className="ml-1.5 whitespace-nowrap rounded-[7px] border border-[#C9DCEA] bg-white px-2 py-[2px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">
          Install its CAIVA agent
        </button>
      )}
      {agentOpen && t.trackedAssetId && (
        <SoftwareAgentPanel open onClose={() => setAgentOpen(false)} assetId={t.trackedAssetId} hostAssetId={t.hostId}
          softwareKey={t.softwareKey ?? t.name} softwareName={t.name} />
      )}
      {open && (
        <SoftwareSetupDrawer open onClose={() => setOpen(false)} hostAssetId={t.hostId} hostName={t.hostName} hostIp={t.hostIp}
          entry={entry} onComplete={onDone} resumeChild={t.trackedAssetId && t.loginPending ? t.trackedAssetId : null} />
      )}
    </>
  );
}
