'use client';

export const dynamic = 'force-dynamic';

// FIXTURE harness — NOT in navigation, reached only by typing /assets/fixture.
// Proves that cards whose data cannot be created on a developer machine (a CIS scan needs a reachable
// target; advisory matches need a published advisory feed) render and drill correctly. It serves CANNED
// responses for four read endpoints while this page is mounted and writes nothing:
//   ?show=cis       CIS dashboard          <- /compliance-plugins/assets-overview, /per-asset-coverage
//   ?show=overview  Inventory overview     <- fleet_cis on /assets/inventory-overview, /advisories/affected-assets
// The overview fixture uses REAL inventory asset ids (read from /assets), so its drills open real rows.

import { useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { useQueryClient } from '@tanstack/react-query';
import type { AxiosResponse, InternalAxiosRequestConfig } from 'axios';
import apiClient from '@/lib/api';
import { resetCisCache } from '@/lib/interactive/entities/cis';
import { OneWindow } from '@/components/interactive/OneWindow';
import CisBenchmark from '../_cis/CisBenchmark';
import InventoryOverview from '../_overview/InventoryOverview';

type Rule = { plugin_id: number; rule_id: string; title: string; severity: string; benchmark: string; status: string; started_at: string | null };
const SEVS = ['critical', 'high', 'medium', 'low'];
/** n rules of one benchmark with the given statuses, in order (e.g. { passed: 12, failed: 5 }). */
function rules(base: number, benchmark: string, mix: Record<string, number>): Rule[] {
  const out: Rule[] = [];
  for (const [status, n] of Object.entries(mix)) for (let i = 0; i < n; i++) {
    const k = out.length;
    out.push({ plugin_id: base + k, rule_id: `${1 + (k % 5)}.${1 + Math.floor(k / 5)}.${1 + (k % 3)}`, title: `Fixture check ${k + 1} (${benchmark.replace(/_/g, ' ')})`, severity: SEVS[k % 4], benchmark, status, started_at: status === 'never_run' ? null : '2026-11-27T09:00:00Z' });
  }
  return out;
}
const WIN = 'CIS_Microsoft_Windows_11_Benchmark_v3.0.0', LNX = 'CIS_Ubuntu_Linux_22.04_Benchmark_v2.0.0';
const COVERAGE: Record<number, Rule[]> = {
  900001: rules(7000, WIN, { passed: 12, failed: 5, error: 1, never_run: 2 }),
  900002: rules(8000, LNX, { passed: 6, failed: 9, skipped: 1 }),
};
const n = (id: number, status: string) => COVERAGE[id].filter((r) => r.status === status).length;
// the overview counts are DERIVED from the rule lists, the way the backend derives both from the same latest runs
const scanned = (id: number, name: string, os_family: string, benchmark: string) => ({
  id, name, host_name: name, ip_address: `10.9.0.${id % 100}`, os_family, matched_benchmark: benchmark, last_scan_at: '2026-11-27T09:00:00Z', criticality: 'high',
  scanned_rules: COVERAGE[id].filter((r) => r.status !== 'never_run').length, passed: n(id, 'passed'), failed: n(id, 'failed'), errored: n(id, 'error'),
});
const idle = (id: number, name: string, os_family: string, benchmark: string | null) => ({ id, name, host_name: name, ip_address: `10.9.0.${id % 100}`, os_family, matched_benchmark: benchmark, last_scan_at: null, scanned_rules: 0, passed: 0, failed: 0, errored: 0 });
const CIS_OVERVIEW = {
  totals: { assets: 4, scanned: 2, unscanned: 2, avg_pass_rate: 55, total_rules: 36 },
  groups: [
    { os_family: 'windows', label: 'Windows', count: 2, assets: [scanned(900001, 'fixture-win-01', 'windows', WIN), idle(900003, 'fixture-win-02', 'windows', WIN)] },
    { os_family: 'linux', label: 'Linux', count: 1, assets: [scanned(900002, 'fixture-lnx-01', 'linux', LNX)] },
    { os_family: 'unknown', label: 'Unknown OS', count: 1, assets: [idle(900004, 'fixture-unknown-01', 'unknown', null)] },
  ],
};

const canned = (config: InternalAxiosRequestConfig, data: unknown) => { config.adapter = async () => ({ data, status: 200, statusText: 'OK (fixture)', headers: {}, config }) as AxiosResponse; return config; };
const band = (s: number) => (s >= 85 ? 'excellent' : s >= 70 ? 'good' : s >= 50 ? 'fair' : 'poor');

export default function FixturePage() {
  const show = useSearchParams().get('show') === 'overview' ? 'overview' : 'cis';
  const qc = useQueryClient();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let req = -1, res = -1, dead = false;
    (async () => {
      // real inventory rows first (before anything is canned), so the overview fixture's drills open real assets
      const real = ((await apiClient.get('/assets', { params: { limit: 100000 } })).data as { id: number; name: string }[]).slice(0, 4);
      if (dead) return;
      const scores = Object.fromEntries(real.map((a, i) => [String(a.id), [92, 74, 61, 38][i]]));
      req = apiClient.interceptors.request.use((config) => {
        const url = config.url ?? '';
        if (url.includes('/compliance-plugins/assets-overview')) return canned(config, CIS_OVERVIEW);
        if (url.includes('/compliance-plugins/per-asset-coverage')) return canned(config, { rules: COVERAGE[Number(config.params?.asset_id)] ?? [] });
        if (url.includes('/advisories/affected-assets')) return canned(config, { total: Math.min(2, real.length), assets: real.slice(0, 2).map((a, i) => ({ asset_id: a.id, asset_name: a.name, items: Array.from({ length: 2 - i }, (_, k) => ({ cve_id: `CVE-2026-000${i}${k}`, verdict: 'affected' })) })) });
        return config;
      });
      res = apiClient.interceptors.response.use((r) => {
        if ((r.config.url ?? '').includes('/assets/inventory-overview') && r.data?.fleet_cis) {
          const all = (r.data.fleet_cis.scanned ?? 0) + (r.data.fleet_cis.unscanned ?? 0);
          const vals = Object.values(scores) as number[];
          r.data = { ...r.data, fleet_cis: {
            avg: vals.length ? Math.round((vals.reduce((s, v) => s + v, 0) / vals.length) * 10) / 10 : null, grade: vals.length ? band(vals.reduce((s, v) => s + v, 0) / vals.length) : null,
            scanned: vals.length, unscanned: Math.max(0, all - vals.length),
            bands: { excellent: 0, good: 0, fair: 0, poor: 0, ...Object.fromEntries(['excellent', 'good', 'fair', 'poor'].map((b) => [b, vals.filter((v) => band(v) === b).length])) },
            scores, worst: real.map((a) => ({ id: a.id, name: a.name, score: scores[String(a.id)], band: band(scores[String(a.id)]), criticality: null })).sort((a, b) => a.score - b.score),
          } };
        }
        return r;
      });
      resetCisCache(); qc.invalidateQueries();   // anything cached from the live endpoints is refetched through the fixture
      setReady(true);
    })();
    // leaving the page: stop serving canned data and drop everything cached from it
    return () => { dead = true; apiClient.interceptors.request.eject(req); apiClient.interceptors.response.eject(res); resetCisCache(); qc.invalidateQueries(); };
  }, [qc]);

  return (
    <div className="asset-suite assets-light space-y-2 px-3 sm:px-4">
      <div data-fixture-banner className="flex flex-wrap items-center gap-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-1.5 text-[12.5px] text-amber-900">
        <b>FIXTURE</b>
        <span>Canned data, not this tenant&apos;s. {show === 'cis' ? 'CIS scan results below are invented (4 fixture hosts, 36 check results).' : 'Only the fleet CIS score card and the Advisory exposure card are canned; every other card is live.'}</span>
        <a className="ml-auto underline" href={`/assets/fixture?show=${show === 'cis' ? 'overview' : 'cis'}`}>{show === 'cis' ? 'Overview fixture' : 'CIS fixture'}</a>
      </div>
      {ready ? <OneWindow>{show === 'cis' ? <CisBenchmark view="dashboard" /> : <InventoryOverview />}</OneWindow> : <p className="p-4 text-sm text-slate-500">Loading fixture…</p>}
    </div>
  );
}
