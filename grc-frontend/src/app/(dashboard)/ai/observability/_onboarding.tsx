'use client';

/** AI telemetry set-up (Administration > AI telemetry, plan §8.27 O1 / O7): the text capture and keep-time settings
 *  (all kept AI usage), then, for apps that send their own usage data, ingest keys (shown once, then only a prefix;
 *  revoke at once) and copy-paste environment variables per tool with a placeholder key. */
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy, KeyRound, Plus } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, createKey, errText, getKeys, getOnboarding, getSettings, putSettings, revokeKey, type Guide } from './_api';
import { Box, DENSE, Empty, Failed, Loading, SourceMark, TD, TH, btn, input, label, primary, when } from './_ui';

function CopyButton({ text, what }: { text: string; what: string }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className={`${btn} inline-flex items-center gap-1`} style={{ borderColor: T.border }} aria-label={`Copy ${what}`}
      onClick={async () => { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); }}>
      {done ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}{done ? 'Copied' : 'Copy'}
    </button>
  );
}

function Keys() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.keys, queryFn: getKeys });
  const [name, setName] = useState('');
  const [rpm, setRpm] = useState('');
  const [hosts, setHosts] = useState('');
  const [shown, setShown] = useState<string | null>(null);
  const make = useMutation({
    mutationFn: () => createKey(name.trim(), rpm === '' ? null : Number(rpm), hosts.split(/[\s,]+/).filter(Boolean)),
    onSuccess: (k) => { setShown(k.key); setName(''); setRpm(''); setHosts(''); qc.invalidateQueries({ queryKey: QK.keys }); qc.invalidateQueries({ queryKey: QK.onboarding }); },
  });
  const revoke = useMutation({ mutationFn: revokeKey, onSuccess: () => qc.invalidateQueries({ queryKey: QK.keys }) });
  const field = `${input} ${focusRing}`;
  return (
    <Box title="Ingest keys" sub="One key per team, fleet or app. A tool sends it as a Bearer token; the key names your tenant.">
      {q.data?.can_edit && (
        <form className="flex flex-wrap items-end gap-2 border-b px-4 py-3" style={{ borderColor: T.line }} onSubmit={(e) => { e.preventDefault(); if (name.trim()) make.mutate(); }}>
          <label className={label}>Name<input className={`${field} w-64`} style={{ borderColor: T.border }} value={name} maxLength={120} placeholder="e.g. Engineering laptops" onChange={(e) => setName(e.target.value)} /></label>
          <label className={label}>Batches / minute<input type="number" min={1} max={100000} className={`${field} w-32`} style={{ borderColor: T.border }} value={rpm} placeholder="600" onChange={(e) => setRpm(e.target.value)} /></label>
          <label className={label} title="Telemetry naming one of these hosts (exact host name or IP) links to that asset at once. Any other host it names is only a suggestion an administrator confirms on the Rules page.">
            Allowed hosts (optional)<input className={`${field} w-72`} style={{ borderColor: T.border }} value={hosts} placeholder="e.g. build-01, 10.0.4.12" onChange={(e) => setHosts(e.target.value)} /></label>
          <button type="submit" className={primary} style={{ background: T.base }} disabled={!name.trim() || make.isPending}><Plus size={14} aria-hidden /> Create key</button>
          {make.isError && <span className="text-[12px]" style={{ color: T.danger }}>{errText(make.error, 'create')}</span>}
        </form>
      )}
      {shown && (
        <div className="m-4 flex flex-col gap-2 rounded-lg border p-3" style={{ borderColor: '#FDE68A', background: '#FFFBEB' }} role="status">
          <p className="text-[12.5px] font-semibold" style={{ color: '#92400E' }}>Copy this key now. It is shown only once: CAIVA keeps only a fingerprint of it.</p>
          <div className="flex items-center gap-2">
            <code className="min-w-0 flex-1 break-all rounded border bg-white px-2 py-1 text-[12px]" style={{ borderColor: T.border }} data-new-ingest-key>{shown}</code>
            <CopyButton text={shown} what="the key" />
            <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => setShown(null)}>Done</button>
          </div>
        </div>
      )}
      {q.isLoading ? <Loading what="the keys" /> : q.isError || !q.data ? <Failed message="Could not load the keys." onRetry={() => q.refetch()} /> : q.data.keys.length === 0 ? (
        <Empty title="No ingest keys yet">Create one, then use it in place of the placeholder in the snippets below.</Empty>
      ) : (
        <table className={`w-full ${DENSE}`}>
          <thead><tr><th className={TH}>Key</th><th className={TH}>Prefix</th><th className={TH}>Limit</th><th className={TH}>Allowed hosts</th><th className={TH}>State</th><th className={TH}>Last used</th><th className={TH}>Created</th><th className={TH} /></tr></thead>
          <tbody>{q.data.keys.map((k) => (
            <tr key={k.id} className="border-t" style={{ borderColor: T.line }}>
              <td className={`${TD} font-semibold`}><KeyRound size={13} className="mr-1.5 inline" style={{ color: T.muted }} aria-hidden />{k.name}</td>
              <td className={`${TD} font-mono text-[11.5px]`}>{k.prefix}…{k.last4}</td>
              <td className={`${TD} tabular-nums`}>{k.rpm_limit.toLocaleString()} / min</td>
              <td className={`${TD} max-w-[220px] truncate`} title={k.allowed_hosts.join(', ')}>{k.allowed_hosts.length ? k.allowed_hosts.join(', ') : <span style={{ color: T.faint }}>None: hosts are suggested</span>}</td>
              <td className={TD}><span className="rounded px-1.5 py-0.5 text-[11px] font-semibold" style={k.state === 'active' ? { color: T.success, background: '#ECFDF5' } : { color: T.danger, background: '#FEF2F2' }}>
                {k.state === 'active' ? 'Active' : 'Revoked'}</span></td>
              <td className={TD}>{k.last_used_at ? when(k.last_used_at) : <span style={{ color: T.faint }}>Never</span>}</td>
              <td className={TD}>{when(k.created_at)}</td>
              <td className={`${TD} text-right`}>{q.data.can_edit && k.state === 'active' && (
                <button type="button" className={btn} style={{ borderColor: T.border, color: T.danger }} disabled={revoke.isPending}
                  onClick={async () => { if (await confirmDialog({ message: `Revoke ${k.name}? Tools using it stop sending at once. This cannot be undone.`, danger: true, confirmLabel: 'Revoke' })) revoke.mutate(k.id); }}>Revoke</button>)}</td>
            </tr>))}</tbody>
        </table>
      )}
    </Box>
  );
}

function GuideCard({ g }: { g: Guide }) {
  const block = g.kind === 'env' ? Object.entries(g.env).map(([k, v]) => `export ${k}="${v}"`).join('\n') : Object.entries(g.env).map(([k, v]) => `${k}: ${v}`).join('\n');
  return (
    <section className="flex min-w-0 flex-col gap-2 rounded-xl border bg-white p-3" style={{ borderColor: T.border }} data-guide={g.key}>
      <header className="flex items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-2"><SourceMark catalogueKey={g.key} name={g.name} size={24} /><h3 className="truncate text-[13.5px] font-bold" style={{ color: T.text }}>{g.name}</h3></span>
        <CopyButton text={block} what={`the ${g.name} settings`} />
      </header>
      <pre className="max-h-[220px] overflow-auto rounded-lg p-2.5 text-[11.5px] leading-relaxed" style={{ background: '#0F172A', color: '#E2E8F0' }}>{block}</pre>
      <p className="text-[12px]" style={{ color: T.muted }}>{g.note}</p>
    </section>
  );
}

function Capture() {
  const qc = useQueryClient();
  const s = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  const [f, setF] = useState({ capture_text: false, pii_mask: true, retention_days: 90, payload_retention_days: 30 });
  useEffect(() => { if (s.data) setF({ capture_text: s.data.capture_text, pii_mask: s.data.pii_mask, retention_days: s.data.retention_days, payload_retention_days: s.data.payload_retention_days }); }, [s.data]);
  const save = useMutation({ mutationFn: () => putSettings({ ...f, rules: s.data!.rules }), onSuccess: (d) => qc.setQueryData(QK.settings, d) });
  if (s.isLoading) return <Loading what="the settings" />;
  if (s.isError || !s.data) return <Failed message="Could not load the settings." onRetry={() => s.refetch()} />;
  const ro = !s.data.can_edit;
  const x = s.data.fixed;
  const field = `${input} ${focusRing} w-24`;
  return (
    <form className="flex flex-col gap-3 p-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }} data-obs-capture>
      {save.isError && <Failed message={errText(save.error)} />}
      <label className="flex items-start gap-2 text-[12.5px]"><input type="checkbox" className={`${focusRing} mt-0.5`} disabled={ro} checked={f.capture_text} onChange={(e) => setF({ ...f, capture_text: e.target.checked })} />
        <span><b>Keep prompt, reply and tool text</b><span className="block" style={{ color: T.muted }}>Off by default. Secrets are always masked before anything is kept; only administrators read it, and every read is audited. Each text is cut at {x.text_cap_kb} KB.</span></span></label>
      <label className="flex items-start gap-2 text-[12.5px]"><input type="checkbox" className={`${focusRing} mt-0.5`} disabled={ro} checked={f.pii_mask} onChange={(e) => setF({ ...f, pii_mask: e.target.checked })} />
        <span><b>Mask personal data in kept text</b><span className="block" style={{ color: T.muted }}>E-mail addresses, card and account numbers, national ids. User e-mails and account ids are only ever stored as a salted hash.</span></span></label>
      <div className="flex flex-wrap gap-4">
        <label className={label}>Keep telemetry (days)<input type="number" className={field} style={{ borderColor: T.border }} disabled={ro} min={x.retention_min_days} max={x.retention_max_days}
          value={f.retention_days} onChange={(e) => setF({ ...f, retention_days: Number(e.target.value) })} /></label>
        <label className={label}>Keep text (days)<input type="number" className={field} style={{ borderColor: T.border }} disabled={ro} min={x.payload_retention_min_days} max={x.payload_retention_max_days}
          value={f.payload_retention_days} onChange={(e) => setF({ ...f, payload_retention_days: Number(e.target.value) })} /></label>
      </div>
      {!ro && <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={save.isPending}>{save.isSuccess ? 'Saved' : 'Save'}</button>}
    </form>
  );
}

export function OnboardingTab() {
  const o = useQuery({ queryKey: QK.onboarding, queryFn: getOnboarding });
  return (
    <div className="flex flex-col gap-3" data-obs-onboarding>
      <Box title="Text capture and keep-time" sub="Applies to all AI usage CAIVA keeps, what the CAIVA agent reads on PCs included. Deleting text or sessions is in each session's page (administrators)."><Capture /></Box>
      <h2 className="mt-2 text-[14px] font-bold" style={{ color: T.text }}>Apps that send their own usage data (OpenTelemetry)
        <span className="block text-[12px] font-normal" style={{ color: T.muted }}>Only for these apps. The CAIVA agent needs no key and no set-up.</span></h2>
      <Keys />
      <Box title="Connect an app" sub="OpenTelemetry over HTTP (protobuf or JSON). Replace the placeholder with an ingest key; set host.name so the source links to its asset.">
        {o.isLoading ? <Loading what="the setup snippets" /> : o.isError || !o.data ? <Failed message="Could not load the setup snippets." onRetry={() => o.refetch()} /> : (
          <div className="flex flex-col gap-3 p-4">
            <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
              <span className="font-semibold">Endpoint</span>
              <code className="rounded border px-2 py-0.5 text-[12px]" style={{ borderColor: T.border, background: T.subtle }}>{o.data.endpoint}</code>
              <CopyButton text={o.data.endpoint} what="the endpoint" />
              <span style={{ color: T.muted }}>· {o.data.auth.join(' or ')} · optional header {o.data.stream_header}</span>
            </div>
            <div className="grid gap-3 lg:grid-cols-2 2xl:grid-cols-3">{o.data.guides.map((g) => <GuideCard key={g.key} g={g} />)}</div>
          </div>
        )}
      </Box>
    </div>
  );
}
