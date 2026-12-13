'use client';
/**
 * One installed Windows KB, opened from the Installed patches list: what Microsoft says it is,
 * why it was released, what it fixed (CVEs), and what it fixed ON THIS DEVICE (this asset's own
 * findings for those CVEs). Data: GET /assets/{id}/patches/{kb} (Microsoft Security Update Guide +
 * the KB's support article, read server-side).
 */
import Link from 'next/link';
import React from 'react';
import { useQuery } from '@tanstack/react-query';
import apiClient from '@/lib/api';

type Cve = { cve: string; severity: string; impact: string; title: string };
type OnDevice = { id: number; cve: string; title: string; status: string; severity: string; fixed: boolean };
type Change = { area: string; text: string };
type KbDetails = {
  kb: string; found: boolean; title: string; notes: string[]; changes: Change[]; inherited: { kb: string; title: string; changes: Change[] } | null;
  security: boolean; released: string;
  products: string[]; products_total: number; cves: Cve[]; by_severity: [string, number][]; by_impact: [string, number][];
  support_url: string; catalog_url: string; on_device: OnDevice[];
};

const SEV: Record<string, string> = {
  Critical: 'bg-[#fdecec] text-[#b42318] border-[#f5c2c0]', Important: 'bg-[#fff4e5] text-[#9a6410] border-[#f3d9a8]',
  Moderate: 'bg-[#EFF5FA] text-[#005B96] border-[#cfe0f0]', Low: 'bg-[#f3f5f7] text-[#6b7787] border-[#e8ecee]',
};
const Pill = ({ t, n }: { t: string; n?: number }) => (
  <span className={'inline-flex items-center rounded-md border px-1.5 py-[1px] text-[10.5px] font-semibold ' + (SEV[t] || SEV.Low)}>{n != null ? `${n} ` : ''}{t}</span>
);
const H = ({ children }: { children: React.ReactNode }) => <div className="text-[11px] font-bold uppercase tracking-wide text-[#6b7787] mt-3 mb-1">{children}</div>;
const MAX_CVES = 50;

function why(d: KbDetails): string {
  if (!d.security) return d.notes.length || d.changes.length ? 'A non-security update: Microsoft released it for the changes below.' : 'A non-security update (no security fixes listed by Microsoft).';
  const sev = d.by_severity.map(([s, n]) => `${n} ${s}`).join(', ');
  const imp = d.by_impact.slice(0, 3).map(([s, n]) => `${s.toLowerCase()} (${n})`).join(', ');
  return `Security update fixing ${d.cves.length} vulnerabilit${d.cves.length === 1 ? 'y' : 'ies'} (${sev}). Main risks closed: ${imp}.`;
}

const ChangeList = ({ items }: { items: Change[] }) => (
  <ul className="flex flex-col gap-1.5">
    {items.map((c, i) => (
      <li key={i} className="flex gap-2 leading-snug">
        <span className="shrink-0 self-start rounded-md border border-[#cfe0f0] bg-[#EFF5FA] px-1.5 py-[1px] text-[10.5px] font-semibold text-[#014A81]">{c.area}</span>
        <span>{c.text}</span>
      </li>
    ))}
  </ul>
);

/** "26200.10251" style build numbers in a KB title / the asset's os_build */
const builds = (s: string) => Array.from(String(s || '').matchAll(/\b(\d{5})\.(\d{1,6})\b/g)).map((m) => [Number(m[1]), Number(m[2])] as const);

function onThisPc(d: KbDetails, installed?: string, osBuild?: string | null): string[] {
  const out: string[] = [];
  if (installed && installed !== '—') out.push(`Installed on this PC on ${installed}.`);
  const pc = builds(osBuild || '')[0];
  const kbB = builds(d.title).filter(([maj]) => pc && maj === pc[0]);
  if (pc && kbB.length) {
    const [, min] = kbB[0];
    out.push(pc[1] === min ? `This PC runs build ${pc[0]}.${pc[1]}, the build this update installs: it is the newest Windows update on this PC.`
      : pc[1] > min ? `This PC has since moved to build ${pc[0]}.${pc[1]}; later updates carry these fixes forward.`
      : `This PC reports build ${pc[0]}.${pc[1]}, older than this update's ${pc[0]}.${min}; a restart may still be pending.`);
  }
  return out;
}

/** One KB's details (Microsoft's notes + what it fixed on this asset); shared cache with the patches list. */
export const usePatchDetails = (assetId: number, kb: string, enabled = true) => useQuery({
  queryKey: ['asset-patch', assetId, kb], staleTime: 3_600_000, retry: 1, enabled,
  queryFn: async () => (await apiClient.get(`/assets/${assetId}/patches/${encodeURIComponent(kb)}`)).data as KbDetails,
});

/** A patch's name for the list: Windows' own name, else Microsoft's published title, else an honest dash. */
export function PatchName({ assetId, kb, windowsName }: { assetId: number; kb: string; windowsName?: string }) {
  const q = usePatchDetails(assetId, kb, !windowsName);
  if (windowsName) return <span>{windowsName}</span>;
  if (q.isLoading) return <span className="text-[#aeb8c2]">…</span>;
  return q.data?.found && q.data.title ? <span title="Microsoft's title (Windows' update history doesn't name it)">{q.data.title}</span>
    : <span className="text-[#8a95a1]" title="Neither Microsoft nor this PC's update history names it">— no published name</span>;
}

export function PatchDetail({ assetId, kb, installed, kind, windowsName, failed, osBuild, onBack }: {
  assetId: number; kb: string; installed?: string; kind?: string;
  /** Windows' own name for the update (its update history), '' when Windows records none */
  windowsName?: string; failed?: number; osBuild?: string | null; onBack: () => void;
}) {
  const q = usePatchDetails(assetId, kb);
  const d = q.data;
  const fixedHere = d?.on_device.filter((f) => f.fixed) ?? [];
  const stillOpen = d?.on_device.filter((f) => !f.fixed) ?? [];
  return (
    <div data-patch-detail={kb} className="px-5 py-4 text-[12px] text-[#3a4653]">
      <button type="button" onClick={onBack} className="text-[#005B96] font-semibold text-[11.5px] mb-2">← All patches</button>
      <div className="text-[15px] font-bold text-[#0f1f2b]">{kb}</div>
      {windowsName && <div className="text-[12.5px] text-[#0f1f2b] mt-0.5" data-windows-name>Windows calls it: <b>{windowsName}</b></div>}
      {q.isLoading && <div className="text-[#8a95a1] mt-2">Reading Microsoft's details for {kb}…</div>}
      {q.isError && <div className="text-[#b42318] mt-2">Could not reach Microsoft for {kb} right now. Try again in a moment, or open the catalog link below.</div>}
      {d && !d.found && (
        <>
          <H>What we know</H>
          <div className="flex flex-col gap-1">
            {kind && kind !== '—' && <div>Kind of update: <b className="text-[#0f1f2b]">{kind}</b>.</div>}
            {installed && installed !== '—' && <div>Installed on this PC on <b className="text-[#0f1f2b]">{installed}</b>.</div>}
            {!!failed && <div className="text-[#9a6410]">Windows recorded {failed} failed install attempt{failed === 1 ? '' : 's'} before it installed.</div>}
            <div>Microsoft's Security Update Guide lists <b className="text-[#0f1f2b]">no vulnerability</b> fixed by {kb}, so it closes no security findings.</div>
          </div>
          <H>Why there is no change list</H>
          <div className="text-[#6b7787]">{windowsName
            ? `Microsoft has published no article for ${kb}; the name above is what Windows Update recorded on this PC.`
            : `Microsoft has published no article for ${kb}, and Windows' own update history on this PC does not name it either. The KB number, kind and install date above are all that exists.`}</div>
        </>
      )}
      {d?.found && (
        <>
          {d.title && <div className="text-[12.5px] text-[#0f1f2b] mt-0.5">{d.title}</div>}
          <div className="text-[11px] text-[#8a95a1] mt-0.5">{[d.released && `Released ${d.released}`, d.products_total ? `for ${d.products_total} Windows product${d.products_total === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ')}</div>

          <H>Why it was released</H>
          <div>{why(d)}</div>
          {d.by_severity.length > 0 && <div className="flex flex-wrap gap-1 mt-1.5">{d.by_severity.map(([s, n]) => <Pill key={s} t={s} n={n} />)}</div>}

          <H>On this device</H>
          {onThisPc(d, installed, osBuild).map((t, i) => <div key={i} className="mb-1">{t}</div>)}
          {!!failed && <div className="mb-1 text-[#9a6410]">Windows recorded {failed} failed install attempt{failed === 1 ? '' : 's'} before it installed.</div>}
          {d.on_device.length === 0 ? (
            <div className="text-[#6b7787]">{d.security ? 'None of the vulnerabilities this patch fixes were ever found on this device.' : 'Not a security patch, so it closes no findings.'}</div>
          ) : (
            <div className="flex flex-col gap-1">
              {fixedHere.length > 0 && <div className="text-[#1a7f4b] font-semibold">Fixed here: {fixedHere.length} finding{fixedHere.length === 1 ? '' : 's'} this patch closes are resolved on this device.</div>}
              {stillOpen.length > 0 && <div className="text-[#9a6410] font-semibold">Still open: {stillOpen.length} finding{stillOpen.length === 1 ? '' : 's'} for CVEs this installed patch fixes; most likely stale (the next scan should close {stillOpen.length === 1 ? 'it' : 'them'}).</div>}
              {[...stillOpen, ...fixedHere].map((f) => (
                <Link key={f.id} href={`/vulnerabilities/${f.id}`} className="flex items-center gap-2 rounded-md border border-[#e8ecee] bg-[#fafbfc] px-2 py-1 hover:border-[#cfe0f0]">
                  <span className="font-mono text-[11px] text-[#0f1f2b]">{f.cve}</span>
                  <span className="truncate flex-1">{f.title}</span>
                  <span className={'text-[10.5px] font-semibold ' + (f.fixed ? 'text-[#1a7f4b]' : 'text-[#9a6410]')}>{f.fixed ? 'fixed' : f.status}</span>
                </Link>
              ))}
            </div>
          )}

          {(d.changes.length > 0 || d.notes.length > 0) && (
            <>
              <H>What changed (Microsoft's notes)</H>
              {d.changes.length > 0 ? <ChangeList items={d.changes} /> : <ul className="list-disc pl-4 flex flex-col gap-1">{d.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
            </>
          )}
          {d.inherited && (
            <>
              <H>Also included: the changes of {d.inherited.kb}</H>
              <div className="text-[11px] text-[#8a95a1] mb-1.5">{d.kb} builds on {d.inherited.kb}{d.inherited.title ? ` (${d.inherited.title})` : ''}, so installing it also brings these:</div>
              <ChangeList items={d.inherited.changes} />
            </>
          )}

          {d.cves.length > 0 && (
            <>
              <H>What it fixed: {d.cves.length} vulnerabilit{d.cves.length === 1 ? 'y' : 'ies'}</H>
              <div className="max-h-[32vh] overflow-auto rounded-md border border-[#e8ecee]">
                {d.cves.slice(0, MAX_CVES).map((c) => (
                  <div key={c.cve} className="flex items-center gap-2 border-b border-[#f0f3f5] px-2 py-1 last:border-0">
                    <Pill t={c.severity || 'Low'} />
                    <a href={`https://msrc.microsoft.com/update-guide/vulnerability/${c.cve}`} target="_blank" rel="noopener noreferrer" className="font-mono text-[11px] text-[#005B96] shrink-0">{c.cve}</a>
                    <span className="truncate flex-1" title={c.title}>{c.title || c.impact}</span>
                    <span className="text-[10.5px] text-[#8a95a1] shrink-0">{c.impact}</span>
                  </div>
                ))}
                {d.cves.length > MAX_CVES && <div className="px-2 py-1 text-[#8a95a1]">+{d.cves.length - MAX_CVES} more: see Microsoft's page.</div>}
              </div>
            </>
          )}
        </>
      )}
      <div className="flex gap-3 mt-3 text-[11.5px]">
        {d?.support_url && <a href={d.support_url} target="_blank" rel="noopener noreferrer" className="text-[#005B96] font-semibold">Microsoft article ↗</a>}
        {d?.catalog_url && <a href={d.catalog_url} target="_blank" rel="noopener noreferrer" className="text-[#005B96] font-semibold">Download in the Microsoft Update Catalog ↗</a>}
      </div>
    </div>
  );
}
