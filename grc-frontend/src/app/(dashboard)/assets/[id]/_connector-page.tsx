'use client';

/*
 * One connected connector's page on an asset (a telemetry tab next to Hardware / Software / Security).
 * Built from the connector's field template: every template field (reported or not) grouped and A-Z,
 * what counts in Risk Posture, the alerts it reported for this asset, and everything the vendor sent.
 * The backend returns a page only while the connector is connected. For a tenant admin every template field
 * also links to Administration > Risk scoring with this connector open and that field ticked ("Use in Risk Posture").
 */

import React, { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { connectorsApi, type ConnectorAssetPage, type ConnectorPageField } from '@/lib/api';
import { useToast } from '@/components/ui/ToastProvider';
import { ConnectorLogo } from '@/components/integrations/ConnectorLogo';
import { clockTime, intervalLabel } from '@/components/integrations/autoSync';
import { CARD, MONO, Card, Row, Muted } from './_telemetry-cards';
import { telemetryApi } from '@/lib/interactive/telemetry';

const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

export function fmt(v: unknown): string | null {
  if (v === null || v === undefined || v === '') return null;
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  if (Array.isArray(v)) return v.length ? v.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ') : null;
  if (typeof v === 'object') return JSON.stringify(v);
  const s = String(v);
  if (ISO.test(s)) { const d = new Date(s); if (!isNaN(d.getTime())) return d.toLocaleString(); }
  return s;
}

const riskTone = (f: ConnectorPageField) => (f.risk == null ? undefined : f.risk >= 0.75 ? 'bad' : f.risk > 0 ? 'warn' : 'ok');
const SEV: Record<string, string> = { critical: '#8f1d1d', high: '#b23a3a', medium: '#9a6410', low: '#28578f', informational: '#6b7787', info: '#6b7787' };

function Stat({ label, value, sub }: { label: string; value: React.ReactNode; sub?: string }) {
  return (
    <div className="flex-1 min-w-[120px] px-3 py-1.5 border-r border-[#f0f3f5] last:border-r-0">
      <div className="text-[10px] text-[#8a95a1] whitespace-nowrap">{label}</div>
      <div className={'text-[15px] font-bold leading-tight mt-0.5 text-[#0f1f2b] ' + MONO}>{value}</div>
      {sub && <div className="text-[9.5px] text-[#aeb8c2] mt-0.5">{sub}</div>}
    </div>
  );
}

function SyncButton({ page }: { page: ConnectorAssetPage }) {
  const { toast } = useToast();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      await connectorsApi.sync(page.connection.id);
      toast({ title: `${page.label} sync started`, message: 'It runs in the background; reload this page in a minute to see the new data.' });
    } catch {
      toast({ title: `${page.label} sync could not start`, message: 'Check the connection on the Connectors page.', type: 'error' });
    } finally {
      setBusy(false);
    }
  };
  return (
    <button type="button" onClick={run} disabled={busy}
      className="text-[12px] font-semibold text-white bg-[#005B96] hover:bg-[#014A81] disabled:opacity-60 rounded-lg px-3 py-1.5 whitespace-nowrap">
      {busy ? 'Starting…' : `Sync ${page.label}`}
    </button>
  );
}

/** The field's label, plus (admins only) a link that opens Administration > Risk scoring with this field ticked. */
function FieldLabel({ page, f, canTune, children }: { page: ConnectorAssetPage; f: ConnectorPageField; canTune: boolean; children?: React.ReactNode }) {
  return (
    <span className="group">
      {f.label}{children}
      {canTune && f.template !== false ? (
        <Link href={`/admin/risk-scoring?addField=${encodeURIComponent(`${page.provider}:${f.key}`)}`} data-use-in-risk={f.key}
          title={`Count ${page.label}: ${f.label} in the Risk Posture score (opens Risk scoring)`}
          className="ml-1.5 text-[10px] font-semibold text-[#005B96] opacity-0 group-hover:opacity-100 focus:opacity-100 hover:underline">
          Use in Risk Posture
        </Link>
      ) : null}
    </span>
  );
}

/** "Auto-sync every 15 min · next 11:30 · last 11:15 ✓" (read-only; Administrators set timers on the Connectors page). */
function AutoSyncLine({ page }: { page: ConnectorAssetPage }) {
  const a = page.connection.auto_sync;
  if (!a || a.interval_minutes == null) return null;
  const last = a.last_sync_at ? <> · last {clockTime(a.last_sync_at)} {a.last_ok === false ? <span className="text-[#b23a3a]" title={a.last_status || 'failed'}>✗</span> : a.last_ok ? <span className="text-[#1f7a54]">✓</span> : null}</> : null;
  return (
    <span className="text-[11px] text-[#6b7787] whitespace-nowrap" data-auto-sync title="Set on the Connectors page (Administrators)">
      {a.interval_minutes === 0 ? 'Auto-sync off' : <>Auto-sync every {intervalLabel(a.interval_minutes)} · next {clockTime(a.next_sync_at)}</>}
      {last}
    </span>
  );
}

export function ConnectorPage({ page }: { page: ConnectorAssetPage }) {
  // can_edit = Administrator, the same rule PUT /risk-posture/telemetry/config enforces
  const tune = useQuery({ queryKey: ['risk-telemetry.config'], queryFn: telemetryApi.config, retry: false, staleTime: 60_000 });
  const canTune = !!tune.data?.can_edit;
  // a field's share of this connector's score, from the saved Risk scoring settings (null = not counted)
  const items = tune.data?.config.categories[page.category]?.sources?.[page.provider]?.items;
  const shareOf = (key: string) => { const e = items?.[`${page.provider}__${key}`]; return e?.enabled ? e.share : null; };
  const risk = page.groups.find((g) => g.title === 'Risk and protection');
  const rest = page.groups.filter((g) => g !== risk);
  const notReported = `not reported by ${page.label}`;
  return (
    <div className="flex flex-col gap-2.5">
      <div className={CARD}>
        <div className="flex items-center gap-3 px-3.5 pt-3 pb-2">
          <ConnectorLogo provider={page.provider} label={page.label} size={36} />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 flex-wrap">
              <h3 className="m-0 text-[14px] font-bold text-[#0f1f2b]">{page.label}</h3>
              <span className="text-[10.5px] font-semibold uppercase tracking-wide text-[#28578f] bg-[#e7f0f8] border border-[#cfe0f0] rounded-md px-1.5 py-[1px]">{page.category}</span>
              <span className="text-[10.5px] font-semibold text-[#1f7a54] bg-[#e7f5ee] border border-[#bfe3cf] rounded-md px-1.5 py-[1px]">Connected</span>
            </div>
            <div className="text-[11px] text-[#6b7787] mt-0.5">
              Connection <b className="font-semibold text-[#3a4653]">{page.connection.name}</b>
              {page.record_id && <> · record <span className={MONO}>{page.record_id}</span></>}
            </div>
          </div>
          <AutoSyncLine page={page} />
          <SyncButton page={page} />
        </div>
        <div className="flex flex-wrap border-t border-[#f0f3f5]">
          <Stat label="Template fields reported" value={`${page.fields_reported} / ${page.fields_total}`} sub="fields this connector can fill" />
          <Stat label="Values received" value={page.all_fields.length} sub={`everything ${page.label} sent`} />
          <Stat label="Risk Posture factors" value={`${page.risk.at_risk} at risk`} sub={`${page.risk.measured} of ${page.risk.scored} measured`} />
          <Stat label="Alerts on this asset" value={page.alerts_total ?? page.alerts.length} />
          <Stat label="Last seen by vendor" value={fmt(page.last_seen) || '—'} />
          <Stat label="Last sync" value={fmt(page.synced_at) || '—'} />
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-2.5">
        {risk && (
          <Card title="Risk and protection" meta="counts in Risk Posture" span={2}>
            <div className="grid sm:grid-cols-2 gap-x-6">
              {risk.fields.map((f) => (
                <Row key={f.key} label={<FieldLabel page={page} f={f} canTune={canTune}><span className="ml-1.5 text-[10px] text-[#aeb8c2]">{shareOf(f.key) != null ? `share ${shareOf(f.key)}%` : 'not counted'}</span></FieldLabel>}
                  value={fmt(f.value)} tone={riskTone(f)} emptyText={notReported}
                  title={f.risk == null ? (f.reported ? 'shown, not scored: a value the score does not name' : undefined) : `risk ${Math.round(f.risk * 100)}%`} />
              ))}
            </div>
          </Card>
        )}

        {rest.map((g) => (
          <Card key={g.title} title={g.title} meta={`${g.fields.filter((f) => f.reported).length} / ${g.fields.length}`}>
            {g.fields.map((f) => <Row key={f.key} label={<FieldLabel page={page} f={f} canTune={canTune} />} value={fmt(f.value)} emptyText={notReported} mono={f.type === 'text' && /id$|version|build|mac|ip|serial/i.test(f.key)} />)}
          </Card>
        ))}

        <Card title="Alerts and detections" meta={page.alerts.length ? `${page.alerts_total ?? page.alerts.length} for this asset` : undefined} span={2}>
          {page.alerts.length ? (
            <div className="overflow-x-auto">
              <table className="w-full text-[12px]">
                <thead><tr className="text-left text-[10.5px] text-[#8a95a1]"><th className="py-1 pr-3 font-semibold">Severity</th><th className="py-1 pr-3 font-semibold">Title</th><th className="py-1 pr-3 font-semibold">Type</th><th className="py-1 pr-3 font-semibold">CVEs</th><th className="py-1 font-semibold">When</th></tr></thead>
                <tbody>
                  {page.alerts.map((r, i) => (
                    <tr key={r.id + i} className="border-t border-[#f0f3f5]">
                      <td className="py-1 pr-3 font-semibold capitalize" style={{ color: SEV[(r.severity || '').toLowerCase()] || '#6b7787' }}>{r.severity || '—'}</td>
                      <td className="py-1 pr-3 text-[#0f1f2b]">{r.title}</td>
                      <td className="py-1 pr-3 text-[#6b7787]">{r.kind}</td>
                      <td className={'py-1 pr-3 text-[11px] ' + MONO}>{r.cves?.length ? r.cves.join(', ') : '—'}</td>
                      <td className="py-1 whitespace-nowrap text-[#6b7787]">{fmt(r.observed_at) || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <Muted>{page.label} has reported no alerts for this asset in its recent syncs</Muted>}
        </Card>

        <Card title={`Everything ${page.label} sent`} meta={`${page.all_fields.length} values, A-Z`} span={2}>
          {page.all_fields.length
            ? <div className="grid sm:grid-cols-2 gap-x-6">{page.all_fields.map((r) => <Row key={r.path} label={r.path} value={fmt(r.value)} />)}</div>
            : <Muted>Shown after the next sync: this asset was last synced before full records were kept</Muted>}
        </Card>
      </div>
    </div>
  );
}
