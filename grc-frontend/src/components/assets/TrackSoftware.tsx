'use client';

/**
 * "Track as asset" for one installed software entry on one host: the visible way into SoftwareSetupDrawer
 * (POST /assets/{host}/setup-software, whose validation and idempotency stay in the backend).
 *
 *   already tracked      -> "Asset #N", a link to that asset
 *   no software_key      -> a short reason: the last scan did not identify it, so it cannot be set up
 *   no permission to add -> a short reason
 *   otherwise            -> a "Track as asset" button; the drawer offers scan / host connection / track-only
 *                           exactly as the backend allows for that software
 *
 * `entry` (the host's detected-software row) is optional: without it the row is read from
 * GET /assets/{host}/detected-software on click, so the drawer always shows the live benchmark and rule count.
 */
import { useState } from 'react';
import Link from 'next/link';
import { Loader2, Plus } from 'lucide-react';
import { assetsApi } from '@/lib/api';
import { SoftwareSetupDrawer, type SoftwareSetupEntry } from './SoftwareSetupDrawer';

export type TrackTarget = {
  hostId: number; hostName?: string; hostIp?: string;
  softwareKey: string | null; name: string;
  trackedAssetId?: number | null;
  entry?: SoftwareSetupEntry;
};

/* eslint-disable @typescript-eslint/no-explicit-any */
export const toSetupEntry = (s: any): SoftwareSetupEntry => ({
  software_key: String(s.software_key ?? s.key),
  name: s.name ?? s.product ?? String(s.software_key ?? s.key),
  version: s.version, publisher: s.publisher ?? s.vendor,
  benchmark_available: !!s.benchmark_available, benchmark_name: s.benchmark_name, rule_count: s.rule_count,
  promoted_asset_id: s.promoted_asset_id ?? null,
});

const REASON = 'cursor-help whitespace-normal text-[11px] leading-snug text-[#64748B]';

export function TrackSoftware({ t, canTrack, onDone }: { t: TrackTarget; canTrack: boolean; onDone?: () => void }) {
  const [entry, setEntry] = useState<SoftwareSetupEntry | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  // the drawer stays mounted after a successful setup: the row flips to "Asset #N" behind it, the drawer keeps its link
  const status = t.trackedAssetId ? (
    <Link href={`/assets/${t.trackedAssetId}`} data-track-asset={t.trackedAssetId} onClick={(e) => e.stopPropagation()}
      title={`${t.name} is tracked as its own asset: open asset #${t.trackedAssetId}`}
      className="inline-flex items-center rounded-md bg-[#E7F5EE] px-2 py-[2px] text-[11px] font-semibold text-[#1F7A54] whitespace-nowrap hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
      Asset #{t.trackedAssetId}
    </Link>
  ) : !t.softwareKey ? (
    <span data-track-reason="not-identified" className={REASON} title="A scan has to identify this software before CAIVA can set it up as its own asset. Rescan the host, then try again.">Can’t track: not identified by a scan yet</span>
  ) : !canTrack ? (
    <span data-track-reason="permission" className={REASON} title="Tracking software as an asset adds an asset to the inventory. Ask an administrator for the permission to add assets.">Can’t track: you can’t add assets</span>
  ) : null;

  const open = async (e: React.MouseEvent) => {
    e.stopPropagation();
    setErr(null);
    if (t.entry) { setEntry(t.entry); return; }
    setBusy(true);
    try {
      const d = (await assetsApi.getDetectedSoftware(t.hostId)).data as any;
      const row = (d?.inventory ?? []).find((x: any) => (x.software_key ?? x.key) === t.softwareKey);
      if (row) setEntry(toSetupEntry(row));
      else setErr('No longer installed on this host (rescan to refresh).');
    } catch {
      setErr('Could not load this host’s software. Try again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {status ?? <button type="button" onClick={open} disabled={busy} data-track-software={t.softwareKey}
        title={`Track ${t.name} on ${t.hostName ?? `asset #${t.hostId}`} as its own asset`}
        className="inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#005B96] bg-white px-2 py-[3px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] disabled:cursor-wait disabled:opacity-60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]">
        {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plus className="h-3 w-3" />}Track as asset
      </button>}
      {err && <span className="ml-1.5 text-[11px] text-[#B23A3A]">{err}</span>}
      {entry && (
        <SoftwareSetupDrawer open onClose={() => setEntry(null)} hostAssetId={t.hostId} hostName={t.hostName} hostIp={t.hostIp}
          entry={entry} onComplete={onDone} />
      )}
    </>
  );
}
