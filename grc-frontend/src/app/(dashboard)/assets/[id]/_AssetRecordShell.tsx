'use client';

/**
 * Asset-record shell (Redesign kit): breadcrumb top bar + 300px sticky rail
 * (identity / security snapshot / ownership / quick actions) + main column
 * (mint-teal tab bar + the active tab's content as children). Data comes from
 * the page: `asset` + `overviewData` (buildOverviewData) — no new fetches.
 */

import Link from 'next/link';
import { BackLink } from '@/components/interactive/BackLink';
import { AiApprovalButtons, ApprovalChip, ExposureCell } from '../_ai/AiAssetPanel';
import '../inventory-redesign.css'; // .inv2 tokens (Poppins, mint-teal)

type Sig = { label?: string; value?: string; text?: string; tone?: string };

const toneColor = (t?: string) =>
  t === 'ok' || t === 'good' || t === 'green' ? '#1F7A54'
  : t === 'warn' || t === 'amber' ? '#9A6410'
  : t === 'bad' || t === 'crit' || t === 'red' || t === 'danger' ? '#B23A3A'
  : '#0F1F2B';

const CHIP = (bg: string, fg: string): React.CSSProperties => ({ display: 'inline-flex', alignItems: 'center', borderRadius: 999, padding: '2px 8px', fontSize: 10, fontWeight: 600, background: bg, color: fg });
const CARD: React.CSSProperties = { background: '#fff', border: '1px solid #E8ECEE', borderRadius: 15, boxShadow: '0 1px 2px rgba(16,24,40,.04)' };
const CHEAD: React.CSSProperties = { display: 'flex', alignItems: 'center', padding: '10px 14px', borderBottom: '1px solid #F0F3F5' };
const KV: React.CSSProperties = { display: 'flex', justifyContent: 'space-between', gap: 10, fontSize: 11.5, padding: '5px 0', borderBottom: '1px solid #F4F6F7' };
const RAILLINK: React.CSSProperties = { textAlign: 'left', background: 'none', border: 0, color: '#3A4653', fontSize: 11.5, fontWeight: 500, padding: '4px 4px', cursor: 'pointer', borderRadius: 6 };

// Globe — the identity avatar for an external (EASM / domain) asset, in place of
// the internal type/device icon.
const GLOBE = (
  <svg width={24} height={24} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18" /></svg>
);

// ── Dynamic header badges — derived from live fields, not the static stored
// defaults (every discovered asset was literally "infrastructure / active"). ──
const cap = (s?: string) => (!s ? '' : s.charAt(0).toUpperCase() + s.slice(1));
const toneChip = (tone: string): React.CSSProperties =>
  tone === 'ok' ? CHIP('#E7F5EE', '#1F7A54')
  : tone === 'warn' ? CHIP('#FBF2DF', '#9A6410')
  : tone === 'bad' ? CHIP('#FBEAEA', '#B23A3A')
  : CHIP('#F1F4F6', '#6B7787');

const PK_LABEL: Record<string, string> = { server: 'Server', database: 'Database', network: 'Network device', cloud: 'Cloud', identity: 'Identity', cluster: 'Cluster', storage: 'Storage', hypervisor: 'Hypervisor', workstation: 'Workstation' };
// Real type from the backend-computed platform_kind, else inferred from the OS
// fingerprint, else the stored asset_type — never a bare hardcoded "infrastructure".
function assetTypeLabel(a: any): string {
  const pk = (a?.platform_kind || '').toString().toLowerCase();
  const os = `${a?.os_normalized || ''} ${a?.os_family || ''}`.toLowerCase();
  // agent and agentless both send platform_kind "server" for any OS host: a Windows 10/11 or macOS PC is a workstation
  if (pk === 'server' && /windows[- ]1[01]|windows[- ][78]\b|macos|mac os|darwin/.test(os) && !/server/.test(os)) return 'Workstation';
  if (PK_LABEL[pk]) return PK_LABEL[pk];
  if (/ios|nx-os|junos|routeros|cisco|fortinet|network/.test(os)) return 'Network device';
  if (/esxi|vmware|hyper-v|proxmox/.test(os)) return 'Hypervisor';
  if (/windows server|ubuntu|debian|centos|rhel|red hat|\blinux\b|server/.test(os)) return 'Server';
  if (/windows 1[01]|windows 7|windows 8|macos|mac os/.test(os)) return 'Workstation';
  if (a?.asset_role) return cap(a.asset_role);
  return cap(a?.asset_type) || 'Asset';
}
// Liveness from last_seen_at, with lifecycle overriding (a decommissioned box is
// not "active" however recently it was seen). tone drives the chip colour.
function livenessBadge(a: any): { label: string; tone: 'ok' | 'warn' | 'muted' } {
  const lc = `${a?.lifecycle_state || ''} ${a?.status || ''}`.toLowerCase();
  if (/decommiss|retire/.test(lc)) return { label: 'Decommissioned', tone: 'muted' };
  if (/\binactive\b/.test(lc)) return { label: 'Inactive', tone: 'muted' };
  const t = a?.last_seen_at ? new Date(a.last_seen_at).getTime() : NaN;
  if (!Number.isFinite(t)) return { label: 'Not seen', tone: 'muted' };
  const days = (Date.now() - t) / 86400000;
  if (days <= 7) return { label: 'Active', tone: 'ok' };
  if (days <= 30) return { label: `Idle ${Math.round(days)}d`, tone: 'warn' };
  return { label: `Dormant ${Math.round(days)}d`, tone: 'warn' };
}
// Criticality band + its computed score, so it reads as a real value not a static
// word. The backend sets criticality = score_to_bucket(criticality_score) when the
// scoring inputs exist. Null when neither band nor score is set (shows nothing).
function criticalityBadge(a: any): { label: string; tone: string } | null {
  const band = (a?.criticality || '').toString().toLowerCase();
  const score = typeof a?.criticality_score === 'number' ? a.criticality_score : null;
  if (!band && score == null) return null;
  const label = (cap(band) || 'Scored') + (score != null ? ` · ${score.toFixed(1)}` : '');
  const tone = band === 'critical' || band === 'high' ? 'bad' : (band === 'medium' || band === 'moderate') ? 'warn' : 'ok';
  return { label, tone };
}

export default function AssetRecordShell({
  asset, overviewData, displayName, sections, activeTab, onTab, tabCounts,
  canEdit, canDelete, getIcon, onAssessRisk, assessing, onEdit, onLifecycle,
  onCisScans, onRiskPosture, onRunSurfacePentest, onDelete, children, search, software,
}: any) {
  const signals: Sig[] = Array.isArray(overviewData?.security?.signals) ? overviewData.security.signals : [];
  // External (EASM / domain) asset: warm brown/amber identity + globe, an
  // "External posture" rail, a "Rescan domain" primary. Internal assets are
  // untouched. Single source of truth = the mapper's isOutsideOnly flag.
  const external = !!overviewData?.external;
  // a software asset (tracked from a host): its kind, and a "Runs on" card instead of the host's security snapshot
  const typeLabel = software?.label || assetTypeLabel(asset);
  const live = livenessBadge(asset);
  const crit = (asset?.criticality || '').toString();
  const critBadge = criticalityBadge(asset);
  const idline = overviewData?.header?.idline || asset?.description || asset?.ip_address || '';
  // a tracked AI item: its facts are written to platform_properties.ai only once it is tracked
  const ai = asset?.platform_properties?.ai;

  return (
    <div className="inv2" data-one-window style={{ margin: '-16px', background: '#F4F6F7', height: 'calc(100vh - 48px)', overflow: 'hidden', display: 'flex', flexDirection: 'column', position: 'relative' }}>
      {/* slim back link — the global top bar now carries the breadcrumb, so no second bar */}
      <div style={{ padding: '10px 18px 0' }}>
        <BackLink fallback="/assets?tab=inventory" fallbackLabel="Inventory register" style={{ fontSize: 11.5, color: '#8A95A1' }} />
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '280px minmax(0,1fr)', gap: 16, padding: '10px 18px 14px', alignItems: 'stretch', flex: 1, minHeight: 0 }}>
        {/* ── LEFT RAIL ── */}
        <aside style={{ display: 'flex', flexDirection: 'column', gap: 11, minWidth: 0, minHeight: 0, overflowY: 'auto', paddingRight: 2 }}>
          {/* identity */}
          {/* flexShrink 0 on every rail card: at 1366×768 the rail is short and flex shrank the identity card under the next one (V4 F38) */}
          <div style={{ ...CARD, overflow: 'hidden', flexShrink: 0 }}>
            <div style={{ height: 62, background: external ? 'linear-gradient(120deg,#B45309,#8A4A0F)' : 'linear-gradient(120deg,#005B96,#014A81)' }} />
            <div style={{ padding: '0 14px 14px', marginTop: -24 }}>
              <div style={{ width: 46, height: 46, borderRadius: 12, background: '#fff', border: '3px solid #fff', boxShadow: '0 3px 8px rgba(16,24,40,.12)', display: 'grid', placeItems: 'center', color: external ? '#9A6410' : '#2E63A8' }}>{external ? GLOBE : (getIcon ? getIcon(asset?.asset_type) : null)}</div>
              <div style={{ fontSize: 15.5, fontWeight: 600, marginTop: 8, letterSpacing: '-.01em', color: '#0F1F2B', wordBreak: 'break-word' }}>{displayName}</div>
              {idline && <div style={{ fontSize: 10.5, color: '#8A95A1', marginTop: 3 }}>{idline}</div>}
              <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 9 }}>
                {external ? (
                  <>
                    {critBadge && <span style={toneChip(critBadge.tone)}>{critBadge.label}</span>}
                    <span style={toneChip(live.tone)}>{live.label}</span>
                    <span style={CHIP('#E9F1FB', '#2E63A8')}>External · EASM</span>
                    {asset?.asset_type === 'third_party' && <span style={CHIP('#F1F4F6', '#6B7787')}>Third-Party</span>}
                    {asset?.internet_facing && <span style={CHIP('#FBEAEA', '#B23A3A')}>Internet-facing</span>}
                    {asset?.cde_environment && <span style={CHIP('#EEEBFA', '#6A54C9')}>PCI scope</span>}
                  </>
                ) : (
                  <>
                    {typeLabel && <span style={CHIP('#E9F1FB', '#2E63A8')}>{typeLabel}</span>}
                    <span style={toneChip(live.tone)}>{live.label}</span>
                    {critBadge && <span style={toneChip(critBadge.tone)}>{critBadge.label}</span>}
                    {asset?.cde_environment && <span style={CHIP('#EEEBFA', '#6A54C9')}>PCI scope</span>}
                  </>
                )}
              </div>
              <div style={{ display: 'flex', gap: 6, marginTop: 12 }}>
                <button type="button" onClick={onAssessRisk} disabled={assessing} style={{ flex: 1, height: 36, borderRadius: 9, border: '1px solid #005B96', background: '#005B96', color: '#ffffff', fontSize: 13, fontWeight: 700, letterSpacing: 0.2, cursor: 'pointer', opacity: assessing ? 0.6 : 1 }}>{assessing ? (external ? 'Rescanning…' : 'Assessing…') : (external ? 'Rescan domain' : 'Assess risk')}</button>
                {canEdit && <button type="button" onClick={onEdit} style={{ height: 30, padding: '0 12px', borderRadius: 9, border: '1px solid #E8ECEE', background: '#fff', color: '#3A4653', fontSize: 11.5, fontWeight: 600, cursor: 'pointer' }}>Edit</button>}
              </div>
            </div>
          </div>

          {software && (
            <div style={{ ...CARD, flexShrink: 0 }} data-runs-on={software.runs_on.id}>
              <div style={CHEAD}><h4 style={{ fontSize: 12, fontWeight: 600, margin: 0 }}>Runs on</h4></div>
              <div style={{ padding: '5px 14px 10px' }}>
                <div style={KV}><span style={{ color: '#8A95A1' }}>Host</span><b style={{ fontWeight: 600 }}><Link href={`/assets/${software.runs_on.id}`} style={{ color: '#005B96' }}>{software.runs_on.name}</Link></b></div>
                {software.runs_on.ip && <div style={KV}><span style={{ color: '#8A95A1' }}>Host IP</span><b style={{ fontWeight: 600, fontFamily: 'ui-monospace,Consolas,monospace' }}>{software.runs_on.ip}</b></div>}
                {software.runs_on.os && <div style={KV}><span style={{ color: '#8A95A1' }}>Host OS</span><b style={{ fontWeight: 600, textAlign: 'right' }}>{software.runs_on.os}</b></div>}
                <p style={{ fontSize: 11, color: '#8A95A1', margin: '6px 0 0' }}>The host’s hardware and security telemetry are on its page.</p>
              </div>
            </div>
          )}

          {ai && (
            <div style={{ ...CARD, flexShrink: 0 }} data-ai-child={ai.key}>
              <div style={CHEAD}><h4 style={{ fontSize: 12, fontWeight: 600, margin: 0 }}>AI approval and exposure</h4></div>
              <div style={{ padding: '5px 14px 10px' }}>
                <div style={KV}><span style={{ color: '#8A95A1' }}>Approval</span><ApprovalChip status={ai.approval?.status} conditions={ai.approval?.conditions} /></div>
                {ai.approval?.conditions && <div style={KV}><span style={{ color: '#8A95A1' }}>Conditions</span><b style={{ fontWeight: 600, textAlign: 'right' }}>{ai.approval.conditions}</b></div>}
                <div style={KV}><span style={{ color: '#8A95A1' }}>Running</span><b style={{ fontWeight: 600 }}>{ai.running ? 'Yes' : 'No'}</b></div>
                <div style={KV}><span style={{ color: '#8A95A1' }}>Listening on</span><span style={{ textAlign: 'right' }}><ExposureCell r={{ listen: ai.listen ?? [], exposed: !!ai.exposed }} /></span></div>
                <div style={{ ...KV, borderBottom: 0 }}><span style={{ color: '#8A95A1' }}>Models</span><b style={{ fontWeight: 600 }}>{Array.isArray(ai.models) ? ai.models.length : 0}</b></div>
                {canEdit && ai.key && (
                  <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
                    <AiApprovalButtons canEdit={canEdit} r={{ key: ai.key, name: ai.name || displayName, host_asset_id: asset?.parent_asset_id, host_name: software?.runs_on?.name, approval: ai.approval }} />
                  </div>
                )}
              </div>
            </div>
          )}

          {/* security snapshot / external posture (from real overview signals) */}
          {!software && signals.length > 0 && (
            <div style={{ ...CARD, flexShrink: 0 }}>
              <div style={CHEAD}><h4 style={{ fontSize: 12, fontWeight: 600, margin: 0 }}>{external ? 'External posture' : 'Security snapshot'}</h4></div>
              <div style={{ padding: '5px 14px 10px' }}>
                {signals.map((s, i) => (
                  <div key={i} style={KV}><span style={{ color: '#8A95A1' }}>{s.label}</span><b style={{ fontWeight: 600, textAlign: 'right', color: toneColor(s.tone) }}>{(s as any).href ? <Link href={(s as any).href} title={`${s.label}: open the list`} style={{ color: 'inherit' }}>{s.value ?? s.text ?? ''}</Link> : (s.value ?? s.text ?? '')}</b></div>
                ))}
              </div>
            </div>
          )}

          {/* ownership (real asset fields only) */}
          <div style={{ ...CARD, flexShrink: 0 }}>
            <div style={CHEAD}><h4 style={{ fontSize: 12, fontWeight: 600, margin: 0 }}>Ownership</h4></div>
            <div style={{ padding: '5px 14px 10px' }}>
              <div style={KV}><span style={{ color: '#8A95A1' }}>Owner</span><b style={{ fontWeight: 600, color: asset?.owner_name ? '#0F1F2B' : '#AEB8C2' }}>{asset?.owner_name || 'Not set'}</b></div>
              {asset?.ip_address && !software && <div style={KV}><span style={{ color: '#8A95A1' }}>IP address</span><b style={{ fontWeight: 600, fontFamily: 'ui-monospace,Consolas,monospace' }}>{asset.ip_address}</b></div>}
              <div style={KV}><span style={{ color: '#8A95A1' }}>Criticality</span><b style={{ fontWeight: 600 }}>{critBadge?.label || crit || '—'}</b></div>
              <div style={KV}><span style={{ color: '#8A95A1' }}>Last seen</span><b style={{ fontWeight: 600, color: live.tone === 'ok' ? '#1F7A54' : '#3A4653' }}>{asset?.last_seen_at ? `${live.label} · ${new Date(asset.last_seen_at).toLocaleDateString()}` : live.label}</b></div>
              {asset?.lifecycle_state && <div style={{ ...KV, borderBottom: 0 }}><span style={{ color: '#8A95A1' }}>Lifecycle</span><b style={{ fontWeight: 600 }}>{asset.lifecycle_state}</b></div>}
            </div>
          </div>

          {/* quick actions */}
          <div style={{ ...CARD, flexShrink: 0 }}>
            <div style={{ padding: '8px 10px', display: 'flex', flexDirection: 'column', gap: 3 }}>
              <button type="button" onClick={onCisScans} style={RAILLINK}>CIS scans →</button>
              <button type="button" onClick={onRiskPosture} style={RAILLINK}>Risk posture →</button>
              {onRunSurfacePentest && <button type="button" onClick={onRunSurfacePentest} style={RAILLINK} title="Launch an unauthenticated pentest against this surface asset — no credentials">Run surface pentest →</button>}
              {canEdit && <button type="button" onClick={onLifecycle} style={RAILLINK}>Change lifecycle →</button>}
              {canDelete && <button type="button" onClick={onDelete} style={{ ...RAILLINK, color: '#B23A3A' }}>Delete asset</button>}
            </div>
          </div>
        </aside>

        {/* ── MAIN ── */}
        <div style={{ minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
          {search}
          <div style={{ ...CARD, display: 'flex', flexWrap: 'nowrap', overflowX: 'auto', overflowY: 'hidden', scrollbarWidth: 'thin', gap: 2, padding: '0 8px', marginBottom: 12 }}>{/* owner 2026-12-07: one line; the rest scrolls sideways */}
            {(sections || []).map((s: any) => {
              const active = activeTab === s.id;
              const count = tabCounts?.[s.id];
              const urgent = s.id === 'vulnerabilities' || s.id === 'alerts';
              return (
                <button key={s.id} type="button" onClick={() => onTab(s.id)} style={{ flex: 'none', height: 40, padding: '0 11px', border: 0, background: 'none', fontSize: 12, fontWeight: active ? 600 : 500, color: active ? '#014A81' : '#6B7787', borderBottom: active ? '2px solid #005B96' : '2px solid transparent', display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap', cursor: 'pointer', marginBottom: -1 }}>
                  {s.label}
                  {count != null && count > 0 && <span style={{ fontSize: 9.5, fontWeight: 700, background: urgent ? '#FBEAEA' : '#EEF1F3', color: urgent ? '#B23A3A' : '#6B7787', borderRadius: 999, padding: '1px 6px' }}>{count}</span>}
                </button>
              );
            })}
          </div>
          {/* the one region of the page that scrolls: the active tab */}
          <div data-asset-scroll style={{ flex: 1, minHeight: 0, overflowY: 'auto', paddingRight: 2, position: 'relative' }}>{children}</div>
        </div>
      </div>
    </div>
  );
}
