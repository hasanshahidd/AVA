'use client';

/** "Final scores": every scored asset's final risk score and how it was made (main score + what connector data adds).
    Data: the Risk Posture dashboard rows (final score, band, contributions.telemetry = points added by connectors) joined
    with the connector-data summary rows (connector score 0-100 and the measured factors). Both are what the Risk Posture
    page already loads, under the same query keys, so the page's save handler refreshes them here too.
    With unsaved settings, the visible page is re-scored through POST /risk-posture/telemetry/preview (10 ids per call). */
import { Fragment, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import apiClient, { riskPostureApi } from '@/lib/api';
import { loadTelemetry, type TelAssetRow, type TelConfig, type TelPreviewRow } from '@/lib/interactive/telemetry';
import { Box, DENSE } from '../../ai-guardrails/_box';

const PAGE = 25;
const PREVIEW_MAX = 10; // backend telemetry_router.PREVIEW_MAX
const BANDS: Record<string, { label: string; cls: string }> = {
  contained: { label: 'Contained', cls: 'bg-emerald-50 text-emerald-800' },
  watch: { label: 'Watch list', cls: 'bg-amber-50 text-amber-800' },
  elevated: { label: 'Remediate soon', cls: 'bg-orange-50 text-orange-800' },
  severe: { label: 'Immediate action', cls: 'bg-rose-50 text-rose-800' },
  unknown: { label: 'Not scored', cls: 'bg-slate-100 text-slate-600' },
};
const BAND_RANK: Record<string, number> = { unknown: 0, contained: 1, watch: 2, elevated: 3, severe: 4 };

type DashRow = { id: number; name: string; host_name?: string | null; is_external: boolean; score: number | null; band?: { label: string }; contributions?: Record<string, number> };
type TelFactorRow = TelAssetRow['factors'][number] & { connector_label?: string };
type Part = { label: string; connector: string; value: string | null; points: number };
type Row = { id: number; name: string; host: string; external: boolean; main: number | null; conn: number | null; added: number; final: number; band: string; connectors: string[]; parts: Part[] };
type SortKey = 'name' | 'external' | 'main' | 'conn' | 'added' | 'final' | 'band';

const r1 = (n: number) => Math.round(n * 10) / 10;

/** One row per scored asset: main = final - connector points; a measured factor's points = its part of the connector score. */
function buildRows(dash: DashRow[], tel: TelAssetRow[]): Row[] {
  const byId = new Map(tel.map((t) => [t.id, t]));
  return dash.filter((d) => d.score != null).map((d) => {
    const final = d.score as number;
    const t = byId.get(d.id);
    const added = d.contributions?.telemetry ?? 0;
    const conn = t?.known ? t.score : null;
    const live = ((t?.factors ?? []) as TelFactorRow[]).filter((f) => f.enabled && f.state === 'measured');
    const parts = live.map((f) => ({ label: f.label, connector: f.connector_label ?? f.provider_labels[0] ?? '', value: f.value,
      points: conn ? r1((added * f.telemetry_points) / conn) : 0 })).sort((a, b) => b.points - a.points);
    return { id: d.id, name: d.name, host: d.host_name ?? '', external: d.is_external, final, band: d.band?.label ?? 'unknown',
      main: r1(final - added), conn, added, parts, connectors: Array.from(new Set(parts.map((p) => p.connector))).sort() };
  });
}

/** Sorted copy; empty values stay last in both directions. */
function sortRows(rows: Row[], key: SortKey, desc: boolean): Row[] {
  const v = (r: Row): string | number | null => key === 'band' ? BAND_RANK[r.band] ?? 0 : key === 'external' ? Number(r.external) : r[key];
  return [...rows].sort((a, b) => {
    const x = v(a), y = v(b);
    if (x == null || y == null) return x == null ? (y == null ? 0 : 1) : -1;
    const c = typeof x === 'string' ? x.localeCompare(String(y)) : x - (y as number);
    return desc ? -c : c;
  });
}

/** The edited settings applied to the visible assets, in batches of PREVIEW_MAX ids. */
function usePreview(cfg: TelConfig, dirty: boolean, ids: number[]) {
  const [debounced, setDebounced] = useState(cfg);
  useEffect(() => { const t = setTimeout(() => setDebounced(cfg), 400); return () => clearTimeout(t); }, [cfg]);
  return useQuery({
    queryKey: ['risk-telemetry.preview', 'final-scores', ids, debounced],
    enabled: dirty && ids.length > 0,
    staleTime: 0,
    queryFn: async () => {
      const batches = Array.from({ length: Math.ceil(ids.length / PREVIEW_MAX) }, (_, i) => ids.slice(i * PREVIEW_MAX, (i + 1) * PREVIEW_MAX));
      const res = await Promise.all(batches.map((asset_ids) => apiClient.post('/risk-posture/telemetry/preview', { config: debounced, asset_ids })));
      return new Map(res.flatMap((r) => (r.data.assets as TelPreviewRow[]).map((a) => [a.id, a] as const)));
    },
  });
}

const Num = ({ v, empty = '—' }: { v: number | null | undefined; empty?: string }) => (v == null ? <span className="text-slate-400">{empty}</span> : <>{v}</>);
const Signed = ({ v }: { v: number | null | undefined }) => (v == null ? <span className="text-slate-400">—</span>
  : <span className={v > 0 ? 'text-rose-700' : v < 0 ? 'text-emerald-700' : 'text-slate-400'}>{v > 0 ? `+${v}` : v}</span>);

function Breakdown({ row, cols }: { row: Row; cols: number }) {
  return (
    <tr className="bg-slate-50/70" data-final-breakdown={row.id}><td colSpan={cols} className="px-4">
      {row.parts.length ? (
        <table className="my-1 w-full max-w-[780px] text-[12px]">
          <thead><tr className="text-left text-[11px] text-slate-500">
            <th className="font-medium">What was measured</th><th className="font-medium">Connector</th><th className="font-medium">Value</th><th className="w-[80px] text-right font-medium">Points</th>
          </tr></thead>
          <tbody>{row.parts.map((p, i) => (
            <tr key={i} className="border-t border-slate-200">
              <td className="text-slate-800">{p.label}</td><td className="text-slate-600">{p.connector}</td>
              <td className="max-w-[240px] truncate text-slate-600" title={p.value ?? ''}>{p.value ?? '—'}</td>
              <td className="text-right tabular-nums text-slate-800">{p.points ? `+${p.points}` : '0'}</td>
            </tr>))}
          </tbody>
        </table>
      ) : <p className="my-1.5 text-[12px] text-slate-500">No connector reports this asset, so its final score is its main score.</p>}
    </td></tr>
  );
}

export default function FinalScores({ cfg, dirty }: { cfg: TelConfig; dirty: boolean }) {
  const dash = useQuery({ queryKey: ['risk-posture.dashboard'], queryFn: async () => (await riskPostureApi.dashboard()).data as { assets: DashRow[] }, staleTime: 60_000 });
  const tel = useQuery({ queryKey: ['risk-posture.telemetry'], queryFn: loadTelemetry, staleTime: 30_000 });
  const rows = useMemo(() => buildRows(dash.data?.assets ?? [], tel.data?.assets ?? []), [dash.data, tel.data]);
  const allConnectors = useMemo(() => Array.from(new Set(rows.flatMap((r) => r.connectors))).sort(), [rows]);

  const [q, setQ] = useState('');
  const [kind, setKind] = useState<'all' | 'internal' | 'external'>('all');
  const [band, setBand] = useState('');
  const [onlyConn, setOnlyConn] = useState(false);
  const [connector, setConnector] = useState('');
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: 'final', desc: true });
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set());
  useEffect(() => setPage(0), [q, kind, band, onlyConn, connector, sort]);

  const sorted = useMemo(() => {
    const s = q.trim().toLowerCase();
    return sortRows(rows.filter((r) => (!s || r.name.toLowerCase().includes(s) || r.host.toLowerCase().includes(s))
      && (kind === 'all' || r.external === (kind === 'external')) && (!band || r.band === band)
      && (!onlyConn || r.conn != null) && (!connector || r.connectors.includes(connector))), sort.key, sort.desc);
  }, [rows, q, kind, band, onlyConn, connector, sort]);
  const pages = Math.max(1, Math.ceil(sorted.length / PAGE));
  const visible = sorted.slice(page * PAGE, page * PAGE + PAGE);
  const preview = usePreview(cfg, dirty, visible.map((r) => r.id));
  const cols = dirty ? 11 : 9;
  const loading = dash.isLoading || tel.isLoading;
  const toggle = (id: number) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const th = (key: SortKey, label: string, cls = 'text-right') => (
    <th className={`sticky top-0 z-10 cursor-pointer select-none whitespace-nowrap bg-slate-50 px-2 font-medium hover:text-slate-800 ${cls}`}
      aria-sort={sort.key === key ? (sort.desc ? 'descending' : 'ascending') : 'none'}
      onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key !== 'name' && key !== 'external' }))}>
      {label}{sort.key === key ? (sort.desc ? ' ▾' : ' ▴') : ''}
    </th>
  );
  const plainTh = (label: string, cls = 'text-right') => <th className={`sticky top-0 z-10 whitespace-nowrap bg-slate-50 px-2 font-medium ${cls}`}>{label}</th>;
  const sub = loading ? 'Loading every asset’s score… this can take a few seconds.'
    : `${sorted.length} of ${rows.length} scored assets · final score = main score + points added by connector data · click a row for its breakdown`;

  return (
    <Box title="Final scores" sub={sub} data-final-scores="">
      <p className="m-0 border-b border-slate-200 bg-sky-50/60 px-4 py-2 text-[12.5px] text-slate-700" data-final-scores-note="">
        These are the same scores the <Link href="/risk-posture" className="font-semibold text-[#005B96] hover:underline">Risk Posture</Link> page
        (IT Assets) shows. This table only explains each one: <b>main score</b> (vulnerabilities, CIS, CIA and the rest)
        + <b>points added by connector data</b> = <b>final score</b>. When you press Save, both pages update.
      </p>
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 px-4 py-2 text-[12.5px]">
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search asset or host" aria-label="Search assets" className="h-7 w-[220px] rounded border border-slate-300 px-2" />
        <select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)} aria-label="Kind" className="h-7 rounded border border-slate-300 px-1">
          <option value="all">All assets</option><option value="internal">Internal only</option><option value="external">Websites only</option>
        </select>
        <select value={band} onChange={(e) => setBand(e.target.value)} aria-label="Band" className="h-7 rounded border border-slate-300 px-1">
          <option value="">Any band</option>{Object.entries(BANDS).map(([k, b]) => <option key={k} value={k}>{b.label}</option>)}
        </select>
        <select value={connector} onChange={(e) => setConnector(e.target.value)} aria-label="Connector" className="h-7 rounded border border-slate-300 px-1">
          <option value="">Any connector</option>{allConnectors.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <label className="flex items-center gap-1.5 text-slate-700">
          <input type="checkbox" checked={onlyConn} onChange={(e) => setOnlyConn(e.target.checked)} />Only assets with connector data
        </label>
      </div>
      {dirty && (
        <p className="m-0 border-b border-amber-200 bg-amber-50 px-4 py-1.5 text-[12px] text-amber-900">
          You have unsaved changes. “With your changes” re-scores the assets on this page with them{preview.isFetching ? ' (computing…)' : ''};
          “Final score (now)” is the saved score. Nothing changes until you save.
          {preview.isError ? <b className="ml-1 text-rose-700">Preview unavailable.</b> : null}
        </p>
      )}
      {dash.isError || tel.isError ? <p className="m-0 p-4 text-[12.5px] text-rose-700">Scores could not be loaded. Try again in a moment.</p> : (
        <div className="max-h-[640px] overflow-auto">
          <table className={`w-full border-collapse text-[12.5px] ${DENSE}`}>
            <thead><tr className="text-left text-[11.5px] text-slate-500">
              {th('name', 'Asset', 'text-left')}{th('external', 'Kind', 'text-left')}{th('main', 'Main score')}{th('conn', 'Connector score')}
              {th('added', 'Added by connectors')}{th('final', dirty ? 'Final score (now)' : 'Final score')}
              {dirty && plainTh('With your changes')}{dirty && plainTh('Change')}
              {th('band', 'Band', 'text-left')}{plainTh('Reported by', 'text-left')}<th className="sticky top-0 z-10 w-6 bg-slate-50" />
            </tr></thead>
            <tbody>
              {visible.map((r) => {
                const isOpen = open.has(r.id);
                const p = preview.data?.get(r.id);
                const b = BANDS[r.band] ?? BANDS.unknown;
                return (
                  <Fragment key={r.id}>
                    <tr className="cursor-pointer border-t border-slate-200 hover:bg-slate-50" onClick={() => toggle(r.id)} aria-expanded={isOpen} data-final-row={r.id}>
                      <td className="max-w-[260px] truncate px-2" title={r.host && r.host !== r.name ? `${r.name} (${r.host})` : r.name}>
                        <Link href={`/risk-posture/asset/${r.id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-[#005B96] hover:underline">{r.name}</Link>
                      </td>
                      <td className="px-2 text-slate-600">{r.external ? 'Website' : 'Internal'}</td>
                      <td className="px-2 text-right tabular-nums text-slate-700"><Num v={r.main} /></td>
                      <td className="px-2 text-right tabular-nums text-slate-700"><Num v={r.conn} /></td>
                      <td className="px-2 text-right tabular-nums text-slate-700">{r.added ? `+${r.added}` : '0'}</td>
                      <td className="px-2 text-right font-semibold tabular-nums text-slate-900">{r.final}</td>
                      {dirty && <td className="px-2 text-right font-semibold tabular-nums text-slate-900"><Num v={p?.proposed.score} empty={preview.isFetching ? '…' : '—'} /></td>}
                      {dirty && <td className="px-2 text-right font-semibold tabular-nums"><Signed v={p?.delta} /></td>}
                      <td className="px-2"><span className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[11.5px] ${b.cls}`}>{b.label}</span></td>
                      <td className="px-2"><div className="flex flex-wrap gap-1">
                        {r.connectors.length ? r.connectors.map((c) => <span key={c} className="rounded bg-slate-100 px-1.5 text-[11px] text-slate-700">{c}</span>) : <span className="text-slate-400">—</span>}
                      </div></td>
                      <td className="px-1 text-slate-400" aria-hidden>{isOpen ? '▾' : '▸'}</td>
                    </tr>
                    {isOpen && <Breakdown row={r} cols={cols} />}
                  </Fragment>
                );
              })}
              {loading ? <tr><td colSpan={cols} className="py-6 text-center text-slate-500">Loading scores…</td></tr>
                : !visible.length ? <tr><td colSpan={cols} className="py-6 text-center text-slate-500">{rows.length ? 'No asset matches these filters.' : 'No asset has a risk score yet.'}</td></tr> : null}
            </tbody>
          </table>
        </div>
      )}
      {pages > 1 && (
        <div className="flex items-center justify-end gap-2 border-t border-slate-200 px-4 py-1.5 text-[12px] text-slate-600">
          <span>{page * PAGE + 1}–{Math.min(sorted.length, page * PAGE + PAGE)} of {sorted.length}</span>
          <button type="button" disabled={page === 0} onClick={() => setPage((n) => n - 1)} className="rounded border border-slate-300 px-2 py-0.5 disabled:opacity-40">Previous</button>
          <button type="button" disabled={page >= pages - 1} onClick={() => setPage((n) => n + 1)} className="rounded border border-slate-300 px-2 py-0.5 disabled:opacity-40">Next</button>
        </div>
      )}
    </Box>
  );
}
