'use client';

/*
 * Inventory -> Software (/assets?tab=software): every software title installed across the inventory.
 *
 * Data: GET /search/software (lib/interactive/softwareApi.ts), the search engine's own `packages` rows, so
 *   Assets                     = `type:asset has:packages(...)`         -> assets drawer by id (AssetsNum proves it)
 *   Open vulnerabilities in it = open findings on an asset that has it AND naming the product (title or CPE)
 *                                -> findings drawer by id (the drawer total is the number)
 * Search, Match on and filters live in the URL (?c.swreg.*); the host picker too (?sw.pick=<title>), so Back
 * from an asset returns to the same list with the same picker open. "Track as asset" = components/assets/TrackSoftware.
 * Reject / stop on PCs: "Reject…" per title (every PC where it is found) = _enforce/SoftwareEnforceDialog; the
 * "Enforcement history" panel (?sw.enf=1) lists every decision and action; "Software control settings" (?sw.set=1,
 * admin:settings:edit) holds the protected list and the "Allow uninstall on PCs" switch (the only place to change them).
 * Speed: one page of titles is drawn at a time (?sw.page, PAGE titles); search, filters and sort still cover every title.
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronRight, Loader2 } from 'lucide-react';
import { Drill } from '@/components/interactive';
import { AssetsNum, useKnownAssets } from '@/components/interactive/AssetsNum';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { TrackSoftware } from '@/components/assets/TrackSoftware';
import { usePermissions } from '@/hooks/usePermissions';
import { ListBar, ListEmpty, SortBtn, useListSearch, type ListDef } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { useUrlState } from '@/lib/interactive/nav';
import { ENFORCE_PERMISSION } from '../_enforce/enforceApi';
import { EnforcementHistory, ProtectedSoftwareCard, SoftwareEnforceDialog, type EnforceTarget } from '../_enforce/SoftwareEnforce';
import { softwareRegister, softwareRegisterKey, type SoftwareHost, type SoftwareTitle } from '@/lib/interactive/softwareApi';

const vulnCount = (r: SoftwareTitle) => r.finding_ids?.length ?? 0;
/** the version part of a "name version" search ("google chrome 153" -> "153"), to highlight it on the version rows */
const versionPart = (q: string, name: string) => (q.toLowerCase().startsWith(name.toLowerCase()) ? q.slice(name.length).trim() : q.trim().split(/\s+/).pop() ?? '');

const DEF: ListDef<SoftwareTitle> = {
  key: 'swreg', scope: 'software installed on your assets',
  fields: [
    { key: 'name', label: 'Software', get: (r) => r.name },
    // "chrome 153" / "openssl 3.0": the name followed by each installed version
    { key: 'release', label: 'Name and version', get: (r) => r.versions.map((v) => `${r.name} ${v.version}`) },
    { key: 'publisher', label: 'Publisher', get: (r) => r.publishers },
    { key: 'hosts', label: 'Installed on', get: (r) => Array.from(new Set(r.hosts.map((h) => h.asset_name))) },
  ],
  facets: [
    { key: 'publisher', label: 'Publisher', type: 'enum', get: (r) => r.publishers[0] ?? '' },
    { key: 'assets', label: 'Number of assets', type: 'range', get: (r) => r.asset_ids.length },
    { key: 'vulns', label: 'Open vulnerabilities in it', type: 'range', get: vulnCount },
    { key: 'has_vulns', label: 'Has open vulnerabilities', type: 'bool', trueLabel: 'Has open vulnerabilities in it', falseLabel: 'No open vulnerabilities in it', get: (r) => vulnCount(r) > 0 },
    { key: 'tracked', label: 'Tracked as its own asset', type: 'bool', trueLabel: 'Tracked as its own asset on a host', falseLabel: 'Not tracked as an asset', get: (r) => r.tracked > 0 },
  ],
};

const PAGE = 50;   // titles drawn at once: the whole estate is ~1,750 titles and ~4,000 numbers
const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';
const SUB_TD = 'px-3 py-1 align-top text-[11.5px] text-[#475569]';
const PAGER_BTN = 'cursor-pointer rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-white';

function VulnsNum({ ids, name, version }: { ids: number[]; name: string; version?: string }) {
  const label = `Open vulnerabilities in ${name}${version ? ` ${version}` : ''}`;
  return (
    <Drill as="span" variant="text" scope="none" entity="findings" filters={{ ids: ids.length ? ids.join(',') : '0' }} count={ids.length}
      label={label} title={label} className={ids.length ? 'font-semibold text-[#B23A3A]' : ''}>
      {ids.length}
    </Drill>
  );
}

export default function SoftwareRegister() {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canTrack = hasPermission('assets:asset_inventory:create');
  const canEnforce = hasPermission(ENFORCE_PERMISSION);
  const [enforcing, setEnforcing] = useState<EnforceTarget | null>(null);
  const [history, setHistory] = useUrlState<string>('sw.enf', '');
  const canSettings = hasPermission('admin:settings:edit');
  const [settingsOpen, setSettingsOpen] = useUrlState<string>('sw.set', '');
  const q = useQuery({ queryKey: softwareRegisterKey, queryFn: () => softwareRegister() });
  const all = useMemo(() => q.data?.rows ?? [], [q.data]);
  const L = useListSearch(DEF, all);
  const [pick, setPick] = useUrlState<string>('sw.pick', '');
  const picked = all.find((r) => r.key === pick) ?? null;
  const withVulns = q.data?.with_vulns ?? false;
  const knownQ = useKnownAssets(useMemo(() => all.flatMap((r) => r.asset_ids), [all]));
  const known = knownQ.data;   // on error each number checks itself (AssetsNum without `known`)
  const [pageStr, setPage] = useUrlState<string>('sw.page', '1');
  const pages = Math.max(1, Math.ceil(L.rows.length / PAGE));
  const page = Math.min(Math.max(1, Number(pageStr) || 1), pages);   // a narrower search clamps to its last page
  const shown = L.rows.slice((page - 1) * PAGE, page * PAGE);

  // after a title was tracked: reload past the search engine's 30 s row store, and the hosts' Software tabs
  const refresh = async () => {
    qc.setQueryData(softwareRegisterKey, await softwareRegister(true));
    qc.invalidateQueries({ queryKey: ['asset-detected-software'] });
  };

  const trackCell = (r: SoftwareTitle) => {
    if (r.hosts.length === 1) {
      const h = r.hosts[0];
      return <TrackSoftware t={{ hostId: h.asset_id, hostName: h.asset_name, softwareKey: h.software_key, name: r.name, version: h.version, trackedAssetId: h.tracked_asset_id, loginPending: !!h.login_pending }} canTrack={canTrack} onDone={refresh} />;
    }
    const open = r.hosts.filter((h) => !h.tracked_asset_id);
    return (
      <span className="flex flex-wrap items-center gap-1.5">
        {r.hosts.filter((h) => h.tracked_asset_id).map((h) => (
          <TrackSoftware key={h.asset_id} t={{ hostId: h.asset_id, hostName: h.asset_name, softwareKey: h.software_key, name: r.name, version: h.version, trackedAssetId: h.tracked_asset_id, loginPending: !!h.login_pending }} canTrack={canTrack} />
        ))}
        {open.length > 0 && (
          <button type="button" onClick={() => setPick(r.key)} data-track-pick={r.key}
            title={`${r.name} is installed on ${r.hosts.length} hosts: choose which to track as an asset`}
            className="inline-flex cursor-pointer items-center gap-0.5 whitespace-nowrap rounded-[7px] border border-[#005B96] bg-white px-2 py-[3px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]">
            Track as asset: pick host<ChevronRight className="h-3 w-3" />
          </button>
        )}
      </span>
    );
  };

  return (
    <div className="flex flex-col gap-2.5 pb-3" data-software-register>
      <div className="flex flex-wrap items-center gap-2">
        <ListBar def={DEF} list={L} className="min-w-0 flex-1" views="inventory.software" />
        <button type="button" onClick={() => setHistory('1')} data-sw-history-open
          className="cursor-pointer rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
          Enforcement history
        </button>
        {canSettings && (
          <button type="button" onClick={() => setSettingsOpen('1')} data-sw-settings-open
            className="cursor-pointer rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
            Software control settings
          </button>
        )}
      </div>

      <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" style={{ ['--ix-pad' as string]: '14px' }}>
        <div className="ix-head" style={{ margin: 0, padding: '10px 14px 9px' }}>
          <h2 className="m-0 text-[13px]">Software on your assets</h2>
          <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">Every title installed across the inventory, its versions, the assets that have it and the open vulnerabilities in it.</p>
        </div>
        {q.isLoading || (all.length > 0 && knownQ.isLoading) ? (
          <div className="flex items-center gap-2 px-4 py-8 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Reading the software installed on every asset…</div>
        ) : q.isError ? (
          <div className="px-4 py-8 text-[12.5px] text-[#B23A3A]">The software list could not be loaded. Reload the page to try again.</div>
        ) : (
          <div ref={L.box}>
            <table className="w-full table-fixed border-collapse">
              <colgroup>
                <col style={{ width: '27%' }} /><col style={{ width: '18%' }} /><col style={{ width: '9%' }} />
                {withVulns && <col style={{ width: '13%' }} />}<col />
              </colgroup>
              <thead>
                <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                  <th className="ix-thead px-3 py-2"><SortBtn list={L} k="name">Software</SortBtn></th>
                  <th className="ix-thead px-3 py-2">Version</th>
                  <th className="ix-thead px-3 py-2 text-right"><SortBtn list={L} k="assets">Assets</SortBtn></th>
                  {withVulns && <th className="ix-thead px-3 py-2 text-right"><SortBtn list={L} k="vulns">Open vulnerabilities in it</SortBtn></th>}
                  <th className="ix-thead px-3 py-2">Tracked as asset</th>
                </tr>
              </thead>
              {shown.map((r) => {
                const many = r.versions.length > 1;
                return (
                  <tbody key={r.key} className="border-b border-[#EEF1F4]" data-software-title={r.name}>
                    <tr className="hover:bg-[#F7FAFC]">
                      <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                        <b className="font-semibold text-[#0F172A]"><Mark text={r.name} q={L.q} /></b>
                        {r.publishers.length > 0 && <span className="block text-[11px] text-[#64748B]">{r.publishers.join(', ')}</span>}
                      </td>
                      <td className={`${TD} font-mono text-[11.5px]`} style={{ overflowWrap: 'anywhere' }}>
                        {many ? <span className="font-sans text-[#64748B]">{r.versions.length} versions, below</span> : (r.versions[0].version || <span className="font-sans text-[#94A3B8]">not recorded</span>)}
                      </td>
                      <td className={`${TD} text-right tabular-nums`}><AssetsNum ids={r.asset_ids} known={known} label={`Assets with ${r.name} installed`} /></td>
                      {withVulns && <td className={`${TD} text-right tabular-nums`}><VulnsNum ids={r.finding_ids ?? []} name={r.name} /></td>}
                      <td className={TD}>
                        <span className="flex flex-wrap items-center gap-1.5">
                          {trackCell(r)}
                          {canEnforce && (
                            // shortcut: the first publisher names the title; a title with several publishers is rejected under that one
                            <button type="button" onClick={() => setEnforcing({ name: r.name, publisher: r.publishers[0] ?? null })} data-sw-reject
                              title={`Reject ${r.name} and stop it on every PC where it is found`}
                              className="cursor-pointer whitespace-nowrap rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
                              Reject…
                            </button>
                          )}
                        </span>
                      </td>
                    </tr>
                    {many && r.versions.map((v) => (
                      <tr key={v.id} className="bg-[#FBFCFD]" data-software-version={v.version}>
                        <td className={`${SUB_TD} pl-6 text-[#64748B]`}>↳ {r.name}</td>
                        <td className={`${SUB_TD} font-mono`} style={{ overflowWrap: 'anywhere' }}><Mark text={v.version || 'not recorded'} q={versionPart(L.q, r.name)} /></td>
                        <td className={`${SUB_TD} text-right tabular-nums`}><AssetsNum ids={v.asset_ids} known={known} label={`Assets with ${r.name} ${v.version} installed`} /></td>
                        {withVulns && <td className={`${SUB_TD} text-right tabular-nums`}><VulnsNum ids={v.finding_ids} name={r.name} version={v.version} /></td>}
                        <td className={SUB_TD} />
                      </tr>
                    ))}
                  </tbody>
                );
              })}
            </table>
            <ListEmpty def={DEF} list={L} />
            {pages > 1 && (
              <div className="flex items-center justify-end gap-2 border-t border-[#EEF1F4] px-4 py-2 text-[11.5px] text-[#64748B]" data-software-pager>
                <span className="tabular-nums">{((page - 1) * PAGE + 1).toLocaleString()}–{Math.min(page * PAGE, L.rows.length).toLocaleString()} of {L.rows.length.toLocaleString()} titles</span>
                <button type="button" disabled={page <= 1} onClick={() => setPage(String(page - 1))} className={PAGER_BTN}>‹ Previous</button>
                <span className="tabular-nums">Page {page} of {pages}</span>
                <button type="button" disabled={page >= pages} onClick={() => setPage(String(page + 1))} className={PAGER_BTN}>Next ›</button>
              </div>
            )}
          </div>
        )}
        {withVulns && q.data && (
          <p className="m-0 border-t border-[#EEF1F4] px-4 py-2.5 text-[11.5px] leading-relaxed text-[#64748B]" data-vuln-basis>
            <b className="text-[#334155]">How vulnerabilities are matched to software.</b> {q.data.vuln_basis} A finding on the same host that does not name the product is not counted here.
          </p>
        )}
      </div>

      {enforcing && <SoftwareEnforceDialog target={enforcing} onClose={() => setEnforcing(null)} />}
      {history && (
        <RightSlidePanel isOpen onClose={() => setHistory(null)} title="Enforcement history" subtitle="Every reject / allow decision and every stop or check sent to a PC, newest first." width="w-full max-w-xl">
          <EnforcementHistory />
        </RightSlidePanel>
      )}
      {settingsOpen && canSettings && (
        <RightSlidePanel isOpen onClose={() => setSettingsOpen(null)} title="Software control settings" subtitle="For the whole tenant, for all software (AI tools included); every change is audited." width="w-full max-w-lg">
          <h3 className="m-0 mb-2 text-[13px] font-semibold text-[#0F172A]">Protected software</h3>
          <ProtectedSoftwareCard />
          {hasPermission('assets:ai_governance:view') && (
            <p className="m-0 mt-3 text-[12px] text-[#475569]" data-sw-settings-shadow>
              AI tools: see who uses each unapproved one, and where, and reject or allow it in{' '}
              <Link href="/ai/shadow" className="font-semibold text-[#005B96] hover:underline">Shadow AI</Link>.
            </p>)}
        </RightSlidePanel>
      )}
      {picked && (
        <RightSlidePanel isOpen onClose={() => setPick(null)} title={`Track ${picked.name} as an asset`}
          subtitle="Installed on several assets: track it on the host you want" width="w-full max-w-xl">
          <HostPicker title={picked} canTrack={canTrack} onDone={refresh} />
        </RightSlidePanel>
      )}
    </div>
  );
}

function HostPicker({ title, canTrack, onDone }: { title: SoftwareTitle; canTrack: boolean; onDone: () => void }) {
  return (
    <div className="flex flex-col gap-3" data-host-picker={title.key}>
      <p className="m-0 text-[12.5px] text-[#475569]">
        Each host keeps its own copy. Tracking it on a host adds that copy to the inventory as its own asset, linked to the host.
      </p>
      <table className="w-full table-fixed border-collapse rounded-[10px] border border-[#E2E5EC]">
        <colgroup><col style={{ width: '38%' }} /><col style={{ width: '27%' }} /><col /></colgroup>
        <thead>
          <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
            <th className="ix-thead px-3 py-2">Host</th><th className="ix-thead px-3 py-2">Version</th><th className="ix-thead px-3 py-2">Tracked as asset</th>
          </tr>
        </thead>
        <tbody>
          {title.hosts.map((h: SoftwareHost) => (
            <tr key={`${h.asset_id}-${h.version}`} className="border-t border-[#EEF1F4]">
              <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                <Link href={`/assets/${h.asset_id}`} className="font-semibold text-[#005B96] hover:underline">{h.asset_name}</Link>
              </td>
              <td className={`${TD} font-mono text-[11.5px]`} style={{ overflowWrap: 'anywhere' }}>{h.version || '—'}</td>
              <td className={TD}>
                <TrackSoftware t={{ hostId: h.asset_id, hostName: h.asset_name, softwareKey: h.software_key, name: title.name, version: h.version, trackedAssetId: h.tracked_asset_id, loginPending: !!h.login_pending }} canTrack={canTrack} onDone={onDone} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
