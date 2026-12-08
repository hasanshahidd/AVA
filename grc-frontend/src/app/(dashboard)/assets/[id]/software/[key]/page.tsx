'use client';

/*
 * A software on a host that is not an asset yet, as its own page (/assets/<host>/software/<key>): the same pages a
 * tracked software asset has (kind-specific: a browser's extensions and policies, an app's startup and ports, a web
 * server's sites and TLS), filled from what the host's CAIVA agent read. Owner rule 2026-12-07: shown before it is
 * an asset, but not counted in the inventory, dashboards or risk until "Track as asset".
 */
import { useState } from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import apiClient from '@/lib/api';
import { TrackSoftware } from '@/components/assets/TrackSoftware';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { softwarePages, SoftwarePage, type SoftwareProfile } from '../../_software-overview';

type Read = { item: { name: string; software_key: string | null; version?: string | null; needs_login: boolean; read_by: string | null; read_at?: string | null };
  profile: SoftwareProfile; pp: Record<string, unknown> };

export default function UntrackedSoftwarePage() {
  const { id, key } = useParams<{ id: string; key: string }>();
  const hostId = Number(id);
  const q = useQuery({
    queryKey: ['software-read', hostId, key],
    queryFn: async () => (await apiClient.get<Read>(`/assets/${hostId}/software-reads/${encodeURIComponent(decodeURIComponent(key))}`)).data,
    retry: false,
  });
  const [tab, setTab] = useState<string | null>(null);
  if (q.isLoading) return <p className="flex items-center gap-2 p-6 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />Loading…</p>;
  if (q.isError || !q.data) {
    const detail = (q.error as { response?: { data?: { detail?: string } } } | null)?.response?.data?.detail;
    return <p className="p-6 text-sm text-slate-600">{detail || 'This software could not be loaded.'} <Link href={`/assets/${hostId}`} className="font-semibold text-[#005B96] hover:underline">Back to the host</Link></p>;
  }
  const { item, profile: p, pp } = q.data;
  const pages = softwarePages(p, pp);
  const active = pages.find((g) => g.key === tab) ?? pages[0];
  return (
    <div className="inv2 space-y-3 p-4" style={{ fontSize: 13.5 }} data-untracked-software={key}>
      <div className="rounded-xl border border-[#e8ecee] bg-white px-4 py-3">
        <p className="m-0 text-[12px] text-[#6b7787]"><Link href={`/assets/${hostId}`} className="font-semibold text-[#005B96] hover:underline">{p.runs_on.name}</Link> · installed software</p>
        <div className="mt-1 flex flex-wrap items-center gap-2">
          <BrandLogo kind="software" id={decodeURIComponent(key)} name={item.name} iconSrc={p.deep?.icon} size={28} decorative />
          <h1 className="m-0 text-[18px] font-semibold text-[#0f1f2b]">{item.name}</h1>
          {p.version && <span className="text-[13px] text-[#6b7787]">{p.version}</span>}
          <span className="rounded-full bg-[#EEF1F3] px-2 py-0.5 text-[11px] font-semibold text-[#6B7787]">Not tracked</span>
          {item.read_by ? <span className="rounded-full bg-[#CFF2E7] px-2 py-0.5 text-[11px] font-semibold text-[#0B6B4F]">{item.read_by === 'credentialed_scan' ? 'Read by scan' : 'Read by agent'}</span>
            : item.needs_login ? <span className="rounded-full bg-[#F6E7C2] px-2 py-0.5 text-[11px] font-semibold text-[#8A5A0C]">Needs login</span> : null}
          <span className="ml-auto"><TrackSoftware canTrack t={{ hostId, hostName: p.runs_on.name, hostIp: p.runs_on.ip ?? undefined, softwareKey: item.software_key, name: item.name, version: item.version ?? undefined }} /></span>
        </div>
        <p className="m-0 mt-1.5 text-[12px] text-[#6b7787]">
          {p.label} on {p.runs_on.name}. Shown here, but not counted in the inventory, dashboards or risk until it is tracked as an asset.
          {item.read_at ? ` Last read by ${p.runs_on.name}’s ${item.read_by === 'credentialed_scan' ? 'credentialed scan' : 'CAIVA agent'} ${new Date(`${item.read_at}Z`).toLocaleString()}.` : ''}
        </p>
      </div>
      {item.needs_login && (
        <p className="m-0 rounded-xl border border-[#F6E7C2] bg-[#FFFBF0] px-4 py-3 text-[13px] text-[#7a5a1c]">
          {item.name} has its own users, so its databases, schemas, users and roles need its own login or its own agent. Track it as an asset to add one.
          {p.deep ? ' What the host read without a login (its files, service, ports and config) is below.' : ''}
        </p>
      )}
      {item.needs_login && !p.deep ? null : (
        <>
          <div className="flex gap-5 border-b border-[#e8ecee] px-0.5">
            {pages.map((g) => (
              <button key={g.key} type="button" onClick={() => setTab(g.key)}
                className={'text-[12.5px] whitespace-nowrap pb-1.5 -mb-px border-b-2 ' + (active.key === g.key ? 'font-semibold text-[#014A81] border-[#005B96]' : 'font-medium text-[#6b7787] border-transparent hover:text-[#0f1f2b]')}>
                {g.label}
              </button>
            ))}
          </div>
          <SoftwarePage page={active} p={p} pp={pp} />
        </>
      )}
    </div>
  );
}
