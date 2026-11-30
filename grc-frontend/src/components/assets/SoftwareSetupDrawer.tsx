'use client';

import { useState } from 'react';
import Link from 'next/link';
import { ShieldCheck } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { SqlDbForm, softwareKeyToSqlPlatform } from '@/components/integrations/SqlDbForm';
import { assetsApi } from '@/lib/api';

// Prominent purple callout announcing that this software has a CIS benchmark in
// the library, and how many rules can actually run against it (the count is the
// scanner's real executable set — hollow auto-pass and manual rules already
// excluded server-side). Shown before the credential form so the operator sees
// WHY they're setting it up.
function BenchmarkCallout({
  ruleCount, benchmarkName, body,
}: { ruleCount: number; benchmarkName?: string; body: string }) {
  return (
    <div className="rounded-xl border border-purple-200 bg-purple-50 p-4">
      <div className="flex items-start gap-3">
        <div className="flex h-9 w-9 flex-none items-center justify-center rounded-lg bg-purple-100 text-purple-700">
          <ShieldCheck className="h-5 w-5" />
        </div>
        <div className="min-w-0">
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold leading-none text-purple-900">{ruleCount}</span>
            <span className="text-sm font-semibold text-purple-900">
              CIS rule{ruleCount === 1 ? '' : 's'} ready to run
            </span>
          </div>
          <p className="mt-1.5 text-sm leading-relaxed text-purple-800">{body}</p>
          {benchmarkName && (
            <p className="mt-2 font-mono text-[11px] text-purple-700 break-all">{benchmarkName}</p>
          )}
        </div>
      </div>
    </div>
  );
}

export type SoftwareSetupEntry = {
  software_key: string;
  name: string;
  version?: string;
  publisher?: string;
  benchmark_available?: boolean;
  benchmark_name?: string;
  rule_count?: number;
  promoted_asset_id?: number | null;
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

type Mode = 'scan' | 'host_connection' | 'track';

export function SoftwareSetupDrawer({
  open,
  onClose,
  hostAssetId,
  hostName,
  hostIp,
  entry,
  onComplete,
}: SoftwareSetupDrawerProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [createdId, setCreatedId] = useState<number | null>(null);   // the new asset, linked in the success message

  const sqlPlatform = softwareKeyToSqlPlatform(entry.software_key);
  const alreadyPromoted = Boolean(entry.promoted_asset_id);
  const ruleCount = entry.rule_count ?? 0;
  const subtitle = [entry.version, entry.publisher].filter(Boolean).join(' · ')
    || entry.software_key;
  const host = hostName || hostIp || 'the host';
  // The three ways the backend offers (POST /setup-software), in plain words. A way that cannot work for this
  // software stays visible, greyed, with the reason, so the user sees why it is not offered.
  const ways: { mode: Mode; title: string; body: string; ok: boolean; why: string }[] = [
    {
      mode: 'scan', title: 'Scan with its own login', ok: !!(sqlPlatform && entry.benchmark_available),
      body: 'For a database. You give a read-only login; CAIVA tests it, saves it encrypted and scans this software against its CIS rules with it.',
      why: sqlPlatform ? 'CAIVA has no CIS rules for this database version yet, so there is nothing to scan.' : 'Only databases have a login of their own.',
    },
    {
      mode: 'host_connection', title: 'Scan through the host’s login', ok: !!(entry.benchmark_available && !sqlPlatform),
      body: `Uses the login already saved for ${host}. No new login. Fails if ${host} has no working login.`,
      why: !entry.benchmark_available ? 'CAIVA has no CIS benchmark for this software yet, so there is nothing to scan.' : 'A database is scanned with its own login, not the host’s.',
    },
    {
      mode: 'track', title: 'Track only (no CIS results)', ok: true,
      body: 'Adds it to the inventory as its own asset, linked to the host. No login and no scans, so it gets no CIS results.',
      why: '',
    },
  ];
  const [mode, setMode] = useState<Mode>(() => ways.find((w) => w.ok)!.mode);

  async function runSetup(
    mode: 'scan' | 'host_connection' | 'track',
    extra?: Record<string, unknown>,
  ) {
    setBusy(true);
    setError(null);
    try {
      const r = await assetsApi.setupSoftware(hostAssetId, {
        mode,
        software_key: entry.software_key,
        ...extra,
      });
      setCreatedId((r.data as { asset_id?: number } | undefined)?.asset_id ?? null);
      setDone(true);
      onComplete?.();
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      // a failed gate (no host login, failed login test) says what happened and what to do; nothing was created
      setError(typeof d === 'string' ? d : d?.message ? `${d.message}${d.hint ? `

What to do: ${d.hint}` : ''}

No asset was created.` : e?.message || 'Setup failed');
    } finally {
      setBusy(false);
    }
  }

  function handleClose() {
    setError(null);
    setDone(false);
    setCreatedId(null);
    setBusy(false);
    onClose();
  }

  return (
    <RightSlidePanel
      isOpen={open}
      onClose={handleClose}
      title={entry.name || entry.software_key}
      subtitle={subtitle}
      width="w-full max-w-lg"
    >
      <div className="space-y-5">
        {(hostName || hostIp) && (
          <p className="text-xs text-slate-500">
            Host: <span className="font-medium text-slate-700">{hostName || '—'}</span>
            {hostIp ? <span className="font-mono text-slate-600"> · {hostIp}</span> : null}
          </p>
        )}

        {alreadyPromoted && entry.promoted_asset_id != null && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
            Already in inventory as asset{' '}
            <Link
              href={`/assets/${entry.promoted_asset_id}`}
              className="font-semibold text-primary-600 hover:underline"
            >
              #{entry.promoted_asset_id}
            </Link>
            .
          </div>
        )}

        {!alreadyPromoted && done && (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
            {createdId != null ? (
              <>
                Now tracked as its own asset:{' '}
                <Link href={`/assets/${createdId}`} className="font-semibold text-primary-600 hover:underline" data-created-asset={createdId}>
                  Asset #{createdId}
                </Link>
                .{' '}
                {mode === 'scan' ? 'Its login is saved (encrypted); the asset’s Compliance tab shows it and its scans use it.'
                  : mode === 'host_connection' ? 'Its scans go through the host’s login.'
                  : 'Inventory only: no login, no scans.'}
              </>
            ) : 'Software set up successfully.'}
          </div>
        )}

        {!alreadyPromoted && !done && (
          <div className="space-y-3" data-setup-ways>
            <p className="m-0 text-sm font-semibold text-slate-900">How should CAIVA track it?</p>
            {ways.map((w) => (
              <label key={w.mode} data-setup-way={w.mode}
                className={`flex gap-3 rounded-lg border px-3.5 py-3 ${w.ok ? 'cursor-pointer' : 'cursor-not-allowed opacity-60'} ${mode === w.mode ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-slate-200 bg-white'}`}>
                <input type="radio" name="setup-way" className="mt-1 accent-[#005B96]" checked={mode === w.mode} disabled={!w.ok}
                  onChange={() => { setMode(w.mode); setError(null); }} />
                <span className="min-w-0">
                  <span className="block text-sm font-semibold text-slate-900">{w.title}</span>
                  <span className="mt-0.5 block text-[12.5px] leading-snug text-slate-600">{w.ok ? w.body : w.why}</span>
                </span>
              </label>
            ))}
          </div>
        )}

        {!alreadyPromoted && !done && mode === 'scan' && sqlPlatform && (
          <div className="space-y-4">
            <BenchmarkCallout
              ruleCount={ruleCount}
              benchmarkName={entry.benchmark_name}
              body="Give it a read-only database login. CAIVA tests the login first; only when the test passes is the login saved (encrypted) and the asset created. Its CIS scans then use this saved login."
            />
            <SqlDbForm
              platform={sqlPlatform}
              embedded
              initialHostname={hostIp || hostName || ''}
              initialLabel={entry.name || entry.software_key}
              onCancel={handleClose}
              onSuccess={() => {
                setDone(true);
                onComplete?.();
              }}
              onSubmitCredentials={async (creds) => {
                const r = await assetsApi.setupSoftware(hostAssetId, {
                  mode: 'scan',
                  software_key: entry.software_key,
                  ...creds,
                });
                setCreatedId((r.data as { asset_id?: number } | undefined)?.asset_id ?? null);
              }}
            />
          </div>
        )}

        {!alreadyPromoted && !done && mode !== 'scan' && (
          <div className="space-y-3">
            {mode === 'host_connection' && (
              <BenchmarkCallout ruleCount={ruleCount} benchmarkName={entry.benchmark_name}
                body="Scans run through the login already saved for the host. No new login is needed." />
            )}
            {error && (
              <div className="whitespace-pre-line rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900" data-setup-error>
                {error}
              </div>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => runSetup(mode)}
              data-setup-go={mode}
              className={mode === 'host_connection'
                ? 'inline-flex w-full items-center justify-center rounded-md bg-[#005B96] px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-[#014A81] disabled:opacity-60'
                : 'inline-flex w-full items-center justify-center rounded-md border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-800 shadow-sm hover:bg-slate-50 disabled:opacity-60'}
            >
              {busy ? 'Adding…' : mode === 'host_connection' ? 'Add it and scan through the host’s login' : 'Track only (no CIS results)'}
            </button>
          </div>
        )}
      </div>
    </RightSlidePanel>
  );
}
