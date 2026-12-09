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
import { BrandLogo } from '@/components/ui/BrandLogo';
import { Mark, matches } from '@/lib/interactive/mark';

type Read = {
  key: string; name: string; software_key: string | null; version?: string | null; publisher?: string | null;
  install_path?: string | null; read_at?: string | null; read_version?: string | null;
  needs_login: boolean; read_by: 'host_agent' | 'credentialed_scan' | null; properties: Record<string, unknown>;
  kind_label?: string; detail?: Detail | null; icon?: string | null;
};
/** the host's in-depth read of the program (agent 1.3.6+ / credentialed scan), summed up for the row */
type Detail = { signed: boolean | null; signer: string | null; running: number; ports: number[]; services: number; autostart: number;
  folders: number; configs: number; file_types: number; via?: string | null };

/** what the row says about it: kind, signature, what runs, what was read (not the install path) */
function facts(r: Read): string {
  const d = r.detail;
  const parts: (string | null | undefined)[] = [r.kind_label];
  if (d) {
    parts.push(d.signed ? `signed${d.signer ? ` by ${d.signer}` : ''}` : d.signed === false ? 'not signed' : null);
    parts.push(d.running ? `running${d.ports.length ? ` · listens on ${d.ports.join(', ')}` : ''}` : 'not running');
    if (d.services) parts.push(`${d.services} service${d.services > 1 ? 's' : ''}`);
    if (d.autostart) parts.push('starts automatically');
    if (d.configs) parts.push(`${d.configs} config file${d.configs > 1 ? 's' : ''} read`);
  } else parts.push(r.publisher);
  return parts.filter(Boolean).join(' · ') || '—';
}

const FIRST = 15;
const chip = (bg: string, fg: string): React.CSSProperties => ({ background: bg, color: fg, borderRadius: 999, padding: '1px 7px', fontSize: 10.5, fontWeight: 600, whiteSpace: 'nowrap' });
const td: React.CSSProperties = { padding: '9px 10px', borderBottom: '1px solid #EEF1F3', verticalAlign: 'middle', background: '#FBFCFD' };

export function UntrackedSoftwareRows({ host, cols, canTrack, q: search = '' }: { host: { id: number; name?: string; ip_address?: string | null }; cols: number; canTrack: boolean; q?: string }) {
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
  const every = q.data ?? [];
  // opened by a search: only the software that matches it
  const items = search ? every.filter((r) => matches(search, r.name)) : every;
  const shown = all ? items : items.slice(0, FIRST);
  return (
    <>
      <tr data-untracked-head={host.id}>
        <td colSpan={cols} style={{ ...td, paddingLeft: 70, fontSize: 11.5, color: '#6B7787' }}>
          {search ? `Not tracked yet: ${items.length} of ${every.length} software on ${host.name} match “${search}”.`
            : `Not tracked yet: ${items.length} software on ${host.name}.`} Shown here, but not counted in the inventory, dashboards or risk until tracked as an asset.
        </td>
      </tr>
      {shown.map((r) => {
        // a database needs its own login for its schemas and users; it opens once the host read its files, service and config
        const opens = !r.needs_login || !!r.detail;
        return (
          <tr key={r.key} className="rrow" style={{ cursor: opens ? 'pointer' : 'default' }} data-untracked={r.key}
            onClick={opens ? () => router.push(`/assets/${host.id}/software/${encodeURIComponent(r.key)}`) : undefined}
            title={opens ? `Open ${r.name} on ${host.name}` : `${r.name} needs its own login: track it as an asset to add one`}>
            <td style={td} />
            <td style={td}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 11, paddingLeft: 24 }}>
                <span aria-hidden style={{ width: 18, flex: 'none', color: '#C4CCD3', textAlign: 'center' }}>└</span>
                <BrandLogo kind="software" id={r.key} name={r.name} iconSrc={r.icon} publisher={r.publisher} decorative />
                <div style={{ minWidth: 0 }}>
                  <span style={{ fontWeight: 600, color: '#3A4653' }}><Mark text={r.name} q={search} /></span>
                  <span style={{ display: 'flex', gap: 4, marginTop: 3 }}>
                    <span style={chip('#EEF1F3', '#6B7787')}>Not tracked</span>
                    {(() => {
                      const via = r.read_by ?? r.detail?.via ?? null;
                      return via ? <span style={chip('#CFF2E7', '#0B6B4F')} title={via === 'credentialed_scan' ? `${host.name}’s credentialed scan read it` : `${host.name}’s CAIVA agent read it`}>{via === 'credentialed_scan' ? 'Read by scan' : 'Read by agent'}</span>
                        : <span style={chip('#F1F3F5', '#8A95A1')} title={`Not read yet: ${host.name} needs CAIVA agent 1.3.6 or a credentialed scan`}>Not read yet</span>;
                    })()}
                    {r.needs_login && <span style={chip('#F6E7C2', '#8A5A0C')} title="It has its own users: its settings, users and roles need its own login or agent">Needs login</span>}
                  </span>
                </div>
              </div>
            </td>
            <td style={{ ...td, color: '#3A4653' }}>Software{r.version ? ` · ${r.version}` : ''}</td>
            <td colSpan={cols - 4} style={{ ...td, color: '#78838F', fontSize: 11.5 }}>{facts(r)}</td>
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
