'use client';

/*
 * SoftwarePanel — asset-detail "Software" tab, restyled to the mint-teal
 * record-page mock (asset-record-mocks/Software.html: summary + category
 * breakdown, search/filter row, installed-software table).
 *
 * PRESENTATION ONLY. Same props, same data sources (the
 * ['asset-detected-software', assetId] and ['asset-software-identifiers', assetId]
 * queries), same mutation (remove identifier), same capabilities (a visible
 * "Track as asset" button per row opens SoftwareSetupDrawer — components/assets/TrackSoftware;
 * a tracked row links "Asset #N"; every row can be tracked (only a missing permission is said); permission-gated
 * identifier removal, loading/empty states, every GuideMarker) as the prior
 * panel — only the render changed.
 *
 * Honest substitutions where the mock assumes data the backend doesn't have:
 *   - The mock's per-row "Category" column and its "By category" breakdown use
 *     a fixed taxonomy (Browser/Database/Developer tools/…) with no backing
 *     field on a detected-software entry — a collected entry is only ever
 *     {name, version, publisher, source} (see agentless_inventory.py). The
 *     breakdown below instead uses the REAL, already-computed
 *     `security_posture.categories` (security_classifier.py) and its labels;
 *     the per-row column shows the real collection `source`
 *     (agent/registry/scan/…) instead of a fabricated category chip.
 *   - The mock's "First seen"/"Last seen" columns don't exist server-side
 *     either; that table space is used for the real "Tracked separately"
 *     promoted-status pill + the row's click-through affordance — both real
 *     behavior carried over from the previous panel.
 *   - The mock's "Nessus · 2026-08-25" scan byline is demo flavor text; the
 *     real subtext uses `security_posture.computed_at` when present and is
 *     omitted otherwise, instead of inventing a scan tool/date.
 *   - The search box + two filter dropdowns are new, but are plain
 *     client-side filters over the already-fetched inventory — no new
 *     endpoint or query key.
 */

import { useEffect, useMemo, useState } from 'react';
import { ListBar, useListSearch, type ListDef } from '@/lib/interactive/cardSearch';

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { X, ShieldCheck, ShieldAlert } from 'lucide-react';
import { assetsApi, softwareIdentifiersApi } from '@/lib/api';
import { GuideMarker, useGuide } from '@/components/guide';
import { TrackSoftware, toSetupEntry } from '@/components/assets/TrackSoftware';
import { AiBadge } from '../../_ai/AiAssetPanel';
import { usePermissions } from '@/hooks/usePermissions';
import { swCatLabel, swCategoryOf } from '../_card-defs';
import { ACTION_LABEL, ACTION_TONE, BLOCK_LABEL, ENFORCE_PERMISSION, enforceAsset, enforceKeys, softwareKey, type AssetItem } from '../../_enforce/enforceApi';
import { KIND_LABEL, SoftwareEnforceDialog, type EnforceTarget } from '../../_enforce/SoftwareEnforce';
import { reviewHref } from '../../_ai/aiApi';

/* eslint-disable @typescript-eslint/no-explicit-any */

/* ── mint-teal tokens, matching Software.html exactly ── */
const AC = '#005B96';
const AC_STRONG = '#014A81';
const AC_SOFT = '#EFF5FA';
const BLUE = '#2E63A8';
const BLUE_BG = '#E9F1FB';
const VIOLET = '#6A54C9';
const VIOLET_BG = '#EEEBFA';
const RED = '#B23A3A';
const RED_BG = '#FBEAEA';
const AMBER = '#9A6410';
const GREEN = '#1F7A54';
const GREEN_BG = '#E7F5EE';
const INK = '#0F1F2B';
const SEC = '#3A4653';
const MUTED = '#8A95A1';
const FAINT = '#AEB8C2';
const BORDER = '#E8ECEE';
const BORDER2 = '#F0F3F5';

const CARD = 'bg-white border border-[#E8ECEE] rounded-[15px] shadow-[0_1px_2px_rgba(16,24,40,.04)]';
const CH = 'flex items-center gap-2.5 px-4 py-[13px] border-b border-[#F0F3F5]';

const TH: React.CSSProperties = {
  textAlign: 'left', padding: '9px 14px', fontSize: 9.5, letterSpacing: '.04em',
  textTransform: 'uppercase', color: MUTED, fontWeight: 600,
  background: '#FAFBFC', borderBottom: `1px solid ${BORDER}`, whiteSpace: 'nowrap',
};
const selStyle: React.CSSProperties = {
  height: 33, borderRadius: 10, padding: '0 10px', fontSize: 12, color: SEC, fontFamily: 'inherit',
};

// Real security-posture categories (security_classifier.py) — same labels the
// prior panel used, now driving the mock's "By category" breakdown.
const CAT_COLORS = [AC, BLUE, VIOLET, AMBER, GREEN, RED, FAINT];

const SOURCE_STYLES: Record<string, { bg: string; fg: string }> = {
  agent: { bg: AC_SOFT, fg: AC_STRONG },
  registry: { bg: BLUE_BG, fg: BLUE },
  listening_process: { bg: VIOLET_BG, fg: VIOLET },
  scan: { bg: '#F1F4F6', fg: '#6B7787' },
};
function sourceStyle(s: string) {
  return SOURCE_STYLES[s] ?? SOURCE_STYLES.scan;
}
/** How this entry is checked for CVEs (detected-software `cve_match`). */
const CVE_MATCH: Record<string, { label: string; title: string; bg: string; fg: string }> = {
  matched: { label: 'Checked', title: 'Known product: its version is checked against published CVEs when this asset is scanned', bg: GREEN_BG, fg: GREEN },
  packages: { label: 'Checked', title: "Checked against the Linux distribution's own security data when this asset is scanned", bg: GREEN_BG, fg: GREEN },
  not_matched: { label: 'Not matched', title: 'We cannot tell for sure which product or version this is, so it is not checked for CVEs. No CVEs here does not mean it has none.', bg: '#FDF3E3', fg: AMBER },
};
function prettySource(s: string) {
  return s.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

function Empty({ text, hint }: { text: string; hint?: string }) {
  return (
    <div className="text-center border border-dashed" style={{ padding: '20px 16px', borderRadius: 10, borderColor: BORDER, background: '#FAFBFC' }}>
      <div style={{ fontSize: 13, color: MUTED, fontWeight: 500 }}>{text}</div>
      {hint && <div style={{ fontSize: 11.5, color: FAINT, marginTop: 5 }}>{hint}</div>}
    </div>
  );
}

/* ─── security posture (derived from installed-software inventory) ──────── */

function PostureSignal({ present, label, products, stopped = [] }: { present: boolean; label: string; products: string[]; stopped?: string[] }) {
  return (
    <div
      className="flex-1"
      style={{
        minWidth: 160, padding: '12px 14px', borderRadius: 12,
        border: `1px solid ${present ? BORDER : '#F1C6C6'}`,
        background: present ? '#fff' : RED_BG,
      }}
    >
      <div style={{ fontSize: 11, color: MUTED }}>{label}</div>
      <div className="flex items-center" style={{ gap: 8, marginTop: 6 }}>
        {present
          ? <ShieldCheck className="h-4 w-4 flex-shrink-0" strokeWidth={2} style={{ color: GREEN }} />
          : <ShieldAlert className="h-4 w-4 flex-shrink-0" strokeWidth={2} style={{ color: RED }} />}
        <span style={{ fontSize: 14, fontWeight: 700, color: present ? INK : RED }}>
          {present ? 'Present' : stopped.length ? 'Present but stopped' : 'Not detected'}
        </span>
      </div>
      {(products.length > 0 || stopped.length > 0) && (
        <div style={{ marginTop: 7, fontSize: 12, color: SEC }}>{(products.length ? products : stopped.map((p) => `${p} (stopped)`)).join(', ')}</div>
      )}
    </div>
  );
}

function SecurityPostureCard({ posture }: { posture: any }) {
  if (!posture) return null;
  const protectedHost = !!posture.endpoint_protected;
  const av: string[] = posture.antivirus_products ?? [];
  const edr: string[] = posture.edr_products ?? [];

  return (
    <div className={CARD}>
      <div className={CH}>
        {protectedHost
          ? <ShieldCheck className="h-4 w-4 flex-shrink-0" strokeWidth={1.8} style={{ color: GREEN }} />
          : <ShieldAlert className="h-4 w-4 flex-shrink-0" strokeWidth={1.8} style={{ color: RED }} />}
        <h4 className="flex-1" style={{ fontSize: 12.5, fontWeight: 600, color: INK }}>Security posture</h4>
        <span className="font-semibold whitespace-nowrap" style={{
          fontSize: 10.5, padding: '2px 8px', borderRadius: 6,
          background: protectedHost ? GREEN_BG : RED_BG, color: protectedHost ? GREEN : RED,
        }}>
          {protectedHost ? 'Protected' : 'Unprotected'}
        </span>
      </div>
      <div className="px-[18px] py-[14px]">
        {!protectedHost && (
          <div className="flex items-center" style={{
            gap: 9, marginBottom: 14, padding: '10px 13px', borderRadius: 10,
            background: RED_BG, border: '1px solid #F1C6C6', color: RED, fontSize: 12.5, fontWeight: 600,
          }}>
            <ShieldAlert className="h-4 w-4 flex-shrink-0" strokeWidth={2} />
            No antivirus or EDR detected on this host.
          </div>
        )}
        <div className="flex flex-wrap" style={{ gap: 12 }}>
          <PostureSignal present={!!posture.has_antivirus} label="Antivirus" products={av} />
          <PostureSignal present={!!posture.has_edr} label="EDR / XDR" products={edr} stopped={posture.edr_stopped ?? []} />
        </div>
      </div>
    </div>
  );
}

/* ─── panel ────────────────────────────────────────────────────────────── */

// The detected-software endpoint reads the host's full package list and matches
// every entry against CIS benchmarks in ONE request, so a 1000+-package host can
// take several seconds. A bare "Loading…" read as a frozen/broken page — this
// climbing bar (NProgress style: no true %, it eases toward 90% and the whole
// block unmounts when data lands) makes it clear the page is working.
function SoftwareLoadingBar() {
  const [pct, setPct] = useState(8);
  useEffect(() => {
    const t = setInterval(() => setPct((p) => (p >= 90 ? p : p + Math.max(0.5, (90 - p) * 0.07))), 220);
    return () => clearInterval(t);
  }, []);
  return (
    <div className="px-5 py-8">
      <div style={{ fontSize: 13, color: '#334155', fontWeight: 600, marginBottom: 4 }}>Loading installed software…</div>
      <div style={{ fontSize: 11.5, color: MUTED, marginBottom: 12, maxWidth: 520 }}>
        Reading this host&apos;s full package inventory and matching it against CIS benchmarks. Large hosts (1000+ packages) can take a few seconds — the page is working, not stuck.
      </div>
      <div style={{ height: 6, background: '#eef1f3', borderRadius: 99, overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${Math.round(pct)}%`, background: '#28578f', borderRadius: 99, transition: 'width 0.22s ease' }} />
      </div>
      <div className="tabular-nums" style={{ fontSize: 10.5, color: FAINT, marginTop: 6 }}>{Math.round(pct)}%</div>
    </div>
  );
}

/** What the Software tab's search looks through. */
const SOFTWARE_LIST: ListDef<any> = {
  key: 'software', scope: 'software installed on this asset',
  fields: [
    { key: 'name', label: 'Name', get: (s) => s.name ?? s.product }, { key: 'version', label: 'Version', get: (s) => s.version },
    { key: 'publisher', label: 'Publisher', get: (s) => s.publisher ?? s.vendor }, { key: 'source', label: 'Source', get: (s) => s.source ?? 'scan' },
  ],
  facets: [
    { key: 'source', label: 'Source', type: 'enum', get: (s) => s.source ?? 'scan' },
    { key: 'publisher', label: 'Publisher', type: 'enum', get: (s) => s.publisher ?? s.vendor },
    { key: 'tracked', label: 'Tracked as its own asset', type: 'bool', trueLabel: 'Tracked as its own asset', falseLabel: 'Not tracked as an asset', get: (s) => !!s.promoted_asset_id },
    { key: 'cve_match', label: 'CVE check', type: 'enum', get: (s) => CVE_MATCH[s.cve_match]?.label },
    { key: 'no_version', label: 'Version missing', type: 'bool', trueLabel: 'Software with no version recorded', falseLabel: 'Software with a version', get: (s) => !s.version },
  ],
};

export default function SoftwarePanel({
  assetId,
  canEdit,
  peers,
  hostName,
  hostIp,
}: {
  assetId: number;
  canEdit?: boolean;
  peers?: any[];
  hostName?: string;
  hostIp?: string;
}) {
  const qc = useQueryClient();
  const { enabled: guideEnabled } = useGuide();
  const { hasPermission } = usePermissions();
  const canTrack = hasPermission('assets:asset_inventory:create');
  const canEnforce = hasPermission(ENFORCE_PERMISSION);
  const enforce = useQuery({ queryKey: enforceKeys.asset(assetId), queryFn: () => enforceAsset(assetId), refetchInterval: 30_000 });
  const enforceOf = useMemo(() => new Map((enforce.data ?? []).map((x) => [x.target_key, x])), [enforce.data]);
  const [enforcing, setEnforcing] = useState<EnforceTarget | null>(null);

  const detected = useQuery({
    queryKey: ['asset-detected-software', assetId],
    queryFn: async () => (await assetsApi.getDetectedSoftware(assetId)).data as any,
  });
  const identifiers = useQuery({
    queryKey: ['asset-software-identifiers', assetId],
    queryFn: async () => (await softwareIdentifiersApi.list(assetId)).data,
  });

  // The endpoint returns { asset_id, inventory: [...] }. We were only looking
  // for `software`/`items`, so this tab reported "0 detected" on every asset
  // that actually had software. Real bug, not cosmetic.
  const items: any[] = Array.isArray(detected.data)
    ? detected.data
    : (detected.data?.inventory ?? detected.data?.software ?? detected.data?.items ?? []);
  const posture = Array.isArray(detected.data) ? null : (detected.data?.security_posture ?? null);
  const ids = identifiers.data ?? [];

  // Search + filters over the installed software of this asset, in the URL (?c.software.*).
  const itemsKey = detected.dataUpdatedAt;
  const stableItems = useMemo(() => items, [itemsKey]);   // eslint-disable-line react-hooks/exhaustive-deps
  const catOf = useMemo(() => swCategoryOf(posture), [posture]);
  const softwareList = useMemo<ListDef<any>>(() => (catOf.size ? { ...SOFTWARE_LIST, facets: [{ key: 'category', label: 'Category', type: 'enum', get: (s: any) => catOf.get(String(s.name ?? '')) }, ...(SOFTWARE_LIST.facets ?? [])] } : SOFTWARE_LIST), [catOf]);
  const L = useListSearch(softwareList, stableItems);
  const publishers = useMemo(() => Array.from(new Set(stableItems.map((x: any) => x.publisher ?? x.vendor).filter(Boolean))), [stableItems]);   // "Unique publishers" tile
  const filtered = L.rows;
  const shown = Math.min(filtered.length, 200);
  // a summary count shows its packages: the full list below, filters cleared
  const showList = () => { L.clear(); document.getElementById('asset-software-list')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  // a category count shows just that category's packages (when the posture names them)
  const showCategory = (cat: string) => { if (!catOf.size) return showList(); L.setS({ q: '', matchOn: L.s.matchOn, filters: { category: swCatLabel(cat) } }); document.getElementById('asset-software-list')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };

  const cats: Record<string, number> = posture?.categories ?? {};
  const catEntries = Object.entries(cats).sort((a, b) => (b[1] as number) - (a[1] as number));
  const lastUpdated: string | null = posture?.computed_at ? String(posture.computed_at).slice(0, 10) : null;

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['asset-software-identifiers', assetId] });
    qc.invalidateQueries({ queryKey: ['asset-detected-software', assetId] });
    qc.invalidateQueries({ queryKey: ['assets', assetId, 'detected-software'] });
    qc.invalidateQueries({ queryKey: ['assets', assetId, 'ip-peers'] });
    qc.invalidateQueries({ queryKey: ['asset-detail', assetId] });
    qc.invalidateQueries({ queryKey: ['software-register'] });
  };
  const removeId = useMutation({
    mutationFn: (identifierId: number) => softwareIdentifiersApi.delete(assetId, identifierId),
    onSuccess: refresh,
  });

  /** Already promoted to its own asset? Prefer the inventory's promoted_asset_id;
      fall back to matching a co-located peer by name. */
  const promoted = (s: any) => {
    if (s.promoted_asset_id) return true;
    const name = String(s.name ?? s.product ?? '').toLowerCase();
    if (!name) return false;
    return (peers ?? []).some((p: any) => String(p.name ?? '').toLowerCase().includes(name));
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14, fontFamily: 'var(--font-poppins), Poppins, system-ui, sans-serif', fontSize: 13.5, color: INK }}>

      {/* ===== SUMMARY + CATEGORY BREAKDOWN (Software.html: .stats + .catbar) ===== */}
      <div className={CARD} style={{ overflow: 'hidden' }}>
        {detected.isLoading ? (
          <SoftwareLoadingBar />
        ) : items.length === 0 ? (
          <div className="px-5 py-6">
            <Empty text="No software recorded for this asset yet." hint="Software is captured during a CIS scan or an agent heartbeat. Run a scan from the Compliance tab to populate this." />
          </div>
        ) : (
          <>
            <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(150px,1fr))' }}>
              <div className="px-[18px] py-[14px]" style={{ borderRight: `1px solid ${BORDER2}` }}>
                <span style={{ fontSize: 11, color: MUTED }}>Installed packages</span>
                <b className="tabular-nums" style={{ display: 'block', fontSize: 21, fontWeight: 600, marginTop: 3 }}><button type="button" onClick={showList} title="Show every installed package in the list below" style={{ border: 0, background: 'none', padding: 0, font: 'inherit', color: 'inherit', cursor: 'pointer', textDecoration: 'underline dotted', textUnderlineOffset: 3 }}>{items.length}</button></b>
                {lastUpdated && <span style={{ display: 'block', fontSize: 10.5, color: FAINT, marginTop: 2 }}>detected-software scan · {lastUpdated}</span>}
              </div>
              <div className="px-[18px] py-[14px]" style={{ borderRight: `1px solid ${BORDER2}` }}>
                <span style={{ fontSize: 11, color: MUTED }}>Unique publishers</span>
                <b className="tabular-nums" style={{ display: 'block', fontSize: 21, fontWeight: 600, marginTop: 3 }}><button type="button" onClick={showList} title="Show the packages below (filter them by publisher with Filters)" style={{ border: 0, background: 'none', padding: 0, font: 'inherit', color: 'inherit', cursor: 'pointer', textDecoration: 'underline dotted', textUnderlineOffset: 3 }}>{publishers.length}</button></b>
                <span style={{ display: 'block', fontSize: 10.5, color: FAINT, marginTop: 2 }}>across all detected packages</span>
              </div>
              <div className="px-[18px] py-[14px]">
                <span style={{ fontSize: 11, color: MUTED }}>Categories</span>
                <b className="tabular-nums" style={{ display: 'block', fontSize: 21, fontWeight: 600, marginTop: 3 }}><button type="button" onClick={showList} title="Show the installed packages below" style={{ border: 0, background: 'none', padding: 0, font: 'inherit', color: 'inherit', cursor: 'pointer', textDecoration: 'underline dotted', textUnderlineOffset: 3 }}>{catEntries.length}</button></b>
                <span style={{ display: 'block', fontSize: 10.5, color: FAINT, marginTop: 2 }}>see breakdown below</span>
              </div>
            </div>

            {catEntries.length > 0 && (
              <div className="px-[18px] py-[14px]" style={{ borderTop: `1px solid ${BORDER2}` }}>
                <div style={{ fontSize: 11, color: MUTED, marginBottom: 8 }}>By category</div>
                <div className="flex overflow-hidden rounded-full" style={{ height: 9, background: BORDER2 }}>
                  {catEntries.map(([cat, n], i) => (
                    <span key={cat} style={{ width: `${((n as number) / items.length) * 100}%`, background: CAT_COLORS[i % CAT_COLORS.length] }} />
                  ))}
                </div>
                <div className="flex flex-wrap" style={{ gap: '11px 16px', marginTop: 11 }}>
                  {catEntries.map(([cat, n], i) => (
                    <span key={cat} className="inline-flex items-center" style={{ gap: 6, fontSize: 11.5, color: SEC }}>
                      <i className="inline-block rounded-sm" style={{ width: 7, height: 7, background: CAT_COLORS[i % CAT_COLORS.length] }} />
                      {swCatLabel(cat)} · <b style={{ color: INK, fontWeight: 600 }}><button type="button" onClick={() => showCategory(cat)} title={`Show the ${swCatLabel(cat)} packages below`} style={{ border: 0, background: 'none', padding: 0, font: 'inherit', color: 'inherit', cursor: 'pointer', textDecoration: 'underline dotted', textUnderlineOffset: 3 }}>{n as number}</button></b>
                    </span>
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {items.length > 0 && (
        <>
          {/* ===== SEARCH / FILTER ROW ===== */}
          <div className="flex flex-wrap items-center" style={{ gap: 8 }}>
            <ListBar def={SOFTWARE_LIST} list={L} className="flex-1" views="asset.software" />
          </div>

          {/* ===== INSTALLED SOFTWARE TABLE ===== */}
          <div id="asset-software-list" className={CARD} style={{ overflow: 'hidden' }}>
            <div className={CH}>
              <h4 className="flex-1" style={{ fontSize: 12.5, fontWeight: 600, color: INK }}>Installed software</h4>
              <GuideMarker id="asset.swIntro" n={1} />
            </div>
            {filtered.length === 0 ? (
              <div className="px-5 py-6"><Empty text="No software matches your filters." /></div>
            ) : (
              <>
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', }}>
                    <thead>
                      <tr>
                        {['Name', 'Version', 'Publisher', 'Source', 'CVE check', 'Tracked as asset', 'On this PC'].map((h, i) => (
                          <th key={h || i} style={TH}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {filtered.slice(0, 200).map((s: any, i: number) => {
                        const key = s.software_key ?? s.key;
                        // tracked only by a co-located peer's name (no back-link id): say so, nothing to set up
                        const peerOnly = !s.promoted_asset_id && promoted(s);
                        const src = s.source ?? 'scan';
                        const srcStyle = sourceStyle(src);
                        return (
                          <tr
                            key={i}
                            className="hover:bg-[#F7FBFA]"
                            style={{ borderBottom: `1px solid ${BORDER2}` }}
                          >
                            <td style={{ padding: '8px 14px', minWidth: 170, fontSize: 11.8, fontWeight: 600, color: INK, overflowWrap: 'anywhere' }}>{s.name ?? s.product ?? '—'}{s.ai_key && <AiBadge />}</td>
                            <td className="font-mono" style={{ padding: '8px 14px', fontSize: 11.5, color: SEC, overflowWrap: 'anywhere' }}>{s.version ?? '—'}</td>
                            <td style={{ padding: '8px 14px', fontSize: 11.8, color: SEC, overflowWrap: 'anywhere' }}>{s.publisher ?? s.vendor ?? '—'}</td>
                            <td style={{ padding: '8px 14px' }}>
                              <span className="inline-flex items-center rounded-md font-semibold whitespace-nowrap" style={{ fontSize: 10.5, padding: '2px 8px', background: srcStyle.bg, color: srcStyle.fg }}>
                                {prettySource(src)}
                              </span>
                            </td>
                            <td style={{ padding: '8px 14px' }}>
                              {CVE_MATCH[s.cve_match] ? (
                                <span className="inline-flex items-center rounded-md font-semibold whitespace-nowrap" title={CVE_MATCH[s.cve_match].title} style={{ fontSize: 10.5, padding: '2px 8px', background: CVE_MATCH[s.cve_match].bg, color: CVE_MATCH[s.cve_match].fg }}>
                                  {CVE_MATCH[s.cve_match].label}
                                </span>
                              ) : '—'}
                            </td>
                            <td style={{ padding: '8px 14px', minWidth: 150 }}>
                              {peerOnly ? (
                                <span className="inline-flex items-center rounded-md font-semibold whitespace-nowrap" title="An asset at this address carries this software's name" style={{ fontSize: 10.5, padding: '2px 8px', background: GREEN_BG, color: GREEN }}>Own asset</span>
                              ) : (
                                <TrackSoftware
                                  t={{ hostId: assetId, hostName, hostIp, softwareKey: key ? String(key) : null, name: s.name ?? s.product ?? String(key ?? ''), version: s.version ?? undefined,
                                    trackedAssetId: s.promoted_asset_id ?? null, loginPending: !!s.login_pending, agentConnected: !!s.agent_connected, entry: key ? toSetupEntry(s) : undefined }}
                                  canTrack={canTrack}
                                  onDone={refresh}
                                />
                              )}
                            </td>
                            <td style={{ padding: '8px 14px', minWidth: 140 }}>
                              <EnforceCell item={enforceOf.get(softwareKey(String(s.name ?? ''), s.publisher))} aiKey={s.ai_key}
                                onReject={canEnforce && s.name ? () => setEnforcing({ name: String(s.name), publisher: s.publisher, asset: { id: assetId, name: hostName ?? null } }) : undefined} />
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <div className="flex items-center justify-between flex-wrap" style={{ gap: 10, padding: '11px 16px', fontSize: 11, color: MUTED }}>
                  <span><b className="tabular-nums" style={{ color: SEC }}>{shown}</b> of <b className="tabular-nums" style={{ color: SEC }}>{items.length}</b> installed packages shown</span>
                  <span>Sourced from the detected-software inventory{lastUpdated ? ` · updated ${lastUpdated}` : ''}</span>
                </div>
                <p style={{ margin: 0, padding: '0 16px 14px', fontSize: 11.3, color: FAINT, lineHeight: 1.55 }}>
                  {items.length > shown && <><b>Showing first {shown} of {items.length}.</b>{' '}</>}
                  Software is inventoried against this machine until you track it: &ldquo;Track as asset&rdquo; sets it up
                  as a separate asset (with credentials when its CIS benchmark needs them). We do not
                  track end-of-life dates per package, so no EOL flag is shown — that would be a guess.
                  <GuideMarker id="asset.swPromote" n={2} className="ml-1.5" />
                </p>
              </>
            )}
          </div>
        </>
      )}

      <SecurityPostureCard posture={posture} />

      {/* ===== SOFTWARE IDENTIFIERS (CPE/PURL) — real feature, not shown in the mock ===== */}
      <div className={CARD}>
        <div className={CH}>
          <h4 className="flex-1" style={{ fontSize: 12.5, fontWeight: 600, color: INK }}>Software identifiers</h4>
          <GuideMarker id="asset.swCpe" n={3} />
        </div>
        <div className="px-[18px] py-[14px]">
          {ids.length === 0 ? (
            <Empty text="No identifiers recorded." hint="Promote a detected package to an identifier to make it vulnerability-matchable." />
          ) : (
            <div className="flex flex-col" style={{ gap: 7 }}>
              {ids.map((x: any) => (
                <div key={x.id} className="flex items-center border border-[#E8ECEE] bg-[#FAFBFC]" style={{ gap: 10, padding: '9px 12px', borderRadius: 9 }}>
                  <span className="uppercase font-semibold" style={{ fontSize: 10.5, padding: '2px 8px', borderRadius: 6, background: BLUE_BG, color: BLUE }}>{x.identifier_type}</span>
                  <span className="font-mono truncate" style={{ fontSize: 12, color: INK, minWidth: 0 }}>{x.identifier}</span>
                  <span style={{ marginLeft: 'auto', fontSize: 12, color: FAINT, flex: 'none' }}>{x.source ?? '—'}</span>
                  {canEdit && (
                    <button
                      onClick={() => removeId.mutate(x.id)}
                      title="Remove identifier — this package will stop being CVE-matchable"
                      className="hover:opacity-70"
                      style={{ background: 'none', border: 'none', cursor: 'pointer', color: FAINT, padding: 2, flex: 'none' }}
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
          {guideEnabled && (
            <div className="flex" style={{ marginTop: 12, gap: 10, fontSize: 11.5, color: FAINT }}>
              <span>How a CVE gets linked automatically: <GuideMarker id="asset.swMatching" n={4} className="mx-1" /> and why a precise version matters: <GuideMarker id="asset.swVersion" n={5} className="ml-1" /></span>
            </div>
          )}
        </div>
      </div>
      {enforcing && <SoftwareEnforceDialog target={enforcing} onClose={() => setEnforcing(null)} />}
    </div>
  );
}

const CHIP = 'inline-flex items-center rounded-md font-semibold whitespace-nowrap';

/** What applies to this software on this PC (protected, rejected, kept stopped, the newest stop or check) and the
 *  Reject button (assets:software_enforcement:enforce). AI tools are decided on the AI pages. */
function EnforceCell({ item, aiKey, onReject }: { item?: AssetItem; aiKey?: string; onReject?: () => void }) {
  if (aiKey) return <a href={reviewHref(aiKey)} className="text-[11px] font-semibold text-[#005B96] hover:underline">Decide on the AI page</a>;
  if (item?.protected) return <span className={`${CHIP} bg-[#F1F4F6] text-[#64748B]`} style={{ fontSize: 10.5, padding: '2px 8px' }} title={item.protected}>Protected</span>;
  const chips: [string, string, string | null][] = [];
  if (item?.decision?.status === 'rejected') chips.push([item.decision.keep_stopped ? 'Rejected, keep stopped' : 'Rejected', 'bg-[#FBEAEA] text-[#B23A3A]', item.decision.reason]);
  if (item?.block) chips.push([BLOCK_LABEL[item.block.state] ?? item.block.state, 'bg-[#FCEEE4] text-[#A4511F]', item.block.detail]);
  if (item?.action) chips.push([`${KIND_LABEL[item.action.kind].replace(/^./, (c) => c.toUpperCase())}: ${ACTION_LABEL[item.action.state]}`, ACTION_TONE[item.action.state], item.action.detail]);
  return (
    <span className="flex flex-wrap items-center gap-1" data-sw-enforce-cell>
      {chips.map(([label, tone, title]) => <span key={label} className={`${CHIP} ${tone}`} style={{ fontSize: 10.5, padding: '2px 8px' }} title={title ?? undefined}>{label}</span>)}
      {onReject && (
        <button type="button" onClick={onReject} title={item && !item.exact ? 'No install folder was recorded for it on this PC: it can be rejected, but not stopped.' : 'Reject it, stop it, or allow it again'}
          className="cursor-pointer rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[2px] text-[11px] font-semibold text-[#334155] hover:bg-[#F6F7FB]" data-sw-reject>
          {item?.decision ? 'Change…' : 'Reject…'}
        </button>
      )}
    </span>
  );
}
