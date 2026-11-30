'use client';

/**
 * "Track as asset" for one installed software entry on one host. It first asks the question that decides
 * everything else: how is this software reached? The answers are the ways CAIVA already reaches things
 * (GET /assets/{host}/software-setup decides which apply; backend/grc/services/software_setup.py):
 *
 *   agent        the host runs the CAIVA agent: no login, nothing scanned remotely
 *   saved_login  a database, with a login from Saved logins (Asset Discovery > Connections)
 *   new_login    a database, with a new login: the connect wizard's database step (category, then the same
 *                SqlDbForm); the login is tested, saved into Saved logins and used for the CIS scans
 *   host_connection  CIS rules that run through the host's own login
 *   track        inventory only (desktop apps such as Google Chrome have no login of their own)
 *
 * Only the ways that can work are shown, each with one line saying why. Everything goes through
 * POST /assets/{host}/setup-software, which keeps the backend's gates (login test, agent rule, idempotency).
 */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Loader2, ShieldCheck } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { SqlDbForm, type SqlPlatformId } from '@/components/integrations/SqlDbForm';
import { PLATFORMS, PLATFORM_GROUPS } from '@/app/(dashboard)/admin/integrations/connect/page';
import apiClient, { assetsApi } from '@/lib/api';

export type SoftwareSetupEntry = {
  software_key: string | null;          // null: no scan identified it; the backend derives a key from the name
  name: string;
  version?: string;
  publisher?: string;
  promoted_asset_id?: number | null;
  /** older callers pass what the detected-software list knew; the drawer reads the live values itself */
  benchmark_available?: boolean; benchmark_name?: string; rule_count?: number;
};

type Way = { way: 'agent' | 'saved_login' | 'new_login' | 'host_connection' | 'track'; mode: string; title: string; why: string };
type SavedLogin = { id: number; name: string; username: string; port?: number | null; covers_host: boolean };
type Setup = {
  host: string; software_key: string; name: string; version?: string; promoted_asset_id?: number | null;
  kind: SqlPlatformId | null; kind_label: string | null; benchmark_name: string | null; rule_count: number;
  agent: { id: number; status: string } | null; saved_logins: SavedLogin[]; ways: Way[];
};

export type SoftwareSetupDrawerProps = {
  open: boolean;
  onClose: () => void;
  hostAssetId: number;
  hostName?: string;
  hostIp?: string;
  entry: SoftwareSetupEntry;
  /** Called after a successful setup so parents can invalidate queries. */
  onComplete?: () => void;
};

const DB_PLATFORMS = (PLATFORM_GROUPS.find((g) => g.key === 'databases')?.ids ?? []) as SqlPlatformId[];
const SAVED_LOGINS_HREF = '/asset-discovery?tab=connections&r.view=logins';

/* eslint-disable @typescript-eslint/no-explicit-any */
const errText = (e: any) => {
  const d = e?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (d?.message) return `${d.message}${d.hint ? `\n\nWhat to do: ${d.hint}` : ''}\n\nNo asset was created.`;
  return e?.message || 'Setup failed';
};

export function SoftwareSetupDrawer({ open, onClose, hostAssetId, hostName, hostIp, entry, onComplete }: SoftwareSetupDrawerProps) {
  const q = useQuery({
    queryKey: ['software-setup', hostAssetId, entry.software_key, entry.name, entry.version],
    queryFn: async () => (await apiClient.get<Setup>(`/assets/${hostAssetId}/software-setup`, {
      params: entry.software_key ? { software_key: entry.software_key } : { name: entry.name, version: entry.version ?? '' },
    })).data,
    enabled: open, retry: false,
  });
  const S = q.data;
  const [way, setWay] = useState<Way['way'] | null>(null);
  const [loginId, setLoginId] = useState<number | null>(null);
  const [engine, setEngine] = useState<SqlPlatformId | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<{ asset_id?: number; credential_id?: number | null; mode: string } | null>(null);

  useEffect(() => {        // first applicable way, the first saved login, the software's own engine
    if (!S) return;
    setWay((w) => w ?? S.ways[0]?.way ?? null);
    setLoginId((id) => id ?? S.saved_logins[0]?.id ?? null);
    setEngine((e) => e ?? S.kind);
  }, [S]);

  const base = { software_key: S?.software_key ?? entry.software_key ?? undefined, name: entry.name, version: entry.version };
  async function post(mode: string, extra: Record<string, unknown> = {}) {
    const r = await assetsApi.setupSoftware(hostAssetId, { mode: mode as any, ...base, software_key: base.software_key as string, ...extra });
    const d = r.data as { asset_id?: number; credential_id?: number | null };
    setDone({ asset_id: d?.asset_id, credential_id: d?.credential_id, mode });
    onComplete?.();
  }
  async function run(mode: string, extra: Record<string, unknown> = {}) {
    setBusy(true); setError(null);
    try { await post(mode, extra); } catch (e: any) { setError(errText(e)); } finally { setBusy(false); }
  }
  function handleClose() { setError(null); setDone(null); setBusy(false); onClose(); }

  const host = S?.host || hostName || hostIp || 'the host';
  const tracked = S?.promoted_asset_id ?? entry.promoted_asset_id ?? null;
  const chosen = S?.ways.find((w) => w.way === way) ?? null;
  const BTN = 'inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-[#005B96] px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-[#014A81] disabled:opacity-60';

  return (
    <RightSlidePanel isOpen={open} onClose={handleClose} title={entry.name || entry.software_key || 'Software'}
      subtitle={[entry.version, entry.publisher].filter(Boolean).join(' · ') || undefined} width="w-full max-w-lg">
      <div className="space-y-4" data-software-setup>
        <p className="m-0 text-xs text-slate-500">Installed on <span className="font-medium text-slate-700">{host}</span>{hostIp ? <span className="font-mono"> · {hostIp}</span> : null}</p>

        {q.isLoading && <p className="flex items-center gap-2 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />Checking how {entry.name} can be reached…</p>}
        {q.isError && <p className="rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900">{errText(q.error)}</p>}

        {tracked != null && !done && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
            Already tracked as <Link href={`/assets/${tracked}`} className="font-semibold text-[#005B96] hover:underline">Asset #{tracked}</Link>.
          </div>
        )}

        {done && (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900" data-setup-done>
            Now tracked as its own asset{done.asset_id != null && <>: <Link href={`/assets/${done.asset_id}`} className="font-semibold text-[#005B96] hover:underline" data-created-asset={done.asset_id}>Asset #{done.asset_id}</Link></>}.{' '}
            {done.mode === 'scan' ? <>Its login is in <Link href={SAVED_LOGINS_HREF} className="font-semibold text-[#005B96] hover:underline" data-saved-login={done.credential_id ?? ''}>Saved logins</Link>, and its CIS scans use it.</>
              : done.mode === 'agent' ? 'The host’s agent keeps reporting it; no login was stored.'
              : done.mode === 'host_connection' ? 'Its scans go through the host’s login.' : 'Inventory only: no login, no scans.'}
          </div>
        )}

        {S && tracked == null && !done && (
          <>
            {S.benchmark_name && (
              <div className="flex items-center gap-2 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2 text-[12.5px] text-[#014A81]">
                <ShieldCheck className="h-4 w-4 shrink-0" /><span><b>{S.rule_count}</b> CIS rules can check {entry.name} ({S.benchmark_name}).</span>
              </div>
            )}
            <div className="space-y-2" data-setup-ways>
              <p className="m-0 text-sm font-semibold text-slate-900">How is {entry.name} reached?</p>
              {S.ways.map((w) => (
                <label key={w.way} data-setup-way={w.way}
                  className={`flex cursor-pointer gap-3 rounded-lg border px-3.5 py-2.5 ${way === w.way ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-slate-200 bg-white'}`}>
                  {S.ways.length > 1 && <input type="radio" name="setup-way" className="mt-1 accent-[#005B96]" checked={way === w.way} onChange={() => { setWay(w.way); setError(null); }} />}
                  <span className="min-w-0">
                    <span className="block text-sm font-semibold text-slate-900">{w.title}</span>
                    <span className="mt-0.5 block text-[12.5px] leading-snug text-slate-600">{w.why}</span>
                  </span>
                </label>
              ))}
            </div>

            {error && <div className="whitespace-pre-line rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900" data-setup-error>{error}</div>}

            {chosen && ['agent', 'track', 'host_connection'].includes(chosen.way) && (
              <button type="button" disabled={busy} onClick={() => run(chosen.mode)} data-setup-go={chosen.way} className={BTN}>
                {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                {chosen.way === 'agent' ? 'Track it through the agent' : chosen.way === 'host_connection' ? 'Add it and scan through the host’s login' : 'Track it as an asset'}
              </button>
            )}

            {chosen?.way === 'saved_login' && (
              <div className="space-y-2.5" data-setup-saved>
                <label className="block text-[12.5px] font-semibold text-slate-800" htmlFor="sw-saved-login">Saved {S.kind_label} login</label>
                <select id="sw-saved-login" className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-2 text-sm" value={loginId ?? ''}
                  onChange={(e) => setLoginId(Number(e.target.value))}>
                  {S.saved_logins.map((l) => (
                    <option key={l.id} value={l.id}>{l.name} · {l.username}{l.port ? ` · port ${l.port}` : ''}{l.covers_host ? ' · for this host' : ''}</option>
                  ))}
                </select>
                <p className="m-0 text-[11.5px] text-slate-500">From <Link href={SAVED_LOGINS_HREF} className="font-semibold text-[#005B96] hover:underline">Saved logins</Link>. CAIVA tests it before anything is created.</p>
                <button type="button" disabled={busy || loginId == null} onClick={() => run('scan', { credential_id: loginId })} data-setup-go="saved_login" className={BTN}>
                  {busy && <Loader2 className="h-4 w-4 animate-spin" />}Test the login and add {entry.name}
                </button>
              </div>
            )}

            {chosen?.way === 'new_login' && engine && (
              <div className="space-y-3" data-setup-new>
                {/* the connect wizard's database step: category first, then the same form */}
                <div>
                  <p className="m-0 mb-1 text-[11px] font-bold uppercase tracking-[.05em] text-slate-500">Step 1 · Category</p>
                  <label className="block text-[12.5px] text-slate-700" htmlFor="sw-engine">Databases</label>
                  <select id="sw-engine" className="mt-1 w-full rounded-md border border-slate-300 bg-white px-2.5 py-2 text-sm" value={engine}
                    onChange={(e) => setEngine(e.target.value as SqlPlatformId)}>
                    {DB_PLATFORMS.map((id) => { const p = PLATFORMS.find((x) => x.id === id); return p ? <option key={id} value={id}>{p.label}</option> : null; })}
                  </select>
                </div>
                <div>
                  <p className="m-0 mb-1 text-[11px] font-bold uppercase tracking-[.05em] text-slate-500">Step 2 · Login, tested, then saved in Saved logins</p>
                  <SqlDbForm key={engine} platform={engine} embedded initialHostname={hostIp || hostName || ''} initialLabel={entry.name}
                    onCancel={handleClose} onSuccess={() => { /* done is set by onSubmitCredentials */ }}
                    onSubmitCredentials={async (creds) => { await post('scan', { ...creds, platform: engine }); }} />
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </RightSlidePanel>
  );
}
