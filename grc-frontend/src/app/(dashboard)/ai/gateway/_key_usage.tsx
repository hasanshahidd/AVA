'use client';

/** Where a provider account's key is used (/ai-keys): the "Watch where this key is used" switch and usage admin key
 *  on a provider account, and the "Where it's used" side panel (PCs holding the key, PCs calling the provider
 *  directly, what the provider reports). CAIVA only watches: it never stops a key. Keys never come back from the
 *  server: only a fingerprint and the last 4 characters. */
import { useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { Empty, Failed, Loading, TD, TH, Toggle, btn, compact, dateOnly, errText, input, label, usd, when } from '@/components/ai/ui';

export type Place = {
  host_id: number; host_name: string | null; kind: 'env' | 'file'; where: string; scope: string | null; user: string | null;
  app: string | null; origin: 'agent' | 'agentless'; first_seen: string | null; last_seen: string | null; gone_at: string | null;
};
type Sum = { key: string | null; requests: number; input_tokens: number; output_tokens: number; cached_tokens: number; cost_usd: number; account_key?: boolean };
type Usage = {
  supported: boolean; watching: boolean; usage_key_set: boolean; pulled_at: string | null; error: string | null; days: number;
  note: string | null; account_key_found?: boolean; by_day?: Sum[]; account_key_by_day?: Sum[]; by_model?: Sum[]; by_user?: Sum[];
  by_project?: Sum[]; by_key?: Sum[]; cost_by_item?: Sum[]; total_cost_usd?: number; total_tokens?: number;
};
type Direct = { supported: boolean; days?: number; pcs?: number; rows: { host_id: number; host_name: string | null; user: string | null;
  process: string | null; minutes: number; origin: string; last_seen: string | null }[] };
type AccountView = {
  account: { id: number; name: string; provider: string; api_key_hint: string | null; key_set: boolean; fingerprinted: boolean };
  holders: { pcs: number; places: Place[] }; direct: Direct; usage: Usage;
};
type ConnWatch = { id: number; name: string; provider: string; watch_usage: boolean; usage_key_set: boolean; usage_key_hint: string | null };

export const KEYS_QK = { sightings: ['ai-keys', 'sightings'], account: (id: number) => ['ai-keys', 'account', id] };
const PULLABLE = ['openai', 'anthropic'];

/** PCs and places holding one key. */
export function PlacesTable({ places }: { places: Place[] }) {
  if (!places.length) return <Empty title="Not found on any PC.">No agent or agentless scan has reported this key on a PC.</Empty>;
  return (
    <div className="overflow-x-auto">
      <table className={`w-full min-w-[640px] table-fixed border-collapse ${DENSE}`} data-key-places>
        <colgroup><col style={{ width: '20%' }} /><col style={{ width: '13%' }} /><col /><col style={{ width: '14%' }} /><col style={{ width: 82 }} /><col style={{ width: 110 }} /></colgroup>
        <thead><tr>
          <th className={TH}>PC</th><th className={TH}>User</th><th className={TH}>Where</th><th className={TH}>App</th><th className={TH}>Seen by</th><th className={TH}>Last seen</th>
        </tr></thead>
        <tbody>
          {places.map((p) => (
            <tr key={`${p.host_id}-${p.kind}-${p.where}`} className="border-b border-[#EEF1F4] last:border-0" style={p.gone_at ? { opacity: 0.55 } : undefined} data-key-place>
              <td className={TD}>
                <Link href={`/assets/${p.host_id}`} className={`block truncate font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{p.host_name ?? `Asset ${p.host_id}`}</Link>
              </td>
              <td className={`${TD} truncate`}>{p.user ?? <span style={{ color: T.muted }}>{p.scope === 'machine' ? 'all users' : '—'}</span>}</td>
              <td className={TD} title={p.where}>
                <span className="block truncate font-mono text-[11.5px]">{p.where}</span>
                <span className="text-[10.5px]" style={{ color: T.muted }}>{p.kind === 'env' ? 'environment variable' : 'file'}{p.scope ? ` · ${p.scope}` : ''}{p.gone_at ? ` · gone since ${dateOnly(p.gone_at)}` : ''}</span>
              </td>
              <td className={`${TD} truncate`}>{p.app ?? <span style={{ color: T.muted }}>—</span>}</td>
              <td className={TD}>{p.origin === 'agent' ? 'Agent' : 'Agentless'}</td>
              <td className={`${TD} tabular-nums`}>{when(p.last_seen)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SumTable({ title, rows, keyLabel, cost }: { title: string; rows?: Sum[]; keyLabel: string; cost?: boolean }) {
  if (!rows?.length) return null;
  return (
    <Box title={title}>
      <table className={`w-full table-fixed border-collapse ${DENSE}`}>
        <colgroup><col />{!cost && <><col style={{ width: 84 }} /><col style={{ width: 96 }} /><col style={{ width: 96 }} /></>}<col style={{ width: 84 }} /></colgroup>
        <thead><tr>
          <th className={TH}>{keyLabel}</th>
          {!cost && <><th className={`${TH} text-right`}>Requests</th><th className={`${TH} text-right`}>Input tokens</th><th className={`${TH} text-right`}>Output tokens</th></>}
          <th className={`${TH} text-right`}>Cost</th>
        </tr></thead>
        <tbody>
          {rows.slice(0, 50).map((r) => (
            <tr key={r.key ?? '-'} className="border-b border-[#EEF1F4] last:border-0">
              <td className={`${TD} truncate`} title={r.key ?? undefined}>
                <span className="font-mono text-[11.5px]">{r.key ?? <span style={{ color: T.muted }}>not reported</span>}</span>
                {r.account_key && <span className="ml-1.5 rounded-full bg-[#E8F1FB] px-1.5 text-[10px] font-semibold" style={{ color: T.base }}>this account&apos;s key</span>}
              </td>
              {!cost && <>
                <td className={`${TD} text-right tabular-nums`}>{r.requests ? compact(r.requests) : '—'}</td>
                <td className={`${TD} text-right tabular-nums`}>{compact(r.input_tokens)}</td>
                <td className={`${TD} text-right tabular-nums`}>{compact(r.output_tokens)}</td>
              </>}
              <td className={`${TD} text-right tabular-nums`}>{r.cost_usd ? usd(r.cost_usd) : '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Box>
  );
}

function ProviderUsage({ v, canEdit }: { v: AccountView; canEdit: boolean }) {
  const qc = useQueryClient();
  const u = v.usage;
  const pull = useMutation({
    mutationFn: async () => (await apiClient.post<AccountView & { ok: boolean; message: string }>(`/ai-keys/accounts/${v.account.id}/refresh`)).data,
    onSuccess: (d) => qc.setQueryData(KEYS_QK.account(v.account.id), d),
  });
  if (!u.supported) return <Empty title="Provider usage not available.">{u.note ?? 'CAIVA cannot read this provider\'s usage report.'}</Empty>;
  if (!u.usage_key_set) {
    return <Empty title="No usage admin key yet.">Enter the provider&apos;s usage admin key on this account (open the account, then &ldquo;Watch where this key is used&rdquo;) to see what the provider reports.</Empty>;
  }
  return (
    <div className="flex flex-col gap-3" data-provider-usage>
      <div className="flex flex-wrap items-center gap-2 text-[12px]" style={{ color: T.muted }}>
        <span>Last {u.days} days, as the provider reports them for the whole organisation · read {u.pulled_at ? when(u.pulled_at) : 'never'}{u.watching ? ' · read again every hour' : ''}.</span>
        <span className="flex-1" />
        {canEdit && (
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.base }} disabled={pull.isPending} onClick={() => pull.mutate()} data-action="refresh-usage">
            <RefreshCw size={13} aria-hidden className={pull.isPending ? 'animate-spin' : undefined} /> {pull.isPending ? 'Reading…' : 'Refresh'}
          </button>
        )}
      </div>
      {(pull.data && !pull.data.ok ? pull.data.message : u.error) && <Failed message={(pull.data && !pull.data.ok ? pull.data.message : u.error) as string} />}
      {pull.isError && <Failed message={errText(pull.error, 'read the usage of')} />}
      {u.pulled_at && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {[['Tokens', compact(u.total_tokens)], ['Cost', usd(u.total_cost_usd)],
            ['This account\'s key', u.account_key_found ? 'found in the report' : `not matched (••••${v.account.api_key_hint ?? ''})`]].map(([k, val]) => (
            <div key={k} className="rounded-lg border px-3 py-2" style={{ borderColor: T.border }}>
              <div className="text-[11px]" style={{ color: T.muted }}>{k}</div><div className="text-[15px] font-bold" style={{ color: T.text }}>{val}</div>
            </div>
          ))}
        </div>
      )}
      <SumTable title="By day" rows={u.by_day} keyLabel="Day (UTC)" />
      <SumTable title="By API key" rows={u.by_key} keyLabel="Key" />
      <SumTable title="By model" rows={u.by_model} keyLabel="Model" />
      <SumTable title="By user" rows={u.by_user?.filter((r) => r.key)} keyLabel="User" />
      <SumTable title={v.account.provider === 'anthropic' ? 'By workspace' : 'By project'} rows={u.by_project} keyLabel={v.account.provider === 'anthropic' ? 'Workspace' : 'Project'} />
      <SumTable title="Cost by line item" rows={u.cost_by_item} keyLabel="Line item" cost />
    </div>
  );
}

/** The "Where it's used" side panel of one provider account. */
export function WhereUsedPanel({ connId, canEdit, onClose }: { connId: number; canEdit: boolean; onClose: () => void }) {
  const q = useQuery({ queryKey: KEYS_QK.account(connId), queryFn: async () => (await apiClient.get<AccountView>(`/ai-keys/accounts/${connId}`)).data });
  const v = q.data;
  return (
    <RightSlidePanel isOpen onClose={onClose} title={v ? `Where ${v.account.name}'s key is used` : 'Where the key is used'}
      subtitle={v?.account.api_key_hint ? `Key ••••${v.account.api_key_hint}` : undefined} width="w-full max-w-4xl">
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /> : !v ? <Loading what="where the key is used" /> : (
        <div className="flex flex-col gap-3" data-where-used>
          <p className="text-[12px]" style={{ color: T.muted }}>
            CAIVA only watches this key: it cannot stop it. To stop a PC using it, replace the key at the provider and give the new one only where it belongs.
          </p>
          <Box title={`PCs holding this key (${v.holders.pcs})`}
            sub={!v.account.key_set ? 'This account has no saved key, so CAIVA cannot recognise it on PCs.' : 'Found by the agent or the agentless scan in an environment variable or an app\'s config file.'}>
            <PlacesTable places={v.holders.places} />
          </Box>
          <Box title={`PCs calling ${v.account.name}'s provider directly${v.direct.pcs != null ? ` (${v.direct.pcs})` : ''}`}
            sub={v.direct.supported ? `Programs that reached the provider's API in the last ${v.direct.days} days (AI network watch; browsers and chat apps left out). Any key could be in use.` : undefined}>
            {!v.direct.supported ? <Empty title="Not watched for this provider.">The AI network watch does not track this provider&apos;s API.</Empty>
              : !v.direct.rows.length ? <Empty title="No PC called the provider directly." />
                : (
                  <table className={`w-full table-fixed border-collapse ${DENSE}`}>
                    <thead><tr><th className={TH}>PC</th><th className={TH}>Program</th><th className={TH}>User</th><th className={`${TH} text-right`}>Minutes</th><th className={TH}>Last seen</th></tr></thead>
                    <tbody>
                      {v.direct.rows.map((r) => (
                        <tr key={`${r.host_id}-${r.process}-${r.user}`} className="border-b border-[#EEF1F4] last:border-0">
                          <td className={TD}><Link href={`/assets/${r.host_id}`} className={`block truncate font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{r.host_name ?? `Asset ${r.host_id}`}</Link></td>
                          <td className={`${TD} truncate font-mono text-[11.5px]`}>{r.process ?? 'unknown program'}</td>
                          <td className={`${TD} truncate`}>{r.user ?? '—'}</td>
                          <td className={`${TD} text-right tabular-nums`}>{compact(r.minutes)}</td>
                          <td className={`${TD} tabular-nums`}>{when(r.last_seen)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
          </Box>
          <Box title="What the provider reports" sub="Usage and cost from the provider's own admin report: who used the organisation's keys, which models, which days.">
            <div className="p-3"><ProviderUsage v={v} canEdit={canEdit} /></div>
          </Box>
        </div>
      )}
    </RightSlidePanel>
  );
}

/** "Watch where this key is used" switch and the optional usage admin key, inside a saved provider account's form. */
export function KeyWatch({ conn, ro, onSaved, onOpen }: { conn: ConnWatch; ro: boolean; onSaved: () => void; onOpen: () => void }) {
  const [watch, setWatch] = useState(conn.watch_usage);
  const [key, setKey] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async (next: { watch_usage: boolean; usage_key?: string }) => {
    setBusy(true); setMsg(null);
    try {
      await apiClient.put(`/ai-keys/accounts/${conn.id}/watch`, next);
      setKey(''); setMsg('Saved.'); onSaved();
    } catch (e) { setMsg(errText(e)); } finally { setBusy(false); }
  };
  const pullable = PULLABLE.includes(conn.provider);
  return (
    <div className="flex flex-col gap-2 border-t pt-3" style={{ borderColor: T.border }} data-key-watch>
      <Toggle checked={watch} disabled={ro || busy} title="Watch where this key is used" onChange={(v) => { setWatch(v); save({ watch_usage: v }); }}>
        Shows which PCs hold this key and which call the provider directly. With a usage admin key, CAIVA also reads the provider&apos;s own report every hour. CAIVA only watches: it never blocks the key.
      </Toggle>
      {pullable ? (
        <label className={label}>Usage admin key (optional)
          <input type="password" value={key} disabled={ro || busy} onChange={(e) => setKey(e.target.value)} className={input} style={{ borderColor: T.border, color: T.text }}
            placeholder={conn.usage_key_set ? `Saved ••••${conn.usage_key_hint ?? ''}: leave blank to keep it` : conn.provider === 'openai' ? 'OpenAI Admin key (sk-admin-…)' : 'Anthropic Admin API key (sk-ant-admin…)'}
            data-field="usage_key" autoComplete="new-password" spellCheck={false} />
          <span className="text-[11px] font-normal" style={{ color: T.muted }}>
            A separate organisation key that may read usage and cost reports: in OpenAI an &ldquo;Admin key&rdquo; (Organization settings → Admin keys),
            in Anthropic an &ldquo;Admin API key&rdquo; (Console → Settings → Admin keys). CAIVA only reads the usage and cost reports and the list of
            API keys with it, but the provider gives admin keys wider rights, so create one for CAIVA alone. Stored encrypted, never shown again.
          </span>
        </label>
      ) : (
        <p className="text-[11.5px]" style={{ color: T.muted }}>
          {conn.provider === 'azure_openai' ? 'Usage from Azure Monitor is not connected yet: CAIVA shows the PCs only.' : 'CAIVA cannot read this provider\'s usage report: it shows the PCs only.'}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {pullable && !ro && (
          <button type="button" className={btn} style={{ borderColor: T.base, color: T.base }} disabled={busy || !key.trim()} onClick={() => save({ watch_usage: watch, usage_key: key.trim() })} data-action="save-usage-key">Save usage key</button>
        )}
        {pullable && !ro && conn.usage_key_set && (
          <button type="button" className={btn} style={{ borderColor: T.border, color: T.danger }} disabled={busy} onClick={() => save({ watch_usage: watch, usage_key: '' })}>Remove usage key</button>
        )}
        <button type="button" className={btn} style={{ borderColor: T.border, color: T.base }} onClick={onOpen} data-action="where-used">Where it&apos;s used</button>
        {msg && <span role="status" className="text-[12px] font-semibold" style={{ color: msg === 'Saved.' ? T.success : T.danger }}>{msg}</span>}
      </div>
    </div>
  );
}

/** Used by Providers & routes to refresh both lists after a watch change. */
export function useRefreshKeys() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: ['ai-keys'] });
}
