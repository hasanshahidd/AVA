'use client';

/** Top of the asset Compliance tab: posture, scan runs (diff + compare) and the rule table. */
import { TipLayer, useAssetCis } from '../../../_cis/dash/lib';
import { AssetCisPosture } from './AssetCisPosture';
import { AssetCisRules } from './AssetCisRules';
import { ScanRuns } from './ScanRuns';

export default function AssetCisOverview({ assetId }: { assetId: number }) {
  const p = useAssetCis<any>(assetId, 'posture');
  const sections = (p.data?.sections ?? []).map((s: any) => s.section as string);
  return (
    <div className="flex flex-col gap-4" style={{ fontFamily: "var(--font-poppins), 'Poppins', system-ui, sans-serif" }}>
      <TipLayer />
      <AssetCisPosture assetId={assetId} />
      {p.data?.posture?.scans > 0 && <>
        <ScanRuns assetId={assetId} />
        <AssetCisRules assetId={assetId} sections={sections} />
      </>}
    </div>
  );
}
