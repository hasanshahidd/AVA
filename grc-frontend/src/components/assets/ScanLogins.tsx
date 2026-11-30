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
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { KeyRound } from 'lucide-react';
import apiClient from '@/lib/api';

type Login = { id: number; name: string; type?: string; kind?: string; host?: string; port?: number | null; username?: string | null; status?: string | null };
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
  if (!q.data) return null;
  const { connection: c, credential_profile: p } = q.data;
  return (
    <div className={`rounded-[13px] border border-[#E2E5EC] bg-white ${className}`} data-scan-logins={assetId}>
      <div className="ix-head flex items-center gap-2" style={{ margin: 0, padding: '9px 14px 8px' }}>
        <KeyRound className="h-3.5 w-3.5 text-[#005B96]" />
        <h3 className="m-0 text-[12.5px]">Saved logins</h3>
      </div>
      <div className="flex flex-col gap-2 px-3.5 py-2.5 text-[12px] text-[#334155]">
        <div data-scan-login="connection">
          <span className="font-semibold text-[#0F172A]">CIS scans use: </span>
          {c ? (
            <>
              <span>{TYPE[c.type ?? ''] ?? c.type}</span>{' '}
              <span className="font-mono text-[11.5px]">{[c.username, c.host].filter(Boolean).join(' @ ')}{c.port ? `:${c.port}` : ''}</span>
              <span className="text-[#64748B]"> · saved as “{c.name}”{c.status ? ` · ${c.status}` : ''}</span>
            </>
          ) : <span className="text-[#64748B]">no saved login for this asset yet, so a CIS scan cannot run.</span>}
        </div>
        <div data-scan-login="credential_profile">
          <span className="font-semibold text-[#0F172A]">Discovery and vulnerability scans use: </span>
          {p ? (
            <>
              <span>{p.name}</span> <span className="font-mono text-[11.5px]">{p.username}</span>{' '}
              <Link href="/asset-discovery?tab=connections&r.view=logins" className="font-semibold text-[#005B96] hover:underline">view or change in Saved logins</Link>
            </>
          ) : <span className="text-[#64748B]">no discovery login linked to this asset.</span>}
        </div>
      </div>
    </div>
  );
}
