'use client';

/** "Issue keys for several people": paste or load CSV lines (name,email,team), pick the shared routes, monthly
 *  budget and rate limits, and issue one key per line. The results screen shows every secret once, with copy and a
 *  CSV download; CAIVA keeps only fingerprints, so they cannot be shown again. */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy, Download } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { DENSE } from '../../admin/ai-guardrails/_box';
import { QK, errText, getRoutes, issueKeys, type BulkBody, type Issued as IssuedKey, type Owner, type OwnerType } from './_api';
import { Failed, TD, TH, btn, input, label, primary } from '@/components/ai/ui';
import { Connect } from './_connect';

export const OWNER_TYPES: { value: OwnerType; label: string }[] = [{ value: 'person', label: 'Person' }, { value: 'team', label: 'Team' }, { value: 'app', label: 'App' }];
const MAX_LINES = 500;
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** One owner per non-empty line: name,email,team (email and team optional); a "name,..." header line is skipped. */
export function parseOwners(text: string, ownerType: OwnerType): { owners: Owner[]; errors: string[] } {
  const owners: Owner[] = [];
  const errors: string[] = [];
  text.split(/\r?\n/).forEach((line, i) => {
    const cells = line.split(/[,;\t]/).map((c) => c.trim().replace(/^"(.*)"$/, '$1').trim());
    if (!cells[0] || (i === 0 && cells[0].toLowerCase() === 'name')) return;
    const [name, email, team] = cells;
    if (name.length > 120) errors.push(`Line ${i + 1}: the name is longer than 120 characters.`);
    else if (email && !EMAIL.test(email)) errors.push(`Line ${i + 1}: "${email}" is not an e-mail address.`);
    else owners.push({ name, email: email || null, team: team || null, owner_type: ownerType });
  });
  if (owners.length > MAX_LINES) errors.push(`At most ${MAX_LINES} keys at once.`);
  return { owners, errors };
}

const num = (v: string) => (v.trim() === '' ? null : Number(v));

/** connectionId: the one account every key issued here uses (CAIVA's own model, or one of the organization's own). */
export function BulkForm({ onDone, connectionId }: { onDone: (keys: IssuedKey[]) => void; connectionId: number }) {
  const qc = useQueryClient();
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const [text, setText] = useState('');
  const [ownerType, setOwnerType] = useState<OwnerType>('person');
  const [f, setF] = useState<Omit<BulkBody, 'owners'>>({
    app_tag: null, allowed_routes: null, budget_tokens: null, budget_usd: null, budget_mode: 'block', rpm_limit: null, tpm_limit: null,
    max_concurrent: null, max_output_tokens: null, expires_at: null, capture: true, connection_id: connectionId,
  });
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((x) => ({ ...x, [k]: v }));
  const parsed = parseOwners(text, ownerType);
  const issue = useMutation({
    mutationFn: () => issueKeys({ ...f, owners: parsed.owners }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: QK.keys }); onDone(r.keys); },
  });
  const names = routes.data?.routes.filter((r) => r.connection_id === connectionId).map((r) => r.name) ?? [];
  const limited = f.allowed_routes !== null;
  const bad = !parsed.owners.length || parsed.errors.length > 0
    || [f.budget_tokens, f.budget_usd, f.rpm_limit, f.tpm_limit].some((v) => v != null && (!Number.isFinite(v) || v <= 0));
  const field = `${input} ${focusRing}`;
  const load = async (file: File | undefined) => { if (file) setText(await file.text()); };
  return (
    <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!bad) issue.mutate(); }} data-bulk-keys>
      {issue.isError && <Failed message={errText(issue.error)} />}
      <label className={label}>
        People, one per line: <span className="font-normal" style={{ color: T.muted }}>name, e-mail, team (e-mail and team optional)</span>
        <textarea className={`${field} min-h-[140px] font-mono text-[12px]`} style={{ borderColor: T.border }} value={text} autoFocus
          onChange={(e) => setText(e.target.value)} placeholder={'Jane Roe,jane.roe@example.com,Finance\nAli Khan,ali.khan@example.com,Risk'} />
      </label>
      <div className="flex flex-wrap items-center gap-3 text-[12.5px]">
        <label className={`${btn} cursor-pointer`} style={{ borderColor: T.border, color: T.ink2 }}>
          Load a CSV file<input type="file" accept=".csv,text/csv,text/plain" className="sr-only" onChange={(e) => load(e.target.files?.[0])} />
        </label>
        <label className="flex items-center gap-2">Each line is a
          <select className={`${field} py-1`} style={{ borderColor: T.border }} value={ownerType} onChange={(e) => setOwnerType(e.target.value as OwnerType)}>
            {OWNER_TYPES.map((o) => <option key={o.value} value={o.value}>{o.label.toLowerCase()}</option>)}
          </select>
        </label>
        <span role="status" style={{ color: parsed.errors.length ? T.danger : T.muted }}>
          {parsed.errors.length ? parsed.errors[0] : `${parsed.owners.length} key${parsed.owners.length === 1 ? '' : 's'} to issue`}
        </span>
      </div>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[12px] font-semibold">Models these keys may use</legend>
        <label className="flex items-center gap-2 text-[12.5px]"><input type="radio" checked={!limited} onChange={() => set('allowed_routes', null)} className={focusRing} /> Every model of this account, including ones added later</label>
        <label className="flex items-center gap-2 text-[12.5px]"><input type="radio" checked={limited} onChange={() => set('allowed_routes', [])} className={focusRing} /> Only these</label>
        {limited && (
          <div className="ml-6 flex flex-wrap gap-x-4 gap-y-1">
            {names.map((n) => (
              <label key={n} className="flex items-center gap-1.5 text-[12.5px]">
                <input type="checkbox" className={focusRing} checked={f.allowed_routes?.includes(n) ?? false}
                  onChange={(e) => set('allowed_routes', e.target.checked ? [...(f.allowed_routes ?? []), n] : (f.allowed_routes ?? []).filter((x) => x !== n))} />
                <span className="font-mono">{n}</span>
              </label>
            ))}
          </div>
        )}
      </fieldset>
      <fieldset className="grid grid-cols-3 gap-3">
        <legend className="col-span-3 mb-1 text-[12px] font-semibold">Monthly budget for each key <span className="font-normal" style={{ color: T.muted }}>· empty = none</span></legend>
        <label className={label}>Tokens<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.budget_tokens ?? ''} onChange={(e) => set('budget_tokens', num(e.target.value))} /></label>
        <label className={label}>Cost (USD)<input type="number" min={0.01} step="0.01" className={field} style={{ borderColor: T.border }} value={f.budget_usd ?? ''} onChange={(e) => set('budget_usd', num(e.target.value))} /></label>
        <label className={label}>When used up
          <select className={field} style={{ borderColor: T.border }} value={f.budget_mode} onChange={(e) => set('budget_mode', e.target.value as BulkBody['budget_mode'])}>
            <option value="block">Refuse calls</option><option value="alert">Alert only</option>
          </select>
        </label>
      </fieldset>
      <fieldset className="grid grid-cols-3 gap-3">
        <legend className="col-span-3 mb-1 text-[12px] font-semibold">Rate limits for each key <span className="font-normal" style={{ color: T.muted }}>· empty = none</span></legend>
        <label className={label}>Requests / minute<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.rpm_limit ?? ''} onChange={(e) => set('rpm_limit', num(e.target.value))} /></label>
        <label className={label}>Tokens / minute<input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.tpm_limit ?? ''} onChange={(e) => set('tpm_limit', num(e.target.value))} /></label>
      </fieldset>
      <span className="sr-only" aria-live="polite">{issue.isPending ? 'Issuing keys' : ''}</span>
      <div className="flex justify-end">
        <button type="submit" className={primary} style={{ background: T.base }} disabled={bad || issue.isPending}>
          Issue {parsed.owners.length || ''} key{parsed.owners.length === 1 ? '' : 's'}
        </button>
      </div>
    </form>
  );
}

/** A CSV cell: quoted, and a leading = + - @ neutralised so a spreadsheet does not run it as a formula. */
const cell = (v: string | null) => `"${(/^[=+\-@]/.test(v ?? '') ? `'${v}` : v ?? '').replace(/"/g, '""')}"`;

export function Issued({ keys, connectionId, onDone }: { keys: IssuedKey[]; connectionId: number; onDone: () => void }) {
  const [copied, setCopied] = useState<number | 'all' | null>(null);
  const csv = ['name,email,team,key', ...keys.map((k) => [k.owner ?? k.name, k.owner_email, k.owner_team, k.key].map(cell).join(','))].join('\r\n');
  const copy = async (text: string, which: number | 'all') => { await navigator.clipboard.writeText(text); setCopied(which); };
  const download = () => {
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `caiva-gateway-keys-${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };
  return (
    <div className="flex flex-col gap-3" data-issued-keys>
      <p role="alert" className="rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }}>
        <b>Copy or download these keys now. They are not shown again:</b> CAIVA keeps only a fingerprint of each. Hand each person their own key
        over a safe channel, and delete the downloaded file once that is done.
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }} onClick={download}>
          <Download size={14} aria-hidden /> Download CSV
        </button>
        <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }} onClick={() => copy(csv, 'all')}>
          {copied === 'all' ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}{copied === 'all' ? 'Copied' : 'Copy all as CSV'}
        </button>
      </div>
      <table className={`w-full table-fixed border-collapse ${DENSE}`}>
        <colgroup><col style={{ width: '30%' }} /><col /><col style={{ width: 84 }} /></colgroup>
        <thead><tr><th className={TH}>Owner</th><th className={TH}>Key</th><th className={TH}><span className="sr-only">Copy</span></th></tr></thead>
        <tbody>
          {keys.map((k) => (
            <tr key={k.id} className="border-b border-[#EEF1F4] last:border-0">
              <td className={TD}>
                <span className="block truncate font-semibold" style={{ color: T.text }}>{k.owner ?? k.name}</span>
                <span className="block truncate text-[11px]" style={{ color: T.muted }}>{[k.owner_email, k.owner_team].filter(Boolean).join(' · ')}</span>
              </td>
              <td className={TD}><code className="block select-all break-all font-mono text-[11.5px]">{k.key}</code></td>
              <td className={`${TD} text-right`}>
                <button type="button" className={`${btn} inline-flex items-center gap-1`} style={{ borderColor: T.border, color: T.ink2 }}
                  onClick={() => copy(k.key, k.id)} aria-label={`Copy the key of ${k.owner ?? k.name}`}>
                  {copied === k.id ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}{copied === k.id ? 'Copied' : 'Copy'}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3 className="m-0 mt-1 text-[13.5px] font-bold" style={{ color: T.text }}>Use a key in the app</h3>
      <Connect connectionId={connectionId} />
      <div className="flex justify-end"><button type="button" className={primary} style={{ background: T.base }} onClick={onDone}>Done</button></div>
    </div>
  );
}
