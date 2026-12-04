'use client';

/**
 * "Saved logins" of one asset, read with the rules the scans use (GET /assets/{id}/scan-logins; never a secret):
 *   CIS scan login  - the encrypted IntegrationConnection a per-asset CIS scan binds to. A database set up as its
 *                     own asset with "Scan with its own login" gets its own; a host's WinRM / SSH login is one too.
 *   Discovery login - the agentless CredentialProfile (`credential_profile_id`) discovery promoted the host with,
 *                     which the vulnerability-scan launcher uses as "the host's own login". Managed with the other
 *                     saved logins under Asset Discovery -> Connections -> Saved logins.
 * The two are separate stores; each line says which one it is and links where that store is managed.
 */
import { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { KeyRound, Pencil } from 'lucide-react';
import apiClient from '@/lib/api';
import { DB_LOGIN_KINDS, EditDbLogin, type DbLogin } from './EditDbLogin';

type Login = { id: number; name: string; type?: string; kind?: string; host?: string; port?: number | null; username?: string | null; status?: string | null; database?: string | null; domain?: string | null; secret_kind?: string | null; via_agent?: boolean; agent_login?: string | null };
type ScanLoginsRes = { asset_id: number; connection: Login | null; credential_profile: Login | null };

const TYPE: Record<string, string> = {
  postgres_sql: 'PostgreSQL login', mssql_sql: 'SQL Server login', mysql_sql: 'MySQL login', oracle_sql: 'Oracle login',
  windows_winrm: 'Windows login (WinRM)', linux_ssh: 'Linux login (SSH)', netdev_ssh: 'Network device login (SSH)',
};

export function ScanLogins({ assetId, className = '' }: { assetId: number; className?: string }) {
  const q = useQuery({
    queryKey: ['asset-scan-logins', assetId],
    queryFn: async () => (await apiClient.get<ScanLoginsRes>(`/assets/${assetId}/scan-logins`)).data,
    retry: false,
  });
  const [editing, setEditing] = useState<DbLogin | null>(null);
  if (!q.data) return null;
  const { connection: c, credential_profile: p } = q.data;
  // a login is edited where it is saved (the profile); its CIS-scan connection follows, bound to this asset
  const editable = p && DB_LOGIN_KINDS.includes(p.kind ?? '');
  const editProfile = () => p && setEditing({ id: p.id, name: p.name, kind: p.kind ?? '', username: p.username, port: p.port ?? null,
    domain: p.domain ?? null, secret_kind: p.secret_kind ?? null, test_host: c?.host ?? null });
  return (
    <div className={`rounded-[13px] border border-[#E2E5EC] bg-white ${className}`} data-scan-logins={assetId}>
      <div className="ix-head flex items-center gap-2" style={{ margin: 0, padding: '9px 14px 8px' }}>
        <KeyRound className="h-3.5 w-3.5 text-[#005B96]" />
        <h3 className="m-0 text-[12.5px]">Saved logins</h3>
      </div>
      <div className="flex flex-col gap-2 px-3.5 py-2.5 text-[12px] text-[#334155]">
        <div data-scan-login="connection">
          <span className="font-semibold text-[#0F172A]">CIS scans use: </span>
          {c?.via_agent ? (
            <span>its CAIVA agent, on the host{c.agent_login ? ` with ${c.agent_login}` : ''} <span className="text-[#64748B]">· the login never leaves the host · “{c.name}”</span></span>
          ) : c ? (
            <>
              <span>{TYPE[c.type ?? ''] ?? c.type}</span>{' '}
              <span className="font-mono text-[11.5px]">{[c.username, c.host].filter(Boolean).join(' @ ')}{c.port ? `:${c.port}` : ''}</span>
              <span className="text-[#64748B]"> · saved as “{c.name}”{c.status ? ` · ${c.status}` : ''}</span>
              {editable && (
                <button type="button" data-edit-login={p!.id} onClick={() => setEditing({ id: p!.id, name: p!.name, kind: p!.kind ?? '', username: c.username, port: c.port, host: p!.host ?? null, database: p!.database ?? null })}
                  className="ml-2 inline-flex cursor-pointer items-center gap-1 rounded-[6px] border border-[#005B96] bg-white px-1.5 py-[1px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">
                  <Pencil className="h-3 w-3" />Edit login</button>
              )}
            </>
          ) : <span className="text-[#64748B]">no saved login for this asset yet, so a CIS scan cannot run.</span>}
        </div>
        <div data-scan-login="credential_profile">
          <span className="font-semibold text-[#0F172A]">Discovery and vulnerability scans use: </span>
          {p ? (
            <>
              <span>{p.name}</span> <span className="font-mono text-[11.5px]">{p.username}</span>{' '}
              {!editable && (
                <button type="button" data-edit-login={p.id} onClick={editProfile} aria-label={`Edit login ${p.name}`} title="Change user, password or port (tested on this host before saving)"
                  className="mr-2 inline-flex cursor-pointer items-center gap-1 rounded-[6px] border border-[#005B96] bg-white px-1.5 py-[1px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">
                  <Pencil className="h-3 w-3" aria-hidden />Edit login</button>
              )}
              <Link href="/asset-discovery?tab=connections&r.view=logins" className="font-semibold text-[#005B96] hover:underline">view all saved logins</Link>
            </>
          ) : <span className="text-[#64748B]">no discovery login linked to this asset.</span>}
        </div>
      </div>
      {editing && <EditDbLogin login={editing} onClose={() => setEditing(null)} />}
    </div>
  );
}
