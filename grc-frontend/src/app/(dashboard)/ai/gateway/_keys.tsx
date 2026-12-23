'use client';

/** "CAIVA's own model" tab: the gateway keys whose calls run on CAIVA's built-in model (CAIVA's key, CAIVA's
 *  bill, on the AI usage page), one per app, team or person, with their owner and this month's use against their
 *  budget. Administrators create a key or issue keys for several people at once (each secret shown once, then only
 *  its prefix and last four; _bulk.tsx), change its owner, limits, budget, models, expiry and capture, or revoke it.
 *  Each key shows its refused attempts (revoked, expired, blocked PC). A key uses one account (owner 2026-12-14): an
 *  older key not bound to one is listed here, highlighted, until an administrator picks its account. The keys of the
 *  organization's own AI accounts are listed under each account on the other tab (AccountKeys, KeyPanel). */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy, KeyRound, Plus, Users } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, errText, getKeys, getRoutes, type GatewayKey, type Issued, type KeyBody, type OwnerType } from './_api';
import { Connect } from './_connect';
import { BulkForm, Issued as IssuedList, OWNER_TYPES } from './_bulk';
import { CostTotal, money } from './_parts';
import { FailoverEditor } from './_failover';
import { Empty, Failed, Loading, StatusChip, TD, TH, UsageBar, btn, compact, dateOnly, input, label, primary, usd, when } from '@/components/ai/ui';

const EMPTY: KeyBody = {
  name: '', owner: null, owner_type: null, owner_email: null, owner_team: null, app_tag: null, allowed_routes: null, budget_tokens: null, budget_usd: null, budget_mode: 'block',
  rpm_limit: null, tpm_limit: null, max_concurrent: null, max_output_tokens: null, expires_at: null, capture: true, connection_id: null,
};
/** The first key of an account just added (owner: "Save and get key"): every model of the account, no limits yet. */
export async function firstKeyFor(connectionId: number, name: string): Promise<string> {
  return (await apiClient.post<{ key: string }>('/ai-gateway/keys', { ...EMPTY, name, connection_id: connectionId })).data.key;
}

/** Delete a revoked key from the list, after a confirm; its past calls stay in Activity. */
function useDeleteKey() {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: async (k: GatewayKey) => (await apiClient.delete(`/ai-gateway/keys/${k.id}`)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: QK.keys }),
  });
  const ask = async (k: GatewayKey) => {
    if (await confirmDialog({ title: 'Delete key', danger: true, confirmLabel: 'Delete key',
      message: `Delete the revoked key "${k.name}" from the list? Its past calls stay in Activity.` })) m.mutate(k);
  };
  return { ask, m };
}

const bodyOf = (k: GatewayKey): KeyBody => ({
  name: k.name, owner: k.owner, owner_type: k.owner_type, owner_email: k.owner_email, owner_user_id: k.owner_user_id ?? null, owner_team: k.owner_team, app_tag: k.app_tag,
  allowed_routes: k.allowed_routes, budget_tokens: k.budget_tokens, budget_usd: k.budget_usd, budget_mode: k.budget_mode,
  rpm_limit: k.rpm_limit, tpm_limit: k.tpm_limit, max_concurrent: k.max_concurrent, max_output_tokens: k.max_output_tokens,
  expires_at: k.expires_at, capture: k.capture, connection_id: k.connection_id,
});
/** How an account reads: CAIVA's built-in one, or one of the organization's own. */
export const accountName = (c: { source?: string | null; name: string }) => (c.source === 'caiva' ? "CAIVA's own model" : `Your own AI account: ${c.name}`);

const num = (v: string) => (v.trim() === '' ? null : Number(v));
const dayInput = (iso: string | null) => (iso ? iso.slice(0, 10) : '');

type OrgUser = { id: number; email: string; display_name?: string | null; username?: string | null; department?: string | null };
type OrgTeam = { id: number; name: string; is_active?: boolean };
const personName = (u: OrgUser) => u.display_name || u.username || u.email;

function KeyForm({ initial, onDone, editing }: { initial: KeyBody; editing: GatewayKey | null; onDone: (created?: string) => void }) {
  const qc = useQueryClient();
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const [f, setF] = useState<KeyBody>(initial);
  const set = <K extends keyof KeyBody>(k: K, v: KeyBody[K]) => setF((x) => ({ ...x, [k]: v }));
  // the organization's users and teams (Administration) to pick from; without the right to list them, typing still works
  const users = useQuery({ queryKey: ['admin', 'users', 'pick'], queryFn: async () => (await apiClient.get<OrgUser[]>('/admin/users')).data, retry: false, staleTime: 300_000 });
  const teamsQ = useQuery({ queryKey: ['admin', 'teams', 'pick'], queryFn: async () => (await apiClient.get<OrgTeam[]>('/admin/teams')).data, retry: false, staleTime: 300_000 });
  const people = (users.data ?? []).filter((u) => u.email);
  const teams = (teamsQ.data ?? []).filter((t) => t.is_active !== false);
  const pickOwner = (v: string) => {
    const u = people.find((x) => personName(x) === v);
    setF((x) => u ? { ...x, owner: v, owner_type: 'person' as OwnerType, owner_email: u.email, owner_user_id: u.id, owner_team: x.owner_team ?? u.department ?? null }
      : { ...x, owner: v || null, owner_user_id: null });
  };
  const save = useMutation({
    mutationFn: async () => {
      const body = { ...f, name: f.name.trim(), expires_at: f.expires_at ? `${f.expires_at.slice(0, 10)}T23:59:59Z` : null };
      return editing
        ? (await apiClient.put<GatewayKey>(`/ai-gateway/keys/${editing.id}`, body)).data
        : (await apiClient.post<GatewayKey & { key: string }>('/ai-gateway/keys', body)).data;
    },
    onSuccess: (k) => { qc.invalidateQueries({ queryKey: QK.keys }); onDone('key' in k ? (k as { key: string }).key : undefined); },
  });
  // a key uses one account: only its models are offered; an unbound (older) key picks its account here first
  const conns = routes.data?.connections ?? [];
  const account = conns.find((c) => c.id === f.connection_id);
  const choose = editing?.account_kind === 'mixed';
  const routesOf = (id: number | null) => (routes.data?.routes ?? []).filter((r) => r.connection_id === id).map((r) => r.name);
  const pickAccount = (id: number) => setF((x) => {
    const on = new Set(routesOf(id));
    return { ...x, connection_id: id, allowed_routes: x.allowed_routes && x.allowed_routes.filter((n) => on.has(n)) };
  });
  const names = routesOf(f.connection_id);
  const limited = f.allowed_routes !== null;
  const bad = !f.name.trim() || f.connection_id == null || [f.budget_tokens, f.budget_usd, f.rpm_limit, f.tpm_limit, f.max_concurrent, f.max_output_tokens].some((v) => v != null && (!Number.isFinite(v) || v <= 0));
  const field = `${input} ${focusRing}`;
  return (
    <form id="gateway-key-form" className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!bad) save.mutate(); }}>
      {save.isError && <Failed message={errText(save.error)} />}
      {choose ? (
        <fieldset className="flex flex-col gap-1.5 rounded-md border px-3 py-2" style={{ borderColor: '#FDE68A', background: '#FFFBEB' }} data-pick-account>
          <legend className="px-1 text-[12px] font-semibold" style={{ color: '#92400E' }}>This key can reach both accounts. Pick the one it uses:</legend>
          {conns.map((c) => (
            <label key={c.id} className="flex items-center gap-2 text-[12.5px]">
              <input type="radio" name="gw-key-account" className={focusRing} checked={f.connection_id === c.id} onChange={() => pickAccount(c.id)} />
              <span style={{ color: T.text }}>{accountName(c)}</span><span className="text-[11px]" style={{ color: T.muted }}>{c.provider_label}</span>
            </label>
          ))}
        </fieldset>
      ) : (
        <p className="m-0 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }} data-key-account={account?.source === 'caiva' ? 'caiva' : 'own'}>
          Calls with this key go to <b style={{ color: T.text }}>{account ? accountName(account) : 'its account'}</b>{account ? ` (${account.provider_label})` : ''} only.
        </p>
      )}
      <div className="grid grid-cols-2 gap-3">
        <label className={`${label} col-span-2`}>Name<input className={field} style={{ borderColor: T.border }} value={f.name} maxLength={120} required autoFocus
          onChange={(e) => set('name', e.target.value)} placeholder="e.g. Customer support bot" /></label>
        <label className={label}>Owner<input className={field} style={{ borderColor: T.border }} value={f.owner ?? ''} maxLength={200} list="gw-owner-users"
          onChange={(e) => pickOwner(e.target.value)} placeholder="Pick a user, or type a team or app" /></label>
        <label className={label}>Owner is a
          <select className={field} style={{ borderColor: T.border }} value={f.owner_type ?? ''} onChange={(e) => set('owner_type', (e.target.value || null) as OwnerType | null)}>
            <option value="">Not set</option>{OWNER_TYPES.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
        <label className={label}>Owner e-mail <span className="font-normal" style={{ color: T.muted }}>(gets the budget alerts)</span>
          <input type="email" className={field} style={{ borderColor: T.border }} value={f.owner_email ?? ''} maxLength={200} list="gw-owner-emails" onChange={(e) => set('owner_email', e.target.value || null)} /></label>
        <label className={label}>Team<input className={field} style={{ borderColor: T.border }} value={f.owner_team ?? ''} maxLength={120} list="gw-owner-teams" onChange={(e) => set('owner_team', e.target.value || null)} /></label>
        <datalist id="gw-owner-users">{people.map((u) => <option key={u.id} value={personName(u)}>{u.email}</option>)}</datalist>
        <datalist id="gw-owner-emails">{people.map((u) => <option key={u.id} value={u.email}>{personName(u)}</option>)}</datalist>
        <datalist id="gw-owner-teams">{teams.map((t) => <option key={t.id} value={t.name} />)}</datalist>
        <label className={label}>App tag<input className={field} style={{ borderColor: T.border }} value={f.app_tag ?? ''} maxLength={64}
          onChange={(e) => set('app_tag', e.target.value || null)} placeholder="e.g. support" /></label>
      </div>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[12px] font-semibold">Models this key may use</legend>
        <label className="flex items-center gap-2 text-[12.5px]"><input type="radio" checked={!limited} onChange={() => set('allowed_routes', null)} className={focusRing} /> Every model of this account, including ones added later</label>
        <label className="flex items-center gap-2 text-[12.5px]"><input type="radio" checked={limited} onChange={() => set('allowed_routes', [])} className={focusRing} /> Only these</label>
        {limited && (names.length ? (
          <div className="ml-6 flex flex-wrap gap-x-4 gap-y-1">
            {names.map((n) => (
              <label key={n} className="flex items-center gap-1.5 text-[12.5px]">
                <input type="checkbox" className={focusRing} checked={f.allowed_routes?.includes(n) ?? false}
                  onChange={(e) => set('allowed_routes', e.target.checked ? [...(f.allowed_routes ?? []), n] : (f.allowed_routes ?? []).filter((x) => x !== n))} />
                <span className="font-mono">{n}</span>
              </label>
            ))}
          </div>
        ) : <p className="ml-6 text-[12px]" style={{ color: T.muted }}>{f.connection_id == null ? 'Pick the account first.' : 'This account has no models yet: tick its models in the account’s form.'}</p>)}
      </fieldset>
      <fieldset className="grid grid-cols-3 gap-3">
        <legend className="col-span-3 mb-1 text-[12px] font-semibold">Monthly budget (calendar month, UTC) <span className="font-normal" style={{ color: T.muted }}>· empty = none</span></legend>
        <label className={label}>Tokens<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.budget_tokens ?? ''} onChange={(e) => set('budget_tokens', num(e.target.value))} /></label>
        <label className={label}>Cost (USD)<input type="number" min={0.01} step="0.01" className={field} style={{ borderColor: T.border }} value={f.budget_usd ?? ''} onChange={(e) => set('budget_usd', num(e.target.value))} /></label>
        <label className={label}>When used up
          <select className={field} style={{ borderColor: T.border }} value={f.budget_mode} onChange={(e) => set('budget_mode', e.target.value as KeyBody['budget_mode'])}>
            <option value="block">Refuse calls</option><option value="alert">Alert only</option>
          </select>
        </label>
      </fieldset>
      <fieldset className="grid grid-cols-3 gap-3">
        <legend className="col-span-3 mb-1 text-[12px] font-semibold">Rate limits and expiry <span className="font-normal" style={{ color: T.muted }}>· empty = none</span></legend>
        <label className={label}>Requests / minute<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.rpm_limit ?? ''} onChange={(e) => set('rpm_limit', num(e.target.value))} /></label>
        <label className={label}>Tokens / minute<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.tpm_limit ?? ''} onChange={(e) => set('tpm_limit', num(e.target.value))} /></label>
        <label className={label}>Expires<input type="date" className={field} style={{ borderColor: T.border }} value={dayInput(f.expires_at)} onChange={(e) => set('expires_at', e.target.value || null)} /></label>
        <label className={label}>Calls at once<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.max_concurrent ?? ''} onChange={(e) => set('max_concurrent', num(e.target.value))} /></label>
        <label className={`${label} col-span-2`}>Most output tokens per call <span className="font-normal" style={{ color: T.muted }}>(lowers an app&apos;s max_tokens)</span><input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.max_output_tokens ?? ''} onChange={(e) => set('max_output_tokens', num(e.target.value))} /></label>
      </fieldset>
      <label className="flex items-start gap-2 text-[12.5px]">
        <input type="checkbox" className={`mt-0.5 ${focusRing}`} checked={f.capture} onChange={(e) => set('capture', e.target.checked)} />
        <span><b>Store prompts and replies</b> for this key (when saving is on in Data protection). Turn off for apps whose conversations must not be kept, such as an HR assistant.</span>
      </label>
      <span className="sr-only" aria-live="polite">{save.isPending ? 'Saving' : ''}</span>
      <div className="flex justify-end">
        <button type="submit" className={primary} style={{ background: T.base }} disabled={bad || save.isPending}>{editing ? 'Save changes' : 'Create key'}</button>
      </div>
    </form>
  );
}

export function OneTimeKey({ value, connectionId, onDone }: { value: string; connectionId: number | null; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col gap-3" data-new-key>
      <p className="rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }}>
        Copy this key now. It is shown only once: CAIVA keeps only a fingerprint of it and cannot show it again.
      </p>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 select-all break-all rounded-md border px-3 py-2 font-mono text-[12.5px]" style={{ borderColor: T.border, background: T.soft }}>{value}</code>
        <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }}
          onClick={async () => { await navigator.clipboard.writeText(value); setCopied(true); }}>
          {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}{copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <h3 className="m-0 mt-1 text-[13.5px] font-bold" style={{ color: T.text }}>Use it in the app</h3>
      <Connect apiKey={value} connectionId={connectionId} />
      <div className="flex justify-end"><button type="button" className={primary} style={{ background: T.base }} onClick={onDone}>Done</button></div>
    </div>
  );
}

const budgetText = (k: GatewayKey) => [
  k.budget_tokens ? `${compact(k.month.tokens)} of ${compact(k.budget_tokens)} tokens` : null,
  k.budget_usd ? `${money(k.month.cost_usd)} of ${usd(k.budget_usd)}${k.month.unpriced ? ' + unpriced calls' : ''}` : null,
].filter(Boolean).join(' · ');

export type KeyPanelState = { mode: 'new'; connectionId: number; routes?: string[] } | { mode: 'bulk'; connectionId: number }
  | { mode: 'edit'; key: GatewayKey } | { mode: 'created'; value: string; connectionId: number | null } | { mode: 'issued'; keys: Issued[]; connectionId: number } | null;

/** The side panel that makes, edits or shows keys, on whichever tab opened it. */
export function KeyPanel({ panel, setPanel }: { panel: KeyPanelState; setPanel: (p: KeyPanelState) => void }) {
  return (
    <RightSlidePanel isOpen={panel != null} onClose={() => setPanel(null)} width={panel?.mode === 'created' || panel?.mode === 'issued' ? 'w-full max-w-2xl' : 'w-full max-w-xl'}
      title={<span className="inline-flex items-center gap-2"><KeyRound size={16} aria-hidden />{panel?.mode === 'edit' ? `Edit ${panel.key.name}` : panel?.mode === 'created' ? 'Key created'
        : panel?.mode === 'bulk' ? 'Issue keys for several people' : panel?.mode === 'issued' ? `${panel.keys.length} keys issued` : 'New key'}</span>}
      subtitle={panel?.mode === 'edit' ? `${panel.key.prefix}…${panel.key.last4}` : undefined}>
      {panel?.mode === 'created' ? <OneTimeKey value={panel.value} connectionId={panel.connectionId} onDone={() => setPanel(null)} />
        : panel?.mode === 'issued' ? <IssuedList keys={panel.keys} connectionId={panel.connectionId} onDone={() => setPanel(null)} />
        : panel?.mode === 'bulk' ? <BulkForm connectionId={panel.connectionId} onDone={(keys) => setPanel({ mode: 'issued', keys, connectionId: panel.connectionId })} />
        : panel && (
          <KeyForm key={panel.mode === 'edit' ? panel.key.id : `new-${panel.connectionId}`} editing={panel.mode === 'edit' ? panel.key : null}
            initial={panel.mode === 'edit' ? bodyOf(panel.key) : { ...EMPTY, connection_id: panel.connectionId, allowed_routes: panel.routes ?? EMPTY.allowed_routes }}
            onDone={(created) => setPanel(created ? { mode: 'created', value: created, connectionId: panel.mode === 'edit' ? panel.key.connection_id : panel.connectionId } : null)} />
        )}
    </RightSlidePanel>
  );
}

/** The CAIVA keys of one of the organization's own AI accounts (1B tab): name, owner, last used, budget. */
export function AccountKeys({ keys, canEdit, onNew, onEdit, openRequests }: {
  keys: GatewayKey[]; canEdit: boolean; onNew: () => void; onEdit: (k: GatewayKey) => void; openRequests?: (f: Record<string, string>) => void;
}) {
  const live = keys.filter((k) => k.status !== 'revoked');
  const del = useDeleteKey();
  return (
    <div className="flex flex-col gap-1.5" data-account-keys>
      {del.m.isError && <Failed message={errText(del.m.error, 'delete')} />}
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>Key for this account</span>
        {canEdit && !live.length && <button type="button" className={`${btn} inline-flex items-center gap-1`} style={{ borderColor: T.base, color: T.base, background: '#fff' }} onClick={onNew} data-action="new-account-key">
          <Plus size={13} aria-hidden /> Get a key</button>}
      </div>
      {!keys.length ? <p className="m-0 text-[12px]" style={{ color: T.muted }}>No key yet. Apps use a key from here; your provider key stays in CAIVA.</p> : (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col /><col /><col style={{ width: 150 }} /><col style={{ width: 180 }} />{canEdit && <col style={{ width: 70 }} />}</colgroup>
          <thead><tr><th className={TH}>Key</th><th className={TH}>Owner</th><th className={TH}>Last used</th><th className={TH}>Budget this month</th>{canEdit && <th className={TH}><span className="sr-only">Actions</span></th>}</tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id} className="border-b border-[#EEF1F4] last:border-0" data-account-key={k.id}>
                <td className={`${TD} truncate`} title={k.name}>
                  {openRequests ? <button type="button" onClick={() => openRequests({ key_id: String(k.id) })} className={`max-w-full truncate text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{k.name}</button>
                    : <span className="font-semibold" style={{ color: T.text }}>{k.name}</span>}
                  {k.status !== 'active' && <span className="ml-1.5"><StatusChip status={k.status} /></span>}
                </td>
                <td className={`${TD} truncate`} title={k.owner ?? undefined}>{k.owner ?? <span style={{ color: T.muted }}>—</span>}</td>
                <td className={`${TD} tabular-nums`}>{k.last_used_at ? when(k.last_used_at) : 'Never'}</td>
                <td className={TD}>
                  <UsageBar value={k.budget.pct} title={budgetText(k) || 'Budget used'} />
                  <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>{budgetText(k) || <>{compact(k.month.tokens)} tokens · <CostTotal cost={k.month.cost_usd} unpriced={k.month.unpriced} /></>}</span>
                </td>
                {canEdit && <td className={`${TD} text-right`}>{k.status === 'revoked'
                  ? <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} disabled={del.m.isPending} onClick={() => del.ask(k)} aria-label={`Delete ${k.name}`}>Delete</button>
                  : <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2 }} onClick={() => onEdit(k)} aria-label={`Edit ${k.name}`}>Edit</button>}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function KeysTab({ openRequests }: { openRequests: (f: Record<string, string>) => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.keys, queryFn: getKeys });
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const caiva = routes.data?.connections.find((c) => c.source === 'caiva') ?? null;
  const [panel, setPanel] = useState<KeyPanelState>(null);
  const revoke = useMutation({
    mutationFn: async (k: GatewayKey) => (await apiClient.post(`/ai-gateway/keys/${k.id}/revoke`)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: QK.keys }),
  });
  const del = useDeleteKey();
  const askRevoke = async (k: GatewayKey) => {
    if (await confirmDialog({ title: 'Revoke key', danger: true, confirmLabel: 'Revoke key',
      message: `Revoke "${k.name}" (${k.prefix}…${k.last4})? Apps using it are refused at once. This cannot be undone.` })) revoke.mutate(k);
  };
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d) return <Loading what="the keys" />;
  const canEdit = d.can_edit;
  // CAIVA's own model's keys, and the older keys not bound to one account (they pick one here)
  const keys = d.keys.filter((k) => k.account_kind === 'caiva' || k.account_kind === 'mixed');
  const mixed = keys.filter((k) => k.account_kind === 'mixed' && k.status !== 'revoked').length;
  const newKey = caiva && canEdit ? () => setPanel({ mode: 'new', connectionId: caiva.id }) : undefined;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-keys>
      {revoke.isError && <Failed message={errText(revoke.error)} />}
      {del.m.isError && <Failed message={errText(del.m.error, 'delete')} />}
      {routes.data && !caiva && (
        <p className="m-0 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }}>
          CAIVA&apos;s own model is not set up on this server (it needs CAIVA&apos;s AI key). Use your own AI account on the next tab.
        </p>
      )}
      {mixed > 0 && (
        <p className="m-0 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }} data-mixed-keys={mixed}>
          {mixed} older key{mixed === 1 ? '' : 's'} can reach both CAIVA&apos;s own model and your own AI accounts. Open each highlighted key and pick the one account it uses.
        </p>
      )}
      <Box title="Keys for CAIVA's own model" sub="Fill in the form and give the key to an app, team or person: its calls run on CAIVA's built-in model, with no provider key of yours. CAIVA pays, and the use shows on the AI usage page."
        right={newKey ? (
          <span className="inline-flex gap-2">
            <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={() => caiva && setPanel({ mode: 'bulk', connectionId: caiva.id })}>
              <Users size={14} aria-hidden /> Issue keys for several people
            </button>
            <button type="button" className={primary} style={{ background: T.base }} onClick={newKey}><Plus size={14} aria-hidden /> New key</button>
          </span>
        ) : undefined}>
        {!keys.length ? (
          <Empty title="No keys yet." action={newKey ? <button type="button" className={primary} style={{ background: T.base }} onClick={newKey}><Plus size={14} aria-hidden /> New key</button> : undefined}>
            {canEdit ? 'Create a key for each app that should call CAIVA’s own model through the gateway.' : 'An administrator creates keys for the apps that call the gateway.'}
          </Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className={`w-full min-w-[1120px] table-fixed border-collapse ${DENSE}`}>
              <colgroup>
                {/* Key and owner share what is left, so the actions stay on screen at a 1440 px window */}
                <col /><col /><col style={{ width: 116 }} /><col style={{ width: 74 }} /><col style={{ width: 104 }} />
                <col style={{ width: 140 }} /><col style={{ width: 90 }} /><col style={{ width: 84 }} /><col style={{ width: 150 }} />{canEdit && <col style={{ width: 160 }} />}
              </colgroup>
              <thead>
                <tr>
                  <th className={TH}>Key</th><th className={TH}>Owner</th><th className={TH}>Value</th><th className={TH}>Status</th><th className={TH}>Models</th>
                  <th className={TH}>Budget this month</th><th className={TH}>Limits / min</th><th className={TH}>Expires</th><th className={TH}>Last used</th>
                  {canEdit && <th className={TH}><span className="sr-only">Actions</span></th>}
                </tr>
              </thead>
              <tbody>
                {keys.map((k) => {
                  const pick = k.account_kind === 'mixed' && k.status !== 'revoked';
                  return (
                  <tr key={k.id} className="border-b border-[#EEF1F4] last:border-0" data-key-row={k.status} data-key-account={k.account_kind}
                    style={pick ? { background: '#FFFBEB', boxShadow: 'inset 3px 0 0 #F59E0B' } : undefined}>
                    <td className={TD}>
                      <button type="button" onClick={() => openRequests({ key_id: String(k.id) })} title={`Open the requests of ${k.name}`}
                        className={`block max-w-full truncate text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{k.name}</button>
                      {pick ? (
                        canEdit ? <button type="button" onClick={() => setPanel({ mode: 'edit', key: k })} data-action="pick-account"
                          className={`block max-w-full truncate text-left text-[11px] font-semibold hover:underline ${focusRing}`} style={{ color: '#92400E' }}>Uses both accounts: pick one</button>
                          : <span className="block truncate text-[11px] font-semibold" style={{ color: '#92400E' }}>Uses both accounts: an administrator picks one</span>
                      ) : (
                        <span className="block truncate text-[11px]" style={{ color: T.muted }}>
                          {[k.app_tag && `app ${k.app_tag}`, !k.capture && 'not stored'].filter(Boolean).join(' · ') || '—'}
                        </span>
                      )}
                    </td>
                    <td className={TD} data-owner={k.owner_type ?? ''}>
                      <span className="block truncate" style={{ color: T.text }} title={k.owner ?? undefined}>
                        {k.owner ?? <span style={{ color: T.muted }}>—</span>}
                        {k.owner_type && <span className="ml-1.5 rounded px-1 py-px text-[10px] font-semibold" style={{ background: T.track, color: T.ink2 }}>{OWNER_TYPES.find((o) => o.value === k.owner_type)?.label}</span>}
                      </span>
                      <span className="block truncate text-[11px]" style={{ color: T.muted }} title={[k.owner_email, k.owner_team].filter(Boolean).join(' · ') || undefined}>
                        {[k.owner_email, k.owner_team].filter(Boolean).join(' · ')}
                      </span>
                    </td>
                    <td className={`${TD} truncate`} title={`${k.prefix}…${k.last4} (only the start and the last four characters are kept)`}><span className="font-mono text-[11px]">{k.prefix.split('.').pop()}…{k.last4}</span></td>
                    <td className={TD}><StatusChip status={k.status} /></td>
                    <td className={`${TD} truncate`} title={k.allowed_routes?.join(', ')}>{k.allowed_routes == null ? 'All' : k.allowed_routes.length ? k.allowed_routes.join(', ') : 'None'}</td>
                    <td className={TD}>
                      <UsageBar value={k.budget.pct} title={budgetText(k) || 'Budget used'} />
                      <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>
                        {budgetText(k) || <>{compact(k.month.tokens)} tokens · <CostTotal cost={k.month.cost_usd} unpriced={k.month.unpriced} /></>}{k.budget.pct != null && k.budget_mode === 'alert' ? ' · alert only' : ''}
                      </span>
                    </td>
                    <td className={`${TD} tabular-nums`}>{k.rpm_limit || k.tpm_limit ? `${k.rpm_limit ? `${compact(k.rpm_limit)} req` : ''}${k.rpm_limit && k.tpm_limit ? ' · ' : ''}${k.tpm_limit ? `${compact(k.tpm_limit)} tok` : ''}` : 'None'}</td>
                    <td className={`${TD} tabular-nums`}>{k.expires_at ? dateOnly(k.expires_at) : 'Never'}</td>
                    <td className={`${TD} tabular-nums`}>
                      {k.last_used_at ? when(k.last_used_at) : 'Never'}
                      {k.refused?.count ? (
                        <button type="button" onClick={() => openRequests({ outcome: 'refused', key_id: String(k.id), range: '30d' })} data-key-refused
                          title={`${k.refused.count.toLocaleString()} refused attempt${k.refused.count === 1 ? '' : 's'} in the last ${k.refused.days} days${k.refused.last_from ? `, last from ${k.refused.last_from}` : ''}${k.refused.last_at ? ` at ${when(k.refused.last_at)}` : ''}`}
                          className={`block max-w-full truncate text-left text-[11px] font-semibold hover:underline ${focusRing}`} style={{ color: T.danger }}>
                          {compact(k.refused.count)} refused attempt{k.refused.count === 1 ? '' : 's'}{k.refused.last_from ? `, last from ${k.refused.last_from}` : ''}
                        </button>
                      ) : null}
                    </td>
                    {canEdit && (
                      <td className={`${TD} text-right`}>
                        {k.status === 'revoked' ? (
                          <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} disabled={del.m.isPending} onClick={() => del.ask(k)} aria-label={`Delete ${k.name}`}>Delete</button>
                        ) : (
                          <span className="inline-flex gap-1.5">
                            <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2 }} onClick={() => setPanel({ mode: 'edit', key: k })} aria-label={`Edit ${k.name}`}>Edit</button>
                            <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} disabled={revoke.isPending} onClick={() => askRevoke(k)} aria-label={`Revoke ${k.name}`}>Revoke</button>
                          </span>
                        )}
                      </td>
                    )}
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Box>
      {caiva && (
        <Box title="If it fails, try" sub="Backup models for CAIVA's own model, tried in order when it fails.">
          <FailoverEditor connectionId={caiva.id} boxed />
        </Box>
      )}
      <KeyPanel panel={panel} setPanel={setPanel} />
    </div>
  );
}
