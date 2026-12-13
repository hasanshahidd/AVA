'use client';

/**
 * Asset posture detail → "Connector telemetry" tile: every check / field on this asset with its source,
 * connector, value, points, share and last-seen time, grouped by the connector (or source) it comes from with
 * that connector's subtotal. A factor's record count drills into exactly the
 * connector records it was computed from (fresh ones when measured, the old ones when stale).
 */
import { Drill, TileMenu } from '@/components/interactive';
import { TEL_STATE, groupByConnector, type AssetTelemetryData, type TelFactor } from '@/lib/interactive/telemetry';
import { utc } from '@/lib/interactive/tokens';

const INK = '#0F1F2B', SEC = '#3A4653', MUTED = '#8A95A1', FAINT = '#AEB8C2', BORDER = '#E8ECEE';
const sevCol = (pct: number) => (pct >= 75 ? '#C2453F' : pct >= 50 ? '#DB7B45' : pct >= 25 ? '#E0AF33' : '#005B96');
const ago = (s?: string | null) => {
  const d = utc(s);
  if (!d) return null;
  const days = Math.floor((Date.now() - d.getTime()) / 86_400_000);
  return days <= 0 ? 'today' : days === 1 ? '1 day ago' : `${days} days ago`;
};

function Row({ f, label, assetId, name }: { f: TelFactor; label: string; assetId: number; name: string }) {
  const stale = f.state === 'stale', off = !f.enabled;
  const pct = Math.round((f.score ?? 0) * 100);
  const src = f.category_label;
  const seen = ago(f.last_seen);
  return (
    <div data-tel-factor={f.key} style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '7px 0', borderBottom: '1px solid #F4F6F7', opacity: stale || off ? 0.72 : 1 }}>
      <span style={{ flex: '0 0 230px', minWidth: 0 }}>
        <span style={{ fontSize: 12, color: SEC, fontWeight: 500, display: 'block', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{label}</span>
        <span style={{ fontSize: 9.5, color: FAINT, display: 'block', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={`${src} · ${f.share}% of ${f.connector_label} · ${f.rule}`}>{src}{f.score != null ? ` · risk ${pct}%` : ''} · share <a href="/admin/risk-scoring" title="Open Risk scoring (Connector data section)" style={{ color: 'inherit', textDecoration: 'underline dotted', textUnderlineOffset: 2 }}>{f.share}%</a></span>
      </span>
      <span style={{ flex: 1, minWidth: 56, height: 8, borderRadius: 99, background: '#F0F3F5', overflow: 'hidden', display: 'block' }}>
        <i style={{ display: 'block', height: '100%', width: `${pct}%`, background: stale || off ? FAINT : sevCol(pct), borderRadius: 99 }} />
      </span>
      <span style={{ flex: '0 0 210px', minWidth: 0, fontSize: 10.5, color: MUTED, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
        {f.count != null && f.count > 0 ? (
          <Drill entity="telemetryRecords" scope="none" filters={{ asset: String(assetId), factor: f.key, fresh: stale ? '0' : '1' }} count={f.count}
            title={`${f.label} on ${name}${stale ? ' (stale)' : ''}`} label={`Connector records behind ${f.label}`} variant="text" style={{ fontWeight: 600, color: '#014A81' }}>
            {f.count} record{f.count === 1 ? '' : 's'}
          </Drill>
        ) : null}
        {f.count != null && f.count > 0 ? ' · ' : ''}{f.value}{seen ? ` · seen ${seen}` : ''}
      </span>
      <span style={{ flex: '0 0 96px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {off ? <span style={{ fontSize: 10.5, color: FAINT }}>switched off</span>
          : f.outscored_by && !stale ? <span title={`Only the highest-scoring ${f.category_label} connector counts on an asset`} style={{ fontSize: 10, color: FAINT }}>{f.outscored_by} counts</span>
          : stale ? <span title={`Older than the ${f.fresh_days}-day freshness window: shown, not counted`} style={{ fontSize: 10, fontWeight: 700, padding: '1px 7px', borderRadius: 5, background: TEL_STATE.stale.bg, color: TEL_STATE.stale.ink }}>STALE · not counted</span>
            : <b style={{ fontSize: 12, color: f.points > 0 ? INK : FAINT, fontVariantNumeric: 'tabular-nums' }}>+{f.points}<span style={{ fontWeight: 400, fontSize: 9.5, color: FAINT }}> pts</span></b>}
      </span>
    </div>
  );
}

export default function AssetTelemetry({ assetId, name, telemetry, points }: { assetId: number; name: string; telemetry?: AssetTelemetryData; points?: number }) {
  if (!telemetry) return null;
  const shown = telemetry.factors.filter((f) => f.state !== 'not_measured');
  const missing = telemetry.factors.filter((f) => f.state === 'not_measured');
  const byCat = new Map<string, string[]>();
  for (const f of missing) byCat.set(f.category_label, [...(byCat.get(f.category_label) ?? []), f.label]);
  const records = shown.reduce((s, f) => s + (f.count ?? 0), 0);
  const sub = !telemetry.enabled ? 'switched off for this tenant · score unchanged'
    : telemetry.counted ? `adds +${points ?? telemetry.uplift} pts on top of the base score ${telemetry.base_score ?? 0} · connector score ${Math.round(telemetry.score * 100)} of 100 · connector data can add up to ${Math.round(telemetry.weight * 100)}% of the gap to 100 · it never lowers a score`
      : telemetry.state === 'stale' ? 'only stale telemetry · shown, not counted · score unchanged'
        : telemetry.state === 'measured' ? 'measured, nothing adverse counted · score unchanged'
          : 'no connected platform reports on this asset · not measured, score unchanged';
  return (
    <div data-tile data-telemetry-tile style={{ background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 14, boxShadow: '0 1px 2px rgba(16,24,40,.04)', padding: '11px 14px', marginBottom: 10 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' }}>
        <b style={{ fontSize: 12.5, flex: 'none', whiteSpace: 'nowrap' }}>Connector telemetry</b>
        <span style={{ fontSize: 10.5, color: MUTED, minWidth: 0, flex: 1 }}>{sub}</span>
        <TileMenu entity="telemetryRecords" filters={{ asset: String(assetId) }} title={`Connector records on ${name}`} />
      </div>
      <div style={{ marginTop: 7 }}>
        {groupByConnector(shown).map((g) => (
          <div key={g.label} data-tel-connector-group={g.label} style={{ marginTop: 4 }}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, padding: '4px 0 2px', borderBottom: `1px solid ${BORDER}` }}>
              <b style={{ fontSize: 11.5, color: INK, flex: 1, minWidth: 0 }}>{g.label}</b>
              <span style={{ fontSize: 10.5, color: MUTED }}>{g.factors.length} factor{g.factors.length === 1 ? '' : 's'}</span>
              <b style={{ flex: '0 0 96px', textAlign: 'right', fontSize: 11.5, color: g.points > 0 ? INK : FAINT, fontVariantNumeric: 'tabular-nums' }}>+{g.points}<span style={{ fontWeight: 400, fontSize: 9.5, color: FAINT }}> pts</span></b>
            </div>
            {g.factors.map((f) => <Row key={f.key} f={f} label={f.short} assetId={assetId} name={name} />)}
          </div>
        ))}
        {shown.length === 0 ? <div style={{ fontSize: 11.5, color: MUTED, padding: '4px 0' }}>No EDR, SIEM, identity, pentest or CMDB record matches this asset.</div> : null}
        {missing.length > 0 ? (
          <div style={{ fontSize: 10.5, color: FAINT, marginTop: 8, lineHeight: 1.6 }}>
            <b style={{ color: MUTED, fontWeight: 600 }}>Not measured (excluded, never counted as safe):</b>{' '}
            {Array.from(byCat.entries()).map(([c, labels]) => `${c}: ${labels.join(', ').toLowerCase()}`).join(' · ')}
          </div>
        ) : null}
        {records > 0 ? (
          <div style={{ fontSize: 10.5, color: MUTED, marginTop: 6 }}>
            <Drill entity="telemetryRecords" scope="none" filters={{ asset: String(assetId) }} title={`Connector records on ${name}`} label="All connector records on this asset" variant="text" style={{ fontWeight: 600, color: '#014A81' }}>All connector records on this asset →</Drill>
          </div>
        ) : null}
      </div>
    </div>
  );
}
