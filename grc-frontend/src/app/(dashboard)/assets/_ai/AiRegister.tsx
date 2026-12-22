'use client';

/*
 * Inventory -> AI (/assets?tab=ai): every AI tool, runtime, library and model found on the hosts of the inventory
 * (and, once the AI gateway publishes them, its routes: rows with no host).
 *
 * Data: GET /ai-inventory/items (aiApi.ts), one row per (host, tool) with its users, in the API's risk order.
 * Search and filters live in the URL (?c.aireg.*), the open item too (?ai.pick=<id>), so Back from a host returns
 * to the same list. The cards and category chips count the rows below and filter them on click, so a number always
 * equals its list. "Track as asset" is the existing TrackSoftware flow; approval is AiApprovalDialog
 * (assets:asset_inventory:edit); the discovery switches (admin:settings:edit) open from the header.
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Boxes, Brain, CirclePlay, Cpu, Download, Loader2, Radio, RefreshCw, Settings2, ShieldAlert, Sparkles, type LucideIcon } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { ListBar, ListEmpty, SortBtn, useListSearch, type ListDef, type ListSearch } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { useUrlState } from '@/lib/interactive/nav';
import { HowThisWorks } from '../../helpdesk/_how';
import { AiApprovalButtons, AiApprovalState, AiAssetPanel, AiTrack, ExposureCell, RiskChip } from './AiAssetPanel';
import { AiSettingsCard } from './AiSettings';
import { ProtectedSoftwareSummary } from '../_enforce/SoftwareEnforce';
import { blobErrorMessage, saveBlob } from '@/lib/reportingExtrasApi';
import {
  aiItems, aiItemsKey, aiSettings, downloadBlockList, aiSettingsKey, APPROVAL_LABEL, approvalApplies, catLabel, isGatewayRow, isUnapproved,
  riskBand, usersLabel, type AiItem,
} from './aiApi';

export const AI_DEF: ListDef<AiItem> = {
  key: 'aireg', scope: 'AI found on your assets',
  fields: [
    { key: 'name', label: 'Tool', get: (r) => r.name },
    { key: 'version', label: 'Version', get: (r) => r.version },
    { key: 'host', label: 'Host', get: (r) => (isGatewayRow(r) ? 'AI gateway' : [r.host_name, r.host_ip]) },
    { key: 'users', label: 'Users', get: (r) => r.users },
    { key: 'models', label: 'Models', get: (r) => r.models?.map((m) => m.name) },
    { key: 'mcp', label: 'MCP servers', get: (r) => r.mcp_servers?.map((m) => m.name) },
    { key: 'ports', label: 'Listening on', get: (r) => r.listen?.map((l) => `${l.bind}:${l.port}`) },
  ],
  facets: [
    { key: 'category', label: 'Category', type: 'enum', get: (r) => catLabel(r) },
    { key: 'risk_band', label: 'Risk', type: 'enum', get: (r) => riskBand(r.risk).label },
    { key: 'approval', label: 'Approval', type: 'enum', get: (r) => (approvalApplies(r) || r.approval?.status !== 'unreviewed' ? APPROVAL_LABEL[r.approval?.status ?? 'unreviewed'] : 'Not needed') },
    { key: 'running', label: 'Running', type: 'bool', trueLabel: 'Running now', falseLabel: 'Not running', get: (r) => !!r.running },
    { key: 'exposed', label: 'Exposed to the network', type: 'bool', trueLabel: 'Reachable from the network', falseLabel: 'Not exposed', get: (r) => r.exposed },
    { key: 'unapproved', label: 'Not approved', type: 'bool', trueLabel: 'Not approved (rejected or not reviewed)', falseLabel: 'Approved, or no approval needed', get: isUnapproved },
    { key: 'has_models', label: 'Has models', type: 'bool', trueLabel: 'Has models', falseLabel: 'No models', get: (r) => (r.models?.length ?? 0) > 0 },
    { key: 'has_mcp', label: 'Has MCP servers', type: 'bool', trueLabel: 'Has MCP servers', falseLabel: 'No MCP servers', get: (r) => (r.mcp_servers?.length ?? 0) > 0 },
    { key: 'tracked', label: 'Tracked as its own asset', type: 'bool', trueLabel: 'Tracked as an asset', falseLabel: 'Not tracked', get: (r) => !!r.tracked_asset_id },
    { key: 'status', label: 'Still present', type: 'bool', trueLabel: 'Still present', falseLabel: 'No longer seen', get: (r) => r.status !== 'removed' },
    { key: 'risk', label: 'Risk score', type: 'range', get: (r) => Math.round(r.risk ?? 0) },
    { key: 'model_count', label: 'Number of models', type: 'range', get: (r) => r.models?.length ?? 0 },
  ],
};

const PAGE = 50;
const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';
const MUTED = 'text-[#94A3B8]';
const FOCUS = 'outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
const PAGER_BTN = `cursor-pointer rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-white ${FOCUS}`;

/** The item table, shared by the register and a host's AI tab (no Host column there). Default order = the API's
 *  (highest risk first); every header sorts. */
export function AiItemsTable({ rows, list, q = '', showHost = true, canEdit, canTrack, onOpen, onTracked }: {
  rows: AiItem[]; list?: ListSearch<AiItem>; q?: string; showHost?: boolean; canEdit: boolean; canTrack: boolean;
  onOpen: (r: AiItem) => void; onTracked?: () => void;
}) {
  const th = (k: string | null, label: string, cls = '', title?: string) => (
    <th className={`ix-thead px-3 py-2 ${cls}`} title={title} scope="col">{list && k ? <SortBtn list={list} k={k}>{label}</SortBtn> : label}</th>
  );
  return (
    // below the floor width the table scrolls sideways instead of crushing the action columns (1280x620 at 150%)
    <div className="overflow-x-auto">
    <table className="w-full table-fixed border-collapse" style={{ minWidth: showHost ? 740 : 680 }} data-ai-table>
      <caption className="sr-only">AI tools, runtimes and models{showHost ? ' across the inventory' : ' on this host'}. Select a name to open its details.</caption>
      {/* the register folds the users under the host; a host's own tab shows them as a column */}
      <colgroup>
        <col style={{ width: '24%' }} /><col style={{ width: '84px' }} /><col style={{ width: showHost ? '20%' : '15%' }} />
        <col /><col className="hidden lg:table-column" style={{ width: '58px' }} /><col style={{ width: '120px' }} /><col style={{ width: '124px' }} />
      </colgroup>
      <thead>
        <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
          {th('name', 'Tool')}
          {th('risk', 'Risk', '', 'AI risk 0-100: network exposure, approval, MCP tools, model source, data exposure and criticality, weighted like Risk Posture')}
          {showHost ? th('host', 'Host and users') : th('users', 'Users')}
          {th('running', 'Runtime', '', 'Running now, the address and port its API listens on, and whether other machines can reach it')}
          {th('model_count', 'Models', 'hidden text-right lg:table-cell')}
          {th('approval', 'Approval')}
          {th(null, 'Tracked as asset', '', 'Track it to give it its own asset page, linked to its host')}
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => {
          const gw = isGatewayRow(r);
          return (
            <tr key={r.id} className={`cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC] ${r.status === 'removed' ? 'opacity-60' : ''}`} onClick={() => onOpen(r)} data-ai-row={r.id}>
              <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(r); }} aria-label={`Open ${r.name}${showHost && !gw ? ` on ${r.host_name}` : ''}`}
                  className={`cursor-pointer rounded-sm border-0 bg-transparent p-0 text-left font-semibold text-[#0F172A] hover:text-[#005B96] hover:underline ${FOCUS}`}>
                  <Mark text={r.name} q={q} />
                </button>
                <span className="block text-[11px] text-[#64748B]">
                  {catLabel(r)}{r.version ? <span className="font-mono"> · {r.version}</span> : null}
                  {/* narrow screens drop the Models column: the count rides here */}
                  {r.models?.length ? <span className="lg:hidden"> · {r.models.length} model{r.models.length === 1 ? '' : 's'}</span> : null}{r.status === 'removed' ? ' · no longer seen' : ''}
                </span>
              </td>
              <td className={TD}><RiskChip score={r.risk} /></td>
              {showHost && (
                <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                  {gw ? <span className="font-medium text-[#2E63A8]" title="A route of the CAIVA AI gateway: it has no host">Gateway route</span> : (
                    <>
                      <Link href={`/assets/${r.host_asset_id}`} onClick={(e) => e.stopPropagation()} className={`font-semibold text-[#005B96] hover:underline ${FOCUS}`}><Mark text={r.host_name} q={q} /></Link>
                      {r.host_ip && <span className="ml-1.5 font-mono text-[10.5px] text-[#64748B]"><Mark text={r.host_ip} q={q} /></span>}
                      <span className="block text-[11px]"><Users r={r} q={q} /></span>
                    </>
                  )}
                </td>
              )}
              {!showHost && <td className={TD} style={{ overflowWrap: 'anywhere' }}><Users r={r} q={q} /></td>}
              <td className={TD}>
                {gw ? <span className={MUTED}>Through the gateway</span> : (
                  <span className="flex flex-col gap-0.5">
                    {r.running != null && <span className={r.running ? 'font-semibold text-[#1F7A54]' : MUTED}>{r.running ? 'Running' : 'Not running'}</span>}
                    {(r.listen?.length || r.running) ? <ExposureCell r={r} /> : r.running == null ? <span className={MUTED} title="Not a program that runs (a library, model file or configuration)">—</span> : null}
                  </span>
                )}
              </td>
              <td className={`${TD} hidden text-right tabular-nums lg:table-cell`} title={r.models?.map((m) => m.name).join(', ') || undefined}>
                {r.models?.length ? r.models.length : <span className={MUTED}>0</span>}
              </td>
              {/* the dialog is a portal, but React still bubbles its clicks to the row: stop them here */}
              <td className={TD} onClick={(e) => e.stopPropagation()}>
                <span className="flex flex-wrap items-center gap-1">
                  <AiApprovalState r={r} />
                  {r.status !== 'removed' && !gw && approvalApplies(r) && <AiApprovalButtons r={r} canEdit={canEdit} compact />}
                </span>
              </td>
              <td className={TD} onClick={(e) => e.stopPropagation()}>
                <AiTrack r={r} canTrack={canTrack} onTracked={onTracked} />
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
    </div>
  );
}

function Users({ r, q }: { r: AiItem; q: string }) {
  if (isGatewayRow(r)) return <span className={MUTED}>Gateway keys</span>;
  if (!r.users?.length) return <span className={MUTED} title="Installed for every user of the host">All users</span>;
  return <span className="text-[#475569]" title={r.users.length > 2 ? r.users.join(', ') : undefined}><Mark text={usersLabel(r.users)} q={q} /></span>;
}

/** A summary count that filters the table (click again to clear). */
function Tile({ n, label, sub, tip, icon: I, tone, on, onClick }: { n: number; label: string; sub?: string; tip: string; icon: LucideIcon; tone?: string; on: boolean; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={on} data-ai-card={label} data-count={n}
      title={`${tip} Click to ${on ? 'clear the filter' : 'list them below'}.`}
      className={`flex min-w-0 cursor-pointer flex-col items-start rounded-[11px] border px-2.5 py-1.5 text-left transition-colors hover:border-[#9cc0dd] ${FOCUS} ${on ? 'border-[#005B96] bg-[#EFF5FA] ring-1 ring-[#005B96]/30' : 'border-[#E2E5EC] bg-white'}`}>
      <span className="flex w-full items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-[.04em] text-[#64748B]">
        <I className="h-3.5 w-3.5 shrink-0" aria-hidden /><span className="truncate">{label}</span>
      </span>
      <span className="mt-0.5 flex w-full min-w-0 items-baseline gap-1.5">
        <b className="text-[19px] font-semibold leading-tight tabular-nums" style={{ color: n && tone ? tone : '#0F172A' }}>{n.toLocaleString()}</b>
        {sub && <span className="min-w-0 truncate text-[10.5px] text-[#8A95A1]">{sub}</span>}
      </span>
    </button>
  );
}

function Skeleton() {
  return (
    <div className="flex flex-col" aria-busy="true" aria-label="Loading the AI found on your assets">
      {Array.from({ length: 7 }, (_, i) => (
        <div key={i} className="flex items-center gap-4 border-b border-[#EEF1F4] px-3 py-3">
          <div className="h-3 w-[18%] animate-pulse rounded bg-[#EEF1F5]" /><div className="h-3 w-12 animate-pulse rounded-full bg-[#EEF1F5]" />
          <div className="h-3 w-[14%] animate-pulse rounded bg-[#EEF1F5]" /><div className="h-3 w-[10%] animate-pulse rounded bg-[#EEF1F5]" />
          <div className="h-3 w-[16%] animate-pulse rounded bg-[#EEF1F5]" /><div className="ml-auto h-3 w-[12%] animate-pulse rounded bg-[#EEF1F5]" />
        </div>
      ))}
    </div>
  );
}

const HOW = (
  <>
    <b>Where it comes from.</b> The CAIVA agent and credentialed agentless scans read each host (programs, processes, ports,
    model folders, MCP configs); the network probe finds AI APIs answering on open ports; the host&apos;s installed-software
    list, cloud connectors, code repository scans, network traffic and identity providers add the rest.
    <br /><br />
    <b>Exposed</b> means the tool&apos;s API listens on a network interface, not only on the machine itself, so other
    machines can call it. Most local model servers (Ollama, LM Studio and others) have no login.
    <br /><br />
    <b>MCP servers</b> (Model Context Protocol) are tools an AI assistant can call. One with shell or file access raises a
    high finding.
    <br /><br />
    <b>Approval</b> is per tool across the estate, or for one host. A tool nobody approved raises a low finding; a rejected
    one a medium finding. Libraries, model files and GPUs on a host need no approval.
    <br /><br />
    <b>Risk</b> uses the same factors and bands as Risk Posture. An item stays on its host until you track it as an asset.
  </>
);

export default function AiRegister() {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('assets:asset_inventory:edit');
  const canTrack = hasPermission('assets:asset_inventory:create');
  const canSettings = hasPermission('admin:settings:edit');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settings = useQuery({ queryKey: aiSettingsKey, queryFn: aiSettings, enabled: canSettings });
  const [removed, setRemoved] = useUrlState<string>('ai.removed', '');  // '1': also list what is no longer seen
  const scope = removed === '1' ? 'all' : 'present';
  const q = useQuery({ queryKey: [...aiItemsKey, scope], queryFn: () => aiItems(scope) });
  const all = useMemo(() => q.data?.rows ?? [], [q.data]);
  const L = useListSearch(AI_DEF, all);
  const [pick, setPick] = useUrlState<string>('ai.pick', '');
  const picked = all.find((r) => r.id === pick) ?? null;
  const [pageStr, setPage] = useUrlState<string>('ai.page', '1');
  const pages = Math.max(1, Math.ceil(L.rows.length / PAGE));
  const page = Math.min(Math.max(1, Number(pageStr) || 1), pages);
  const shown = L.rows.slice((page - 1) * PAGE, page * PAGE);
  const f = L.s.filters;
  const refresh = () => qc.invalidateQueries({ queryKey: ['ai-inventory'] });

  const c = useMemo(() => {
    const withModels = all.filter((r) => r.models?.length);
    return {
      hosts: new Set(all.filter((r) => !isGatewayRow(r)).map((r) => r.host_asset_id)).size,
      running: all.filter((r) => r.running).length,
      exposed: all.filter((r) => r.exposed).length,
      unapproved: all.filter(isUnapproved).length,
      rejected: all.filter((r) => isUnapproved(r) && r.approval?.status === 'rejected').length,
      withModels: withModels.length,
      models: withModels.reduce((n, r) => n + r.models.length, 0),
      mcp: all.filter((r) => r.mcp_servers?.length).length,
      tracked: all.filter((r) => r.tracked_asset_id).length,
    };
  }, [all]);
  const cats = useMemo(() => {
    const m = new Map<string, number>();
    all.forEach((r) => m.set(catLabel(r), (m.get(catLabel(r)) ?? 0) + 1));
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1]);
  }, [all]);
  const off = canSettings && settings.data?.ai_discovery_enabled === false;
  const [listBusy, setListBusy] = useState(false);
  const [listErr, setListErr] = useState<string | null>(null);
  const getBlockList = async () => {
    setListBusy(true);
    setListErr(null);
    try {
      saveBlob(await downloadBlockList(), 'rejected-ai-domains.csv');
    } catch (e) {
      setListErr(await blobErrorMessage(e, 'The block list could not be downloaded. Try again.'));
    } finally {
      setListBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-2 pb-3" data-ai-register>
      {off && (
        <div role="status" className="flex flex-wrap items-center gap-2 rounded-[11px] border border-[#F2D9A6] bg-[#FFFBF2] px-3 py-2 text-[12px] text-[#7A4F0C]" data-ai-discovery-off>
          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1"><b>AI discovery is off.</b> Agents, scans and the probe are not looking for AI; this list only shows what was found before.</span>
          <button type="button" onClick={() => setSettingsOpen(true)} className={`cursor-pointer rounded-[7px] border border-[#E2C17E] bg-white px-2 py-[2px] text-[11.5px] font-semibold text-[#7A4F0C] hover:bg-[#FFF5E0] ${FOCUS}`}>Open settings</button>
        </div>
      )}

      <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))' }} data-ai-cards>
        <Tile n={all.length} label="All AI" icon={Sparkles} sub={c.hosts ? `on ${c.hosts.toLocaleString()} host${c.hosts === 1 ? '' : 's'}` : undefined}
          tip="Every AI tool, runtime, library and model found." on={!L.active} onClick={L.clear} />
        <Tile n={c.exposed} label="Exposed" icon={Radio} tone="#B23A3A" sub="reachable from the network"
          tip="Its API listens on a network interface, so other machines can call it." on={f.exposed === '1'} onClick={() => L.toggle('exposed', '1')} />
        <Tile n={c.unapproved} label="Not approved" icon={ShieldAlert} tone="#9A6410" sub={c.rejected ? `${c.rejected.toLocaleString()} rejected` : 'rejected or not reviewed'}
          tip="Tools and code SDKs nobody approved yet, or that were rejected." on={f.unapproved === '1'} onClick={() => L.toggle('unapproved', '1')} />
        <Tile n={c.running} label="Running" icon={CirclePlay} sub="when last seen"
          tip="Running when an agent or scan last looked." on={f.running === '1'} onClick={() => L.toggle('running', '1')} />
        <Tile n={c.withModels} label="With models" icon={Brain} sub={`${c.models.toLocaleString()} model${c.models === 1 ? '' : 's'} in all`}
          tip="Items that hold or serve models." on={f.has_models === '1'} onClick={() => L.toggle('has_models', '1')} />
        <Tile n={c.mcp} label="MCP servers" icon={Cpu} sub="AI agent tools"
          tip="Items with MCP servers configured: tools an AI assistant can call." on={f.has_mcp === '1'} onClick={() => L.toggle('has_mcp', '1')} />
        <Tile n={c.tracked} label="Tracked" icon={Boxes} sub="as their own asset"
          tip="Items tracked as their own asset in the inventory." on={f.tracked === '1'} onClick={() => L.toggle('tracked', '1')} />
      </div>

      <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" style={{ ['--ix-pad' as string]: '14px' }}>
        <div className="ix-head flex flex-wrap items-start justify-between gap-2" style={{ margin: 0, padding: '10px 14px 8px' }}>
          <div className="min-w-0">
            <h2 className="m-0 flex items-center gap-1.5 text-[13px]">AI on your assets</h2>
            <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">Model servers, AI apps and coding tools, libraries, models and MCP servers, highest risk first.</p>
          </div>
          <div className="flex items-center gap-1">
            <HowThisWorks compact>{HOW}</HowThisWorks>
            <button type="button" onClick={getBlockList} disabled={listBusy} data-ai-block-list
              title="The web domains of the AI tools rejected for the whole organization, one per row, to block on your proxy"
              className={`inline-flex cursor-pointer items-center gap-1 rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB] disabled:opacity-60 ${FOCUS}`}>
              {listBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Download className="h-3.5 w-3.5" aria-hidden />}Download block list (CSV)
            </button>
            {canSettings && (
              <button type="button" onClick={() => setSettingsOpen(true)} data-ai-open-settings
                className={`inline-flex cursor-pointer items-center gap-1 rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB] ${FOCUS}`}>
                <Settings2 className="h-3.5 w-3.5" aria-hidden />Discovery settings
              </button>
            )}
          </div>
        </div>
        {listErr && <p role="alert" className="m-0 px-3.5 pb-2 text-[12px] text-[#B23A3A]">{listErr}</p>}
        {cats.length > 1 && (
          <div className="flex flex-wrap gap-1.5 border-b border-[#EEF1F4] px-3.5 pb-2" data-ai-categories role="group" aria-label="Filter by category">
            {cats.map(([cat, n]) => (
              <button key={cat} type="button" aria-pressed={f.category === cat} onClick={() => L.toggle('category', cat)}
                className={`cursor-pointer rounded-md border px-2 py-[2px] text-[11.5px] font-semibold ${FOCUS} ${f.category === cat ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#9cc0dd] bg-[#EFF5FA] text-[#014A81] hover:border-[#005B96]'}`}>
                {cat} <span className="font-normal tabular-nums opacity-80">{n}</span>
              </button>
            ))}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F4] px-3.5 py-2">
          <ListBar def={AI_DEF} list={L} className="min-w-0 flex-1" views="inventory.ai" />
          <label className="inline-flex cursor-pointer items-center gap-1.5 whitespace-nowrap text-[11.5px] text-[#475569]" title="Also list AI that was found before but is no longer seen">
            <input type="checkbox" checked={removed === '1'} onChange={(e) => { setRemoved(e.target.checked ? '1' : null); setPage(null); }} className="accent-[#005B96]" />
            Show no longer seen
          </label>
        </div>

        {q.isLoading ? <Skeleton /> : q.isError ? (
          <div role="alert" className="flex flex-wrap items-center gap-2 px-4 py-8 text-[12.5px] text-[#B23A3A]">
            The AI list could not be loaded.
            <button type="button" onClick={() => q.refetch()} className={`inline-flex cursor-pointer items-center gap-1 rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] ${FOCUS}`}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden />Try again
            </button>
          </div>
        ) : !all.length ? (
          <div className="flex flex-col items-center gap-1.5 px-6 py-10 text-center" data-ai-empty>
            <Sparkles className="h-6 w-6 text-[#9cc0dd]" aria-hidden />
            <p className="m-0 text-[13px] font-semibold text-[#0F172A]">{removed === '1' ? 'No AI has been found yet' : 'No AI found on your assets'}</p>
            <p className="m-0 max-w-[520px] text-[12px] text-[#64748B]">
              {off ? 'AI discovery is off, so nothing is looking. Turn it on in Discovery settings.'
                : 'AI tools appear here as the CAIVA agent reports, credentialed scans run and the network probe sweeps. Hosts with no agent and no scan credentials are not read.'}
            </p>
            <Link href="/assets?tab=inventory" className={`mt-1 text-[12px] font-semibold text-[#005B96] hover:underline ${FOCUS}`}>Go to the inventory</Link>
          </div>
        ) : (
          <div ref={L.box}>
            <AiItemsTable rows={shown} list={L} q={L.q} canEdit={canEdit} canTrack={canTrack} onOpen={(r) => setPick(r.id)} onTracked={refresh} />
            <ListEmpty def={AI_DEF} list={L} />
            {pages > 1 && (
              <nav aria-label="Pages" className="flex items-center justify-end gap-2 border-t border-[#EEF1F4] px-4 py-2 text-[11.5px] text-[#64748B]">
                <span className="tabular-nums">{((page - 1) * PAGE + 1).toLocaleString()}–{Math.min(page * PAGE, L.rows.length).toLocaleString()} of {L.rows.length.toLocaleString()}</span>
                <button type="button" disabled={page <= 1} onClick={() => setPage(String(page - 1))} className={PAGER_BTN}>‹ Previous</button>
                <span className="tabular-nums">Page {page} of {pages}</span>
                <button type="button" disabled={page >= pages} onClick={() => setPage(String(page + 1))} className={PAGER_BTN}>Next ›</button>
              </nav>
            )}
          </div>
        )}
      </div>

      {picked && (
        <RightSlidePanel isOpen onClose={() => setPick(null)} title={picked.name}
          subtitle={isGatewayRow(picked) ? `${catLabel(picked)} · AI gateway route` : `${catLabel(picked)} on ${picked.host_name}`} width="w-full max-w-2xl">
          <AiAssetPanel r={picked} canEdit={canEdit} canTrack={canTrack} onTracked={refresh} />
        </RightSlidePanel>
      )}
      {settingsOpen && canSettings && (
        <RightSlidePanel isOpen onClose={() => setSettingsOpen(false)} title="AI discovery settings" subtitle="For the whole tenant; every change is audited." width="w-full max-w-lg">
          <AiSettingsCard />
          <h3 className="m-0 mt-4 mb-2 text-[13px] font-semibold text-[#0F172A]">Protected software</h3>
          <ProtectedSoftwareSummary />
        </RightSlidePanel>
      )}
    </div>
  );
}
