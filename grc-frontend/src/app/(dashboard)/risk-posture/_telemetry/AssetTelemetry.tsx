'use client';

/**
 * Asset posture detail: the two telemetry cards that sit side by side.
 *   ConnectedTelemetryCard  what connected platforms (EDR, SIEM, identity, pentest, CMDB...) report on this asset,
 *                           grouped by connector with its subtotal. A connector opens its page on the asset; a record
 *                           count opens exactly the records it was computed from (fresh when measured, old when stale).
 *   AiGovernanceCard        all ten CAIVA AI governance checks, clean ones included, each opening its evidence
 *                           (filtered to this PC wherever that page can filter by PC).
 * Both link to Administration > Risk scoring, where these readings are switched on and weighted.
 */
import Link from 'next/link';
import type { CSSProperties, ReactNode } from 'react';
import { Drill, TileMenu } from '@/components/interactive';
import { TEL_STATE, groupByConnector, type AssetTelemetryData, type TelFactor } from '@/lib/interactive/telemetry';

const INK = '#0F1F2B', SEC = '#3A4653', MUTED = '#6B7787', FAINT = '#AEB8C2', BORDER = '#E8ECEE', LINK = '#014A81';
const SETTINGS = '/admin/risk-scoring?tab=scoring';
const AI_CAT = 'ai_usage';
const card: CSSProperties = { background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 14, boxShadow: '0 1px 2px rgba(16,24,40,.04)', padding: '10px 14px', minWidth: 0, display: 'flex', flexDirection: 'column' };
const row: CSSProperties = { display: 'flex', alignItems: 'center', gap: 8, padding: '4px 0', borderBottom: '1px solid #F4F6F7', fontSize: 12, textDecoration: 'none', color: SEC };
const ellipsis: CSSProperties = { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' };
const sumPts = (fs: TelFactor[]) => Math.round(fs.reduce((s, f) => s + (f.enabled && f.state === 'measured' ? f.points || 0 : 0), 0) * 10) / 10;

/** Where each AI governance check's evidence lives (pc = this PC's asset id). */
const pcPanel = (pc: number) => `/ai/observability?tab=pcs&pc=${pc}`;                   // keys, AI traffic and gateway calls of this PC
const pcHits = (pc: number) => `/ai/observability?tab=dashboard&host=${pc}&range=30d`;   // policy hits on this PC, last 30 days
const pcAi = (pc: number) => `/assets/${pc}?tab=ai`;                                     // AI tools on this PC: approval, listening, MCP
const HITS = 'policy hits on this PC (AI Observability, 30 days)';
const AI_CHECKS: { key: string; label: string; href: ((pc: number) => string) | null; where: string }[] = [
  { key: 'approval', label: 'AI tools not approved', href: pcAi, where: 'the AI tab of this PC' },
  { key: 'keys', label: 'AI provider keys on the PC', href: pcPanel, where: 'keys on this PC (AI Observability > PCs)' },
  { key: 'data_leak', label: 'Sensitive data sent to AI in prompts', href: pcHits, where: HITS },
  { key: 'risky_tool', label: 'Risky AI tool or command runs', href: pcHits, where: HITS },
  { key: 'exposure', label: 'AI programs listening on the network', href: pcAi, where: 'the AI tab of this PC' },
  { key: 'mcp_capability', label: 'AI agent tools (MCP) with shell or file access', href: pcAi, where: 'the AI tab of this PC' },
  { key: 'gateway_bypass', label: 'AI traffic going around the CAIVA gateway', href: pcPanel, where: 'AI traffic of this PC (AI Observability > PCs)' },
  { key: 'unapproved_service', label: 'AI services contacted that are not approved', href: pcHits, where: HITS },
  { key: 'gateway_blocks', label: 'Gateway blocks and refused keys', href: pcPanel, where: 'AI gateway calls of this PC (AI Observability > PCs)' },
  { key: 'unscanned', label: 'AI content not scanned', href: pcHits, where: HITS },
];

function Shell({ title, pts, sub, settings, menu, children }: { title: string; pts?: number; sub: string; settings: string; menu?: ReactNode; children: ReactNode }) {
  return (
    <div data-tile style={card}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
        <b style={{ fontSize: 13, color: INK, flex: 1, minWidth: 0, ...ellipsis }}>{title}</b>
        {pts != null ? <b style={{ fontSize: 13, color: pts > 0 ? INK : FAINT, fontVariantNumeric: 'tabular-nums' }}>+{pts}<span style={{ fontWeight: 400, fontSize: 11, color: FAINT }}> pts</span></b> : null}
        <Link href={settings} title="Open Risk scoring settings" style={{ fontSize: 11.5, fontWeight: 600, color: LINK, textDecoration: 'none' }}>Settings</Link>
        {menu}
      </div>
      <div style={{ fontSize: 11.5, color: MUTED, marginTop: 1 }}>{sub}</div>
      <div style={{ marginTop: 6 }}>{children}</div>
    </div>
  );
}

function Pts({ f }: { f: TelFactor }) {
  if (!f.enabled) return <span style={{ fontSize: 11, color: FAINT, whiteSpace: 'nowrap' }}>not counted</span>;
  if (f.state === 'stale') return <span title={`Older than ${f.fresh_days} days: shown, not counted`} style={{ fontSize: 11, fontWeight: 600, padding: '0 6px', borderRadius: 5, whiteSpace: 'nowrap', background: TEL_STATE.stale.bg, color: TEL_STATE.stale.ink }}>old · not counted</span>;
  return <b style={{ fontSize: 12, color: f.points > 0 ? INK : FAINT, fontVariantNumeric: 'tabular-nums' }}>+{f.points}</b>;
}

/** Connected platforms' readings on this asset (AI usage has its own card). */
export function ConnectedTelemetryCard({ assetId, name, telemetry }: { assetId: number; name: string; telemetry?: AssetTelemetryData }) {
  if (!telemetry) return null;
  const mine = telemetry.factors.filter((f) => f.category !== AI_CAT);
  const shown = mine.filter((f) => f.state !== 'not_measured');
  const missing = Array.from(new Set(mine.filter((f) => f.state === 'not_measured').map((f) => f.category_label)));
  const sub = !telemetry.enabled ? 'Switched off for your organization: not counted.'
    : shown.length === 0 ? 'No connected platform reports on this asset yet.'
      : shown.some((f) => f.enabled && f.state === 'measured' && f.points > 0) ? 'What connected platforms report here, and the points it adds.'
        : 'Reported, nothing risky found: score unchanged.';
  return (
    <Shell title="Connected telemetry" pts={telemetry.enabled ? sumPts(mine) : undefined} sub={sub} settings={SETTINGS}
      menu={<TileMenu entity="telemetryRecords" filters={{ asset: String(assetId) }} title={`Connector records on ${name}`} />}>
      <div data-telemetry-tile>
        {groupByConnector(shown).map((g) => (
          <div key={g.label} data-tel-connector-group={g.label}>
            <Link href={`/assets/${assetId}?tab=overview&a.ov=c:${encodeURIComponent(g.factors[0]?.connector ?? '')}`} title={`Open what ${g.label} reports for this asset`}
              style={{ ...row, fontWeight: 600, color: INK, borderBottom: `1px solid ${BORDER}` }}>
              <span style={{ flex: 1, minWidth: 0, ...ellipsis }}>{g.label} <span style={{ color: FAINT, fontWeight: 400 }}>›</span></span>
              <span style={{ fontVariantNumeric: 'tabular-nums', color: g.points > 0 ? INK : FAINT }}>+{g.points}</span>
            </Link>
            {g.factors.map((f) => (
              <div key={f.key} data-tel-factor={f.key} style={{ ...row, paddingLeft: 10, opacity: f.state === 'stale' || !f.enabled ? 0.75 : 1 }} title={`${f.source} · ${f.rule}`}>
                <span style={{ flex: '0 1 auto', minWidth: 0, ...ellipsis }}>{f.short}</span>
                <span style={{ flex: 1, minWidth: 0, fontSize: 11.5, color: MUTED, ...ellipsis }}>
                  {f.count != null && f.count > 0 ? (
                    <Drill entity="telemetryRecords" scope="none" filters={{ asset: String(assetId), factor: f.key, fresh: f.state === 'stale' ? '0' : '1' }} count={f.count}
                      title={`${f.label} on ${name}${f.state === 'stale' ? ' (old)' : ''}`} label={`Connector records behind ${f.label}`} variant="text" style={{ fontWeight: 600, color: LINK }}>
                      {f.count} record{f.count === 1 ? '' : 's'}
                    </Drill>
                  ) : null}
                  {f.count != null && f.count > 0 && f.value ? ' · ' : ''}{f.value}
                </span>
                <Pts f={f} />
              </div>
            ))}
          </div>
        ))}
        {shown.length === 0 ? (
          <div style={{ fontSize: 12, color: MUTED, padding: '2px 0' }}>
            No EDR, SIEM, identity, pentest or CMDB record matches this asset. <Link href="/admin/connectors" style={{ color: LINK, fontWeight: 600, textDecoration: 'none' }}>Connectors</Link>
          </div>
        ) : null}
        {missing.length > 0 ? (
          <div style={{ fontSize: 11.5, color: MUTED, marginTop: 6 }} title="Not measured is left out of the score, never counted as safe">
            Not measured here: {missing.join(', ')}
          </div>
        ) : null}
      </div>
    </Shell>
  );
}

/** Whether CAIVA AI governance has any reading on this asset (a PC with AI use); a server or website has none. */
export const hasAiData = (t?: AssetTelemetryData) => !!t && (t.by_category?.[AI_CAT] ?? 'not_measured') !== 'not_measured';

/** "How this score is made": main score (Internal or EASM) + connector data + AI governance = final, with the four
 *  weights of Risk scoring. The same line on the asset's Risk Posture page and its Risk & Controls tab. */
export function ScoreMakeup({ score, telemetry, external }: { score: number | null | undefined; telemetry?: AssetTelemetryData; external: boolean }) {
  if (!telemetry || score == null) return null;
  const main = telemetry.base_score ?? score;
  const conn = telemetry.enabled ? sumPts(telemetry.factors.filter((f) => f.category !== AI_CAT)) : 0;
  const ai = sumPts(telemetry.factors.filter((f) => f.category === AI_CAT));
  const w = (n?: number) => (n == null ? '' : ` · weight ${Math.round(n)}`);
  const part = (label: string, value: string, sub: string, key: string) => (
    <span data-makeup={key} style={{ display: 'inline-flex', flexDirection: 'column', padding: '4px 10px', borderRadius: 8, background: '#F6F8FA', minWidth: 0 }}>
      <b style={{ fontSize: 13, color: INK, fontVariantNumeric: 'tabular-nums' }}>{value}</b>
      <span style={{ fontSize: 11, color: MUTED, whiteSpace: 'nowrap' }}>{label}{sub}</span>
    </span>
  );
  const op = (s: string) => <span aria-hidden style={{ fontSize: 15, color: FAINT, fontWeight: 600 }}>{s}</span>;
  return (
    <div data-score-makeup style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
      <span style={{ fontSize: 11.5, fontWeight: 600, color: SEC, marginRight: 2 }}>How this score is made</span>
      {part(external ? 'Main score (EASM)' : 'Main score (Internal)', String(Math.round(main * 10) / 10), w(telemetry.main_weight), 'main')}
      {op('+')}
      {part('Connector data', `+${conn}`, telemetry.enabled ? w(telemetry.connector_weight) : ' · off', 'connector')}
      {!external ? <>{op('+')}{part('AI governance', `+${ai}`, w(telemetry.ai_weight), 'ai')}</> : null}
      {op('=')}
      {part('Final score', String(Math.round(score * 10) / 10), '', 'final')}
      <Link href="/admin/risk-scoring" title="Open Risk scoring: the weights and the formula (Guide)" style={{ fontSize: 11.5, fontWeight: 600, color: LINK, textDecoration: 'none', marginLeft: 4 }}>Weights &amp; formula →</Link>
    </div>
  );
}

/** All ten CAIVA AI governance checks on this PC, found or not, each opening its evidence. */
export function AiGovernanceCard({ assetId, telemetry }: { assetId: number; telemetry?: AssetTelemetryData }) {
  if (!telemetry) return null;
  const ai = telemetry.factors.filter((f) => f.category === AI_CAT);
  const byKey = new Map(ai.map((f) => [f.factor, f]));
  // a check the server adds later still shows, without a link (its source as the tooltip)
  const checks = [...AI_CHECKS, ...ai.filter((f) => !AI_CHECKS.some((c) => c.key === f.factor)).map((f) => ({ key: f.factor, label: f.label, href: null, where: f.source }))];
  const found = (f?: TelFactor): f is TelFactor => !!f && f.state !== 'not_measured' && (f.score ?? 0) > 0;
  const nFound = checks.filter((c) => found(byKey.get(c.key))).length;
  // AI governance has its own weight in Risk scoring (the connector data switch does not turn it off)
  const off = (telemetry.ai_weight ?? 20) <= 0 || (ai.length > 0 && ai.every((f) => !f.enabled));
  const sub = off ? 'Switched off in Risk scoring: shown, not counted.'
    : nFound === 0 ? `All ${checks.length} checks: nothing found on this PC.`
      : `${nFound} of ${checks.length} checks found something. Click a check to see it.`;
  return (
    <Shell title="CAIVA AI governance" pts={off ? undefined : sumPts(ai)} sub={sub} settings={`${SETTINGS}&ai=1`}>
      <div data-ai-checks>
        {checks.map((c) => {
          const f = byKey.get(c.key);
          const hit = found(f);
          const tip = `${f ? `${f.rule} · ` : ''}${c.href ? `Opens ${c.where}` : `Source: ${c.where}`}`;
          const body = (
            <>
              <i aria-hidden style={{ width: 7, height: 7, borderRadius: '50%', flex: 'none', background: hit ? (f.state === 'stale' ? '#F59E0B' : '#C2453F') : '#D5DCE2' }} />
              <span style={{ flex: 1, minWidth: 0, ...ellipsis }}>
                <span style={{ color: hit ? INK : MUTED, fontWeight: hit ? 500 : 400 }}>{f?.label ?? c.label}</span>
                {hit && f.value ? <span style={{ color: MUTED, fontSize: 11.5 }}> · {f.value}</span> : null}
              </span>
              {hit ? <Pts f={f} /> : <span style={{ fontSize: 11.5, color: FAINT, whiteSpace: 'nowrap' }}>Nothing found</span>}
            </>
          );
          return c.href
            ? <Link key={c.key} href={c.href(assetId)} title={tip} data-ai-check={c.key} style={row}>{body}</Link>
            : <div key={c.key} title={tip} data-ai-check={c.key} style={row}>{body}</div>;
        })}
      </div>
    </Shell>
  );
}
