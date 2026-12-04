'use client';

/** Database health on the asset page: latest read-only checks of every database login linked to this
 * asset. Renders nothing for assets without one, so non-database assets stay uncluttered. */
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { dbHealthApi, ENGINE_LABEL } from '@/lib/dbHealthApi';
import { Pill, fmtWhen, utc } from '../../dashboard/_components/kit';
import { ChecksTable, STATUS } from '../../db-health/_shared';

export default function DbHealthCard({ assetId }: { assetId: number }) {
  const q = useQuery({ queryKey: ['db-health', 'asset', assetId], queryFn: () => dbHealthApi.forAsset(assetId).then((r) => r.data.items) });
  if (!q.data?.length) return null;
  return (
    <>{q.data.map(({ connection: c, run }) => (
      <details key={c.id} open={run.status === 'crit' || run.status === 'warn'} className="mb-3 rounded-xl border border-slate-200 bg-white p-4" aria-label={`Database health ${c.name}`}>
        <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-[13.5px] font-semibold text-slate-900">
          {c.engine === 'snmp_v2c' ? 'Device health' : c.engine === 'endpoint_check' ? 'Endpoint health' : 'Database health'}
          <span className="text-[11.5px] font-normal text-slate-500">{c.name} · {ENGINE_LABEL[c.engine] ?? c.engine} · checked {fmtWhen(utc(run.started_at))}</span>
          <Pill tone={STATUS[run.status]} />
          <Link href={`/db-health?conn=${c.id}`} className="ml-auto text-[12px] font-normal text-[#28578F] hover:underline"
            onClick={(e) => e.stopPropagation()}>Open in DB & Device Health</Link>
        </summary>
        <div className="mt-3">
          {run.error && <p role="alert" className="m-0 mb-2 text-[12px] text-[#991B1B]">{run.error}</p>}
          {!!run.results?.length && <ChecksTable checks={run.results} />}
        </div>
      </details>))}</>
  );
}
