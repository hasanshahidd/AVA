'use client';

/**
 * Risk Posture → "Connector telemetry" tile. Two states:
 *   nothing connected  a short boxed empty state: what telemetry adds, the six source types with their
 *                      providers (each opens Connectors on that category), one "Connect a source" button
 *   data present       Measured / Stale / Not measured hosts, hosts measured per source (bars), top 5 drivers
 * Every number is counted with applyTelemetryFilters from the same rows its drill opens (number = drawer
 * total), under the page cross-filter.
 */
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Plug, Radio } from 'lucide-react';
import { Drill, TileMenu, merge, usePageFilters, type Filters } from '@/components/interactive';
import { loadRisk } from '@/lib/interactive/entities/riskAssets';
import { applyTelemetryFilters } from '@/lib/interactive/entities/telemetry';
import { loadTelemetry, TEL_STATE, TEL_STATES, type TelCategory } from '@/lib/interactive/telemetry';
import { Card, Empty, Eyebrow, Loading, nfmt } from '../../dashboard/_components/kit';

const CONNECTORS = '/admin/connectors';
const connectHref = (cats: string[]) => `${CONNECTORS}?f.category=${cats.join(',')}`;
const SHORT: Record<string, string> = { edr: 'EDR', siem: 'SIEM', identity: 'Identity', pentest: 'Pentest', cmdb: 'CMDB', easm_source: 'EASM' };
const AI = 'ai_usage';
const NOT_SCORING = ['ticketing', 'collab', 'transcribe'];   // never move a score (the bank uses CAIVA's own Help Desk)

/** ai = the CAIVA AI governance card (PCs only); otherwise Connector data (any asset a connector reports). */
export default function TelemetryCard({ ai = false }: { ai?: boolean }) {
  const pf = usePageFilters();
  const q = useQuery({ queryKey: ['risk-posture.telemetry'], queryFn: loadTelemetry, staleTime: 30_000 });
  const risk = useQuery({ queryKey: ['risk-posture.telemetry.risk'], queryFn: () => loadRisk(), enabled: pf.active, staleTime: 30_000 });
  const all = q.data;
  // this card's own categories and drivers: AI governance alone, or the scoring connectors without it
  const mine = (key: string) => (ai ? key === AI : key !== AI && !NOT_SCORING.includes(key));
  const s = all && { ...all, categories: all.categories.filter((c) => mine(c.key)), drivers: all.drivers.filter((d) => mine(d.category)) };
  const scope: Filters = s ? { source: s.categories.map((c) => c.key).join(',') } : {};   // host counts only from this card's sources
  const n = (datum: Filters) => (s ? applyTelemetryFilters(s.assets, merge(pf.filters, merge(scope, datum)), risk.data ?? [], pf.filters.q).length : 0);
  // AI discovery measures hosts from the agent and scans, not a connector: a category that measures any host counts as connected
  const connected = s ? s.categories.filter((c) => c.connections.length > 0 || c.records > 0 || c.measured + c.stale > 0) : [];
  const empty = !!s && connected.length === 0;
  const what = ai ? 'PCs' : 'Assets';

  return (
    <Card title={ai ? 'AI governance' : 'Connector data'}
      sub={ai ? 'PCs where CAIVA read AI use, and what the 10 AI checks add to their risk'
        : empty ? 'What connected security platforms add to each asset’s risk' : 'Assets measured by connected platforms, and what their data adds to risk'}
      menu={<TileMenu entity="telemetryAssets" filters={scope} title={ai ? 'PCs by AI governance' : 'Assets by connector data'} />}>
      {q.isLoading ? <Loading rows={2} /> : q.isError || !s ? (
        <Empty compact icon={<Radio size={16} />} title="Telemetry didn't load" body="The scoring service didn't respond. Try again in a moment." />
      ) : empty ? (ai ? <p className="m-0 text-[12px] text-[#64748B]">No PC has reported AI use yet: the CAIVA agent reads it on Windows and Linux PCs.</p> : <NoTelemetry cats={s.categories} />) : (
        <div className={`grid flex-1 grid-cols-1 gap-4 ${ai ? 'lg:grid-cols-[170px_minmax(0,1fr)]' : 'lg:grid-cols-[170px_minmax(0,1fr)_minmax(0,1fr)]'}`} data-telemetry={ai ? 'ai' : 'data'}>
          {/* hosts by telemetry state */}
          <div className="flex flex-col gap-1.5">
            <Eyebrow>{what} by state</Eyebrow>
            {TEL_STATES.map((st) => (
              <Drill key={st} entity="telemetryAssets" filters={{ state: st }} count={n({ state: st })} label={`${what} with ${ai ? 'AI governance' : 'connector data'} ${TEL_STATE[st].label.toLowerCase()}`} variant="cell" as="div"
                className="flex items-center gap-2 rounded-[10px] border border-[#E7EBF0] bg-[#F8FAFC] px-3 py-1.5">
                <i aria-hidden className="h-[8px] w-[8px] rounded-full" style={{ background: TEL_STATE[st].c }} />
                <span className="flex-1 text-[12px] text-[#334155]">{TEL_STATE[st].label}</span>
                <b className="text-[16px] tabular-nums text-[#0F172A]">{nfmt(n({ state: st }))}</b>
              </Drill>
            ))}
            <p className="m-0 text-[10.5px] leading-[1.45] text-[#94A3B8]">Stale telemetry is shown but not counted; not measured is never treated as safe.</p>
          </div>

          {/* hosts measured per source (the AI card has one source: its drivers say more) */}
          {!ai && <div className="min-w-0">
            <Eyebrow>Hosts measured · by source</Eyebrow>
            <ul className="m-0 mt-1.5 flex list-none flex-col gap-[3px] p-0">
              {connected.map((c) => {
                const m = n({ source: c.key, state: 'measured' }), all = Math.max(1, ...connected.map((x) => n({ source: x.key, state: 'measured' })));   // bars relative to the best-covered source
                const names = Array.from(new Set(c.connections.map((x) => c.providers.find((p) => p.provider === x.provider)?.label ?? x.provider)));
                return (
                  <Drill key={c.key} as="li" variant="row" entity="telemetryAssets" filters={{ source: c.key, state: 'measured' }} count={m} label={`${c.label}: hosts measured`}
                    title={`Hosts measured by ${c.label}${names.length ? ` (${names.join(', ')})` : ''}`} className="flex items-center gap-2.5 py-[4px] text-[12px]">
                    <span className="w-[110px] shrink-0 truncate text-[#334155]">{c.label}{!c.enabled && <span className="ml-1 text-[9.5px] font-semibold uppercase text-[#94A3B8]">off</span>}</span>
                    <span className="relative block h-[8px] min-w-0 flex-1 rounded-[4px] bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 block rounded-[4px] bg-[#005B96]" style={{ width: `${Math.min(100, (m / all) * 100)}%` }} /></span>
                    <b className="w-[34px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{nfmt(m)}</b>
                  </Drill>
                );
              })}
            </ul>
            {connected.length < s.categories.length && (
              <p className="m-0 mt-1.5 text-[11px] text-[#94A3B8]">
                Not connected: {s.categories.filter((c) => !connected.includes(c)).map((c) => SHORT[c.key] ?? c.label).join(', ')} ·{' '}
                <Link href={connectHref(s.categories.filter((c) => !connected.includes(c)).map((c) => c.key))} className="font-medium text-[#005B96] hover:underline">Connect</Link>
              </p>
            )}
          </div>}

          {/* top drivers */}
          <div className="min-w-0">
            <Eyebrow>{ai ? 'Top AI checks' : 'Top drivers'} · {what.toLowerCase()} affected</Eyebrow>
            {s.drivers.filter((d) => n({ factor: d.key }) > 0).length === 0 ? (
              <p className="m-0 mt-2 text-[11.5px] leading-[1.5] text-[#64748B]">{ai ? 'No AI check is adding risk' : 'No connector data is adding risk'}{pf.active ? ' to the filtered assets' : ''}.</p>
            ) : (
              <ul className="m-0 mt-1.5 flex list-none flex-col gap-[3px] p-0">
                {s.drivers.filter((d) => n({ factor: d.key }) > 0).slice(0, 5).map((d) => (
                  <Drill key={d.key} as="li" variant="row" entity="telemetryAssets" filters={{ factor: d.key }} count={n({ factor: d.key })}
                    label={`${d.label}: hosts where it adds risk`} title={`Hosts where "${d.label}" (${d.category_label}) adds risk · avg ${d.avg_points} of 100 telemetry points`} className="flex items-center gap-2.5 py-[4px] text-[12px]">
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[#334155]">{d.label}</span>
                      <span className="block truncate text-[10.5px] text-[#94A3B8]">{d.category_label}</span>
                    </span>
                    <b className="w-[30px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{nfmt(n({ factor: d.key }))}</b>
                  </Drill>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}

/** Nothing connected: one sentence, the six source types, one button. No table of zeros. */
function NoTelemetry({ cats }: { cats: TelCategory[] }) {
  return (
    <div className="flex flex-col gap-2.5 rounded-[12px] border border-[#E7EBF0] bg-[#F8FAFC] px-4 py-3 md:flex-row md:items-center" data-telemetry="empty">
      <span aria-hidden className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-white text-[#005B96] shadow-[0_1px_2px_rgba(16,24,40,.06)]"><Plug size={16} /></span>
      <div className="min-w-0 flex-1">
        <p className="m-0 text-[12.5px] leading-[1.5] text-[#334155]">
          <b className="font-semibold text-[#0F172A]">No telemetry connected.</b> Connect a security platform and what it sees on each host (detections, sign-ins, missing agents, pentest results) adds to that host’s risk score.
        </p>
        <div className="mt-2 flex flex-wrap gap-1.5">
          {cats.map((c) => (
            <Link key={c.key} href={connectHref([c.key])} data-telemetry-source={c.key} title={`Connect ${c.label}: ${c.providers.map((p) => p.label).join(', ')}`}
              className="inline-flex items-center gap-1.5 rounded-full border border-[#E2E5EC] bg-white px-2.5 py-[3px] text-[11.5px] text-[#334155] no-underline hover:border-[#005B96] hover:bg-[#EFF5FA]">
              <b className="font-semibold text-[#0F172A]">{SHORT[c.key] ?? c.label}</b>
              <span className="text-[#64748B]"><span className="tabular-nums">{c.providers.length}</span> provider{c.providers.length === 1 ? '' : 's'} available</span>
            </Link>
          ))}
        </div>
      </div>
      <Link href={connectHref(cats.map((c) => c.key))} data-telemetry-connect
        className="inline-flex h-[32px] shrink-0 items-center gap-1.5 self-start rounded-[8px] bg-[#005B96] px-3.5 text-[12px] font-semibold text-white no-underline hover:bg-[#014A81] md:self-center">
        <Plug size={13} aria-hidden />Connect a source
      </Link>
    </div>
  );
}
