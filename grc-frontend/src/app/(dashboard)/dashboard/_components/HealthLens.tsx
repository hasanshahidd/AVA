'use client';

/* DB & Device Health on the home dashboard: latest status of every monitored database, SNMP device and
 * website / port check, each segment drilling into /db-health filtered by that status. */
import { Database } from 'lucide-react';
import type { HealthConnection } from '@/lib/dbHealthApi';
import { STATUS, fleetStatus, type FleetStatus } from '../../db-health/_shared';
import { PartLegend, StackBar, type Part } from './charts';
import { Card, Empty, Loading, Unavailable, nfmt } from './kit';
import { busyOf, type Qs } from './lenses';

const ORDER: FleetStatus[] = ['crit', 'warn', 'error', 'ok', 'never'];

export function HealthLens({ q }: { q: Qs<{ items: HealthConnection[] }> }) {
  const items = (q.data?.items ?? []).filter((c) => c.supported && c.active);
  let body;
  if (q.isLoading) body = <Loading rows={3} />;
  else if (!q.data) body = <Unavailable what="DB & device health" href="/db-health" />;
  else if (!items.length) body = (
    <Empty icon={<Database size={16} />} title="Nothing monitored yet"
      body="Save a database login or SNMP device, or add a website / port check, and CAIVA checks its health on a schedule."
      href="/db-health" cta="Open DB & Device Health" />
  );
  else {
    const parts: Part[] = ORDER.map((s) => ({ key: s, label: STATUS[s].label, c: STATUS[s].c,
      n: items.filter((c) => fleetStatus(c) === s).length, href: `/db-health?status=${s}` })).filter((p) => p.n > 0);
    const bad = items.filter((c) => ['crit', 'warn'].includes(fleetStatus(c)));
    body = (
      <div className="flex flex-1 flex-col gap-3">
        <p className="m-0 text-[12.5px] text-[#334155]"><b>{nfmt(bad.length)}</b> of {nfmt(items.length)} monitored need attention.</p>
        <StackBar parts={parts} label="Health by status" />
        <PartLegend parts={parts} total={items.length} cols={2} />
      </div>
    );
  }
  return (
    <Card title="DB & device health" sub="Databases, network devices and endpoints · latest check" href="/db-health" cta="Open"
      busy={busyOf(q)} className="md:col-span-2 xl:col-span-4">
      {body}
    </Card>
  );
}
