'use client';

/**
 * Register dropdown under a host: every software on it that is not an asset yet (GET /assets/{id}/software-reads).
 * Owner rule 2026-12-07: shown at once, openable (what the host's agent read for it), but never counted in the
 * inventory, dashboards or risk posture until "Track as asset" makes it an asset.
 */
import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import apiClient from '@/lib/api';
import { TrackSoftware } from '@/components/assets/TrackSoftware';

type Read = {
  key: string; name: string; software_key: string | null; version?: string | null; publisher?: string | null;
  install_path?: string | null; read_at?: string | null; read_version?: string | null;
  needs_login: boolean; read_by: 'host_agent' | 'credentialed_scan' | null; properties: Record<string, unknown>;
};

const FIRST = 15;
const chip = (bg: string, fg: string): React.CSSProperties => ({ background: bg, color: fg, borderRadius: 999, padding: '1px 7px', fontSize: 10.5, fontWeight: 600, whiteSpace: 'nowrap' });
const td: React.CSSProperties = { padding: '9px 10px', borderBottom: '1px solid #EEF1F3', verticalAlign: 'middle', background: '#FBFCFD' };

export function UntrackedSoftwareRows({ host, cols, canTrack }: { host: { id: number; name?: string; ip_address?: string | null }; cols: number; canTrack: boolean }) {
  const qc = useQueryClient();
  const [all, setAll] = useState(false);
  const router = useRouter();
  const q = useQuery({
    queryKey: ['software-reads', host.id],
    queryFn: async () => (await apiClient.get<{ items: Read[] }>(`/assets/${host.id}/software-reads`)).data.items,
    staleTime: 60000,
  });
  if (q.isLoading) return <tr><td colSpan={cols} style={{ ...td, color: '#78838F', paddingLeft: 70 }}>Loading the software on {host.name}…</td></tr>;
  if (q.isError) return <tr><td colSpan={cols} style={{ ...td, color: '#A32B2B', paddingLeft: 70 }}>Could not load the software on {host.name}.</td></tr>;
  const items = q.data ?? [];
  const shown = all ? items : items.slice(0, FIRST);
  return (
    <>
      <tr data-untracked-head={host.id}>
        <td colSpan={cols} style={{ ...td, paddingLeft: 70, fontSize: 11.5, color: '#6B7787' }}>
          Not tracked yet: {items.length} software on {host.name}. Shown here, but not counted in the inventory, dashboards or risk until tracked as an asset.
        </td>
      </tr>
      {shown.map((r) => {
        // a database needs its own login: no page until it is tracked; everything else opens like an asset
        const opens = !r.needs_login;
        return (
          <tr key={r.key} className="rrow" style={{ cursor: opens ? 'pointer' : 'default' }} data-untracked={r.key}
            onClick={opens ? () => router.push(`/assets/${host.id}/software/${encodeURIComponent(r.key)}`) : undefined}
            title={opens ? `Open ${r.name} on ${host.name}` : `${r.name} needs its own login: track it as an asset to add one`}>
            <td style={td} />
            <td style={td}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 11, paddingLeft: 24 }}>
                <span aria-hidden style={{ width: 18, flex: 'none', color: '#C4CCD3', textAlign: 'center' }}>└</span>
                <span style={{ width: 26, height: 26, borderRadius: 7, fontSize: 12, background: '#EEF1F3', color: '#78838F', display: 'grid', placeItems: 'center', fontWeight: 600, flex: 'none' }}>{r.name.match(/[a-z0-9]/i)?.[0]?.toUpperCase() || '?'}</span>
                <div style={{ minWidth: 0 }}>
                  <span style={{ fontWeight: 600, color: '#3A4653' }}>{r.name}</span>
                  <span style={{ display: 'flex', gap: 4, marginTop: 3 }}>
                    <span style={chip('#EEF1F3', '#6B7787')}>Not tracked</span>
                    {r.read_by ? <span style={chip('#CFF2E7', '#0B6B4F')} title={r.read_by === 'credentialed_scan' ? `${host.name}’s credentialed scan read it (no login)` : `${host.name}’s CAIVA agent read it (no login)`}>{r.read_by === 'credentialed_scan' ? 'Read by scan' : 'Read by agent'}</span>
                      : r.needs_login ? <span style={chip('#F6E7C2', '#8A5A0C')} title="It has its own users: it needs its own login or agent">Needs login</span> : null}
                  </span>
                </div>
              </div>
            </td>
            <td style={{ ...td, color: '#3A4653' }}>Software{r.version ? ` · ${r.version}` : ''}</td>
            <td colSpan={cols - 4} style={{ ...td, color: '#78838F', fontSize: 11.5 }}>{[r.publisher, r.install_path].filter(Boolean).join(' · ') || '—'}</td>
            <td style={{ ...td, textAlign: 'right' }} onClick={(e) => e.stopPropagation()}>
              <TrackSoftware canTrack={canTrack} onDone={() => qc.invalidateQueries({ queryKey: ['software-reads', host.id] })}
                t={{ hostId: host.id, hostName: host.name, hostIp: host.ip_address ?? undefined, softwareKey: r.software_key, name: r.name, version: r.version ?? undefined }} />
            </td>
          </tr>
        );
      })}
      {items.length > FIRST && (
        <tr><td colSpan={cols} style={{ ...td, paddingLeft: 70 }}>
          <button type="button" onClick={() => setAll(!all)} style={{ border: 'none', background: 'transparent', color: '#005B96', fontWeight: 600, fontSize: 12, cursor: 'pointer' }}>
            {all ? 'Show fewer' : `Show all ${items.length}`}
          </button>
        </td></tr>
      )}
    </>
  );
}
