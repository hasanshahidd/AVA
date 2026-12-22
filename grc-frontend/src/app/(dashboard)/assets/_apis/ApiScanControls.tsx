'use client';

/*
 * API catalogue scan controls: depth, scan all / selected (queued, N at once), schedules, test users and the
 * OWASP API Top 10 summary. Data: POST /api-security/scan, GET|PATCH /api-security/settings,
 * PUT /api-security/apis/{id}/schedule, POST|DELETE /api-security/apis/{id}/test-users, GET /api-security/summary.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import apiClient from '@/lib/api';
import { BTN, BTN_PRIMARY, INPUT, SELECT, errText } from './apiCategories';

export const DEPTHS: { value: string; label: string; hint: string }[] = [
  { value: 'basic', label: 'Basic', hint: 'Spec review, ZAP, nuclei' },
  { value: 'medium', label: 'Medium', hint: '+ Schemathesis, CATS (read-only), hidden endpoints, GraphQL, JWT' },
  { value: 'deep', label: 'Deep', hint: '+ ID swap, role checks, rate-limit burst (needs test users)' },
  { value: 'super', label: 'Super deep', hint: '+ write calls, CATS full, Hadrian, schema recovery: test environment only' },
];
export const SCHEDULES: { value: number | null; label: string }[] = [
  { value: null, label: 'Manual only' }, { value: 86400, label: 'Daily' }, { value: 604800, label: 'Weekly' },
  { value: 2592000, label: 'Every 30 days' },
];

export function DepthSelect({ value, onChange, testEnv, id }: { value: string; onChange: (v: string) => void; testEnv?: boolean; id: string }) {
  return (
    <select id={id} aria-label="Scan depth" className={SELECT} value={value} onChange={(e) => onChange(e.target.value)}
      title={DEPTHS.find((d) => d.value === value)?.hint}>
      {DEPTHS.map((d) => <option key={d.value} value={d.value} disabled={d.value === 'super' && testEnv === false}>{d.label}</option>)}
    </select>
  );
}

type Settings = { max_parallel: number; schedule_seconds: number | null; schedule_depth: string | null; next_run_at: string | null };
type BulkResult = { queued: number[]; refused: { id: number; name: string; reason: string }[]; started_jobs: number[] };

/** Scan all or the selected APIs, the parallel limit and the whole-catalogue schedule. */
export function CatalogueScanBar({ selected, total, canScan, onDone }: { selected: number[]; total: number; canScan: boolean; onDone: () => void }) {
  const qc = useQueryClient();
  const [depth, setDepth] = useState('medium');
  const [msg, setMsg] = useState<string | null>(null);
  const s = useQuery({ queryKey: ['api-catalogue-settings'], queryFn: async () => (await apiClient.get('/api-security/settings')).data as Settings });
  const run = useMutation({
    mutationFn: async (ids: number[] | null) => (await apiClient.post('/api-security/scan', { asset_ids: ids, depth })).data as BulkResult,
    onSuccess: (r) => {
      setMsg(`${r.queued.length} API${r.queued.length === 1 ? '' : 's'} queued, ${r.started_jobs.length} started now.`
        + (r.refused.length ? ` Not queued: ${r.refused.map((x) => `${x.name} (${x.reason})`).join('; ')}.` : ''));
      onDone();
    },
    onError: (e) => setMsg(errText(e)),
  });
  const save = useMutation({
    mutationFn: async (body: Partial<Settings>) => (await apiClient.patch('/api-security/settings', body)).data as Settings,
    onSuccess: (x) => { qc.setQueryData(['api-catalogue-settings'], x); setMsg('Saved.'); },
    onError: (e) => setMsg(errText(e)),
  });
  if (!canScan) return null;
  const st = s.data;
  return (
    <div className="flex flex-col gap-1.5 border-t border-[#EEF1F4] px-4 py-2" data-api-scan-bar>
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-[#334155]">
        <span>Depth</span><DepthSelect id="api-bulk-depth" value={depth} onChange={setDepth} />
        <button type="button" className={BTN_PRIMARY} disabled={!selected.length || run.isPending} onClick={() => { setMsg(null); run.mutate(selected); }}>
          {run.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Scan selected ({selected.length})</button>
        <button type="button" className={BTN} disabled={!total || run.isPending} onClick={() => { setMsg(null); run.mutate(null); }}>Scan all ({total})</button>
        {st && <>
          <span className="ml-3">At once</span>
          <select aria-label="API scans at once" className={SELECT} value={st.max_parallel} onChange={(e) => save.mutate({ max_parallel: Number(e.target.value) })}>
            {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}</select>
          <span className="ml-3">Catalogue schedule</span>
          <select aria-label="Catalogue scan schedule" className={SELECT} value={st.schedule_seconds ?? ''}
            onChange={(e) => save.mutate({ schedule_seconds: e.target.value ? Number(e.target.value) : null, schedule_depth: st.schedule_depth ?? depth })}>
            {SCHEDULES.map((o) => <option key={o.label} value={o.value ?? ''}>{o.label}</option>)}</select>
          {st.schedule_seconds && <DepthSelect id="api-sched-depth" value={st.schedule_depth ?? 'medium'} onChange={(v) => save.mutate({ schedule_depth: v })} />}
          {st.next_run_at && <span className="text-[11px] text-[#64748B]">next {st.next_run_at.replace('T', ' ').slice(0, 16)} UTC</span>}
        </>}
      </div>
      <p className="m-0 text-[11px] text-[#64748B]">{DEPTHS.find((d) => d.value === depth)?.hint}. Every depth but super deep is read-only.</p>
      {msg && <p className="m-0 text-[11.5px] text-[#475569]" data-api-scan-msg>{msg}</p>}
    </div>
  );
}

/** OWASP API Top 10 (2023) in plain words, for the table headers. */
export const OWASP_PLAIN: Record<string, string> = {
  API1: 'Sees other customers\' data', API2: 'Weak login', API3: 'Shows too much data', API4: 'No limits (can be flooded)',
  API5: 'User can do admin actions', API6: 'Business flow abuse', API7: 'Tricked into calling other servers', API8: 'Bad settings',
  API9: 'Forgotten or hidden APIs', API10: 'Trusts outside APIs blindly',
};

type Summary = {
  categories: Record<string, string>; catalogue: Record<string, number>; total: number;
  apis: { id: number; name: string; categories: Record<string, number>; severities: Record<string, number>; total: number }[];
};

/** One API's open findings by OWASP API Top 10 category (the API detail). */
export function ApiOwasp({ id }: { id: number }) {
  const q = useQuery({ queryKey: ['api-owasp-summary', id], queryFn: async () => (await apiClient.get('/api-security/summary', { params: { asset_id: id } })).data as Summary });
  const d = q.data;
  if (!d) return null;
  const mine = d.apis[0]?.categories ?? {};
  const hit = Object.keys(d.categories).filter((c) => mine[c]);
  return (
    <section data-api-owasp>
      <h3 className="m-0 mb-1.5 text-[12.5px]">OWASP API Top 10 (2023)</h3>
      {hit.length ? (
        <div className="flex flex-wrap gap-1.5">{hit.map((c) => (
          <span key={c} title={d.categories[c]} className="rounded border border-[#F3C9C9] bg-[#FDF3F3] px-1.5 py-0.5 text-[11.5px] text-[#8A2B2B]"><b>{c}</b> {OWASP_PLAIN[c] ?? d.categories[c]}: {mine[c]}</span>))}</div>
      ) : <p className="m-0 text-[12px] text-[#64748B]">No open findings in an OWASP API category. Scan the API to check it.</p>}
    </section>
  );
}

/** OWASP API Top 10 counts for the catalogue and per API, worst APIs first. */
export function OwaspSummary({ onPick }: { onPick: (id: number) => void }) {
  const q = useQuery({ queryKey: ['api-owasp-summary'], queryFn: async () => (await apiClient.get('/api-security/summary')).data as Summary });
  const d = q.data;
  if (!d) return null;
  const cats = Object.keys(d.categories);
  const worst = d.apis.filter((a) => a.total > 0).slice(0, 10);
  return (
    <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" data-api-owasp-summary>
      <div className="px-4 pb-1.5 pt-2.5"><h2 className="m-0 text-[13px]">OWASP API Top 10 (2023)</h2>
        <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">The 10 most common API weaknesses in the world list (OWASP, 2023), which auditors ask for. Each number is a problem a scan found; {d.total} open now. Worst APIs first.</p></div>
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-[11.5px]">
          <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
            <th className="ix-thead px-3 py-1.5">API</th>
            {cats.map((c) => <th key={c} className="ix-thead px-2 py-1.5 text-right align-bottom normal-case tracking-normal" title={d.categories[c]}>
              <span className="block text-[10px] uppercase text-[#64748B]">{c}</span><span className="block text-[11px] font-semibold leading-tight">{OWASP_PLAIN[c] ?? d.categories[c]}</span></th>)}
            <th className="ix-thead px-3 py-1.5 text-right">Total</th></tr></thead>
          <tbody>
            <tr className="border-b border-[#EEF1F4] font-semibold"><td className="px-3 py-1.5">All APIs</td>
              {cats.map((c) => <td key={c} className="px-2 py-1.5 text-right tabular-nums">{d.catalogue[c] || '·'}</td>)}
              <td className="px-3 py-1.5 text-right tabular-nums">{d.total}</td></tr>
            {worst.map((a) => (
              <tr key={a.id} className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC]" onClick={() => onPick(a.id)}>
                <td className="px-3 py-1.5" style={{ overflowWrap: 'anywhere' }}>{a.name}
                  <span className="block text-[10.5px] text-[#64748B]">{['critical', 'high', 'medium'].filter((s) => a.severities[s]).map((s) => `${a.severities[s]} ${s}`).join(' · ')}</span></td>
                {cats.map((c) => <td key={c} className={`px-2 py-1.5 text-right tabular-nums ${a.categories[c] ? 'font-semibold text-[#B23A3A]' : 'text-[#CBD5E1]'}`}>{a.categories[c] || '·'}</td>)}
                <td className="px-3 py-1.5 text-right tabular-nums">{a.total}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

type TestUser = { id: number; role: string; role_level: number; label: string | null };

/** This API's schedule and its test users (for the deep checks). Tokens are write-only. */
export function ApiScheduleAndUsers({ id, a, canEdit, canScan, onSaved }: {
  id: number; canEdit: boolean; canScan: boolean; onSaved: (x: any) => void;
  a: { test_environment: boolean; scan_schedule_seconds?: number | null; scan_schedule_depth?: string | null; scan_next_run_at?: string | null; test_users?: TestUser[]; last_scan_note?: string | null };
}) {
  const [msg, setMsg] = useState<string | null>(null);
  const [role, setRole] = useState('');
  const [level, setLevel] = useState(1);
  const [label, setLabel] = useState('');
  const [tok, setTok] = useState('');
  const done = (x: any) => { onSaved(x); setMsg('Saved.'); };
  const sched = useMutation({
    mutationFn: async (body: { schedule_seconds: number | null; depth: string }) => (await apiClient.put(`/api-security/apis/${id}/schedule`, body)).data,
    onSuccess: done, onError: (e) => setMsg(errText(e)),
  });
  const add = useMutation({
    mutationFn: async () => (await apiClient.post(`/api-security/apis/${id}/test-users`, { role, role_level: level, label: label || null, token: tok })).data,
    onSuccess: (x) => { done(x); setTok(''); setLabel(''); }, onError: (e) => setMsg(errText(e)),
  });
  const del = useMutation({
    mutationFn: async (uid: number) => (await apiClient.delete(`/api-security/apis/${id}/test-users/${uid}`)).data,
    onSuccess: done, onError: (e) => setMsg(errText(e)),
  });
  const depth = a.scan_schedule_depth ?? 'medium';
  return (
    <section className="flex flex-col gap-2.5 rounded-[10px] border border-[#E2E5EC] p-3" data-api-schedule-users>
      {msg && <p className="m-0 text-[11.5px] text-[#475569]">{msg}</p>}
      {a.last_scan_note && <p className="m-0 text-[11.5px] text-[#B45309]">{a.last_scan_note}</p>}
      {canScan && (
        <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-[#334155]">
          <h3 className="m-0 mr-2 text-[12.5px]">Schedule</h3>
          <select aria-label="This API's scan schedule" className={SELECT} value={a.scan_schedule_seconds ?? ''}
            onChange={(e) => sched.mutate({ schedule_seconds: e.target.value ? Number(e.target.value) : null, depth })}>
            {SCHEDULES.map((o) => <option key={o.label} value={o.value ?? ''}>{o.value ? o.label : 'Catalogue schedule'}</option>)}</select>
          {a.scan_schedule_seconds ? <DepthSelect id="api-own-sched-depth" value={depth} testEnv={a.test_environment}
            onChange={(v) => sched.mutate({ schedule_seconds: a.scan_schedule_seconds ?? null, depth: v })} /> : null}
          {a.scan_next_run_at && <span className="text-[11px] text-[#64748B]">next {a.scan_next_run_at.replace('T', ' ').slice(0, 16)} UTC</span>}
        </div>
      )}
      <h3 className="m-0 text-[12.5px]">Test users ({a.test_users?.length ?? 0})</h3>
      <p className="m-0 text-[11px] text-[#64748B]">Dedicated test logins, up to 3 per role, for the deep checks (ID swap between two users, role checks). Never a customer login.</p>
      {(a.test_users ?? []).map((u) => (
        <div key={u.id} className="flex items-center justify-between text-[12px] text-[#334155]">
          <span><b>{u.role}</b> (level {u.role_level}){u.label ? ` · ${u.label}` : ''} · token set</span>
          {canEdit && <button type="button" className={BTN} disabled={del.isPending} onClick={() => del.mutate(u.id)}>Remove</button>}
        </div>
      ))}
      {canEdit && (
        <div className="grid grid-cols-[1fr_70px_1fr] gap-2">
          <input aria-label="Role" className={INPUT} placeholder="role, e.g. customer" value={role} onChange={(e) => setRole(e.target.value)} />
          <input aria-label="Role level" type="number" min={1} max={100} className={INPUT} title="higher = more privileged" value={level} onChange={(e) => setLevel(Math.max(1, Math.min(100, Number(e.target.value) || 1)))} />
          <input aria-label="Label" className={INPUT} placeholder="label, e.g. test customer A" value={label} onChange={(e) => setLabel(e.target.value)} />
          <input aria-label="Test user token" type="password" autoComplete="off" className={`${INPUT} col-span-2`} placeholder="the test user's token" value={tok} onChange={(e) => setTok(e.target.value)} />
          <button type="button" className={BTN_PRIMARY} disabled={!role.trim() || !tok || add.isPending} onClick={() => add.mutate()}>Add test user</button>
        </div>
      )}
    </section>
  );
}
