'use client';

/** Network config backup: is every device backed up, did anyone change a config without an approved change
 * ticket, and does each config follow the security rules? Device list left, details right (like Alarms),
 * version history with a side-by-side / unified diff below. */
import { Fragment, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ArrowDownUp, CheckCircle2, ChevronDown, ChevronRight, FileCode2, KeyRound, RefreshCw, ShieldCheck, X, XCircle } from 'lucide-react';
import { netcfgApi, type CfgDevice, type CfgRuleResult, type CfgVersion, type ChangeStatus, type DiffRow } from '@/lib/netcfgApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';
import { ago } from './Alarms';

const errText = (e: unknown) => { const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail; return typeof d === 'string' ? d : 'Something went wrong. Try again in a moment.'; };
const TONE = { ok: { c: '#16A34A', bg: '#ECFDF3', ink: '#166534' }, warn: { c: '#D97706', bg: '#FEF7E6', ink: '#92400E' },
  bad: { c: '#DC2626', bg: '#FEF2F2', ink: '#991B1B' }, none: { c: '#94A3B8', bg: '#F1F5F9', ink: '#475569' } };
type Tone = keyof typeof TONE;
const CHANGE: Record<ChangeStatus, { label: string; tone: Tone; help: string }> = {
  baseline: { label: 'First backup', tone: 'none', help: 'The first copy CAIVA kept of this device.' },
  approved: { label: 'Approved change', tone: 'ok', help: 'An approved Help Desk change ticket covers this change.' },
  pending_approval: { label: 'Ticket not approved yet', tone: 'warn', help: 'A change ticket exists for this device but was not approved when the change was made.' },
  unapproved: { label: 'Changed without approval', tone: 'bad', help: 'The config changed and no Help Desk change ticket for this device covers it. An alarm was raised.' },
};
const scoreTone = (s: number | null): Tone => (s == null ? 'none' : s >= 90 ? 'ok' : s >= 70 ? 'warn' : 'bad');

function Tag({ tone, icon, children, title }: { tone: Tone; icon?: React.ReactNode; children: React.ReactNode; title?: string }) {
  const t = TONE[tone];
  return <span title={title} className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: t.bg, color: t.ink }}>
    {icon ?? <i className="h-1.5 w-1.5 rounded-full" style={{ background: t.c }} />}{children}</span>;
}

type SortKey = 'problem' | 'name' | 'last_backup' | 'score' | 'versions';
const problemRank = (d: CfgDevice) => (d.last_change_status === 'unapproved' ? 0 : d.last_error ? 1 : !d.login ? 3 : d.failed ? 2 : 4);

export default function Configs() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ['netcfg', 'devices'], queryFn: () => netcfgApi.devices().then((r) => r.data.items) });
  const [sel, setSel] = useState<number | null>(null);
  const [sort, setSort] = useState<{ k: SortKey; asc: boolean }>({ k: 'problem', asc: true });
  const [onlyProblems, setOnlyProblems] = useState(false);
  const all = useMutation({ mutationFn: () => netcfgApi.backupAll().then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: ['netcfg'] }) });
  const items = useMemo(() => list.data ?? [], [list.data]);
  const rows = useMemo(() => {
    const val = (d: CfgDevice): string | number => sort.k === 'problem' ? problemRank(d) : sort.k === 'name' ? d.name.toLowerCase()
      : sort.k === 'last_backup' ? (d.last_backup ?? '') : sort.k === 'score' ? (d.score ?? -1) : d.versions;
    return items.filter((d) => !onlyProblems || problemRank(d) < 4)
      .sort((a, b) => { const x = val(a), y = val(b); return (x < y ? -1 : x > y ? 1 : a.name.localeCompare(b.name)) * (sort.asc ? 1 : -1); });
  }, [items, sort, onlyProblems]);
  const picked = items.find((d) => d.asset_id === sel);
  const withLogin = items.filter((d) => d.login).length;
  const backedUp = items.filter((d) => d.last_backup).length;
  const unapproved = items.filter((d) => d.last_change_status === 'unapproved').length;
  const failing = items.filter((d) => d.last_error).length;
  const rulesFailed = items.reduce((n, d) => n + d.failed, 0);
  const verdict = !items.length ? null : unapproved ? { tone: 'bad' as Tone, text: `${unapproved} device${unapproved === 1 ? '' : 's'} changed without an approved change ticket. Open the device to see what changed.` }
    : failing ? { tone: 'warn' as Tone, text: `${failing} backup${failing === 1 ? '' : 's'} failed. Open the device to see why.` }
    : rulesFailed ? { tone: 'warn' as Tone, text: `Backups are fine. ${rulesFailed} security rule${rulesFailed === 1 ? '' : 's'} fail across your devices: each has a fix.` }
    : backedUp ? { tone: 'ok' as Tone, text: 'All backed-up configs are approved and pass every rule.' }
    : { tone: 'none' as Tone, text: 'No device has been backed up yet. Add an SSH login for your network devices, then back up.' };

  const head = (k: SortKey, label: string, cls = '') => (
    <th scope="col" className={`px-3 py-2 font-medium ${cls}`} aria-sort={sort.k === k ? (sort.asc ? 'ascending' : 'descending') : 'none'}>
      <button type="button" onClick={() => setSort({ k, asc: sort.k === k ? !sort.asc : true })} className="inline-flex items-center gap-1 hover:text-[#0F172A]">
        {label}<ArrowDownUp size={11} aria-hidden className={sort.k === k ? 'text-[#28578F]' : 'text-[#CBD5E1]'} /></button></th>);

  return (
    <div className="flex flex-col gap-3">
      <header className="flex flex-wrap items-center gap-3">
        {verdict && <p role="status" className="m-0 flex min-w-0 flex-1 items-center gap-2 rounded-[12px] px-4 py-2.5 text-[12.5px] font-medium"
          style={{ background: TONE[verdict.tone].bg, color: TONE[verdict.tone].ink }}>
          {verdict.tone === 'ok' ? <CheckCircle2 size={15} aria-hidden /> : verdict.tone === 'none' ? <FileCode2 size={15} aria-hidden /> : <AlertTriangle size={15} aria-hidden />}{verdict.text}</p>}
        <div className="ml-auto flex items-center gap-2">
          {all.data && <span role="status" className="text-[12px] text-[#475569]">{all.data.devices ?? 0} backed up{all.data.failed ? `, ${all.data.failed} failed` : ''}</span>}
          {all.isError && <span role="alert" className="text-[12px] text-[#991B1B]">{errText(all.error)}</span>}
          <button type="button" onClick={() => all.mutate()} disabled={all.isPending || !withLogin} style={{ color: '#fff' }}
            title={withLogin ? 'Pull the running config of every device with an SSH login now' : 'No device has an SSH login yet'}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-[#28578F] px-4 text-[12.5px] font-semibold hover:bg-[#1F4673] disabled:opacity-50">
            <RefreshCw size={14} aria-hidden className={all.isPending ? 'animate-spin' : ''} />{all.isPending ? 'Backing up…' : 'Back up all now'}</button>
        </div>
      </header>

      <section className="grid grid-cols-2 gap-3 md:grid-cols-4" aria-label="Config backup summary">
        <Kpi label="Devices backed up" value={`${backedUp} of ${items.length}`} sub={`${withLogin} with an SSH login`} tone={items.length && backedUp < items.length ? 'warn' : 'ok'} />
        <Kpi label="Changed without approval" value={unapproved} sub="no approved change ticket" tone={unapproved ? 'bad' : 'ok'} />
        <Kpi label="Backups failing" value={failing} sub="last attempt did not work" tone={failing ? 'warn' : 'ok'} />
        <Kpi label="Security rules failing" value={rulesFailed} sub="across all devices" tone={rulesFailed ? 'warn' : 'ok'} />
      </section>

      <section className={`overflow-hidden rounded-[14px] bg-white ${CARD_SHADOW}`}>
        <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
          <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Network devices</h2>
          <label className="ml-auto inline-flex items-center gap-2 text-[12px] text-[#475569]">
            <input type="checkbox" checked={onlyProblems} onChange={(e) => setOnlyProblems(e.target.checked)} />Only devices that need attention</label>
        </div>
        <div className="grid xl:grid-cols-[minmax(0,1fr)_420px]">
          <div className="min-h-[320px] overflow-x-auto">
            {list.isLoading ? <div className="p-6"><Loading rows={5} /></div>
              : list.isError ? <p role="alert" className="m-4 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[12.5px] text-[#991B1B]">Could not load devices: {errText(list.error)}</p>
              : !items.length ? <div className="p-6"><Empty icon={<FileCode2 size={18} />} title="No firewalls, routers or switches in the inventory"
                  body="Config backup works on network devices. Discover your network (or add the devices) first." href="/asset-discovery" cta="Discover devices" /></div>
              : !rows.length ? <div className="p-6"><Empty icon={<CheckCircle2 size={18} />} title="Nothing needs attention" body="Untick the filter to see every device." /></div>
              : <table className="w-full min-w-[640px] border-collapse text-left text-[12.5px]">
                  <thead className="bg-[#F8FAFC] text-[11.5px] text-[#64748B]"><tr>
                    {head('name', 'Device')}{head('problem', 'Status')}{head('last_backup', 'Last backup')}{head('versions', 'Versions', 'text-right')}{head('score', 'Rules passed', 'text-right')}
                  </tr></thead>
                  <tbody className="divide-y divide-[#EEF1F5]">
                    {rows.map((d) => (
                      <tr key={d.asset_id} className={`cursor-pointer hover:bg-[#F8FAFC] ${sel === d.asset_id ? 'bg-[#F1F6FC]' : ''}`} onClick={() => setSel(d.asset_id)}>
                        <td className="max-w-[240px] px-3 py-2">
                          <button type="button" onClick={() => setSel(d.asset_id)} title={d.name} className="block max-w-full truncate text-left font-semibold text-[#0F172A] focus-visible:underline">{d.name}</button>
                          <span className="block truncate text-[11.5px] text-[#64748B]">{[d.ip, d.vendor].filter(Boolean).join(' · ') || '—'}</span></td>
                        <td className="px-3 py-2"><DeviceStatus d={d} /></td>
                        <td className="whitespace-nowrap px-3 py-2 text-[#334155]">{d.last_backup ? ago(d.last_backup) : 'Never'}</td>
                        <td className="px-3 py-2 text-right tabular-nums text-[#334155]">{d.versions}</td>
                        <td className="px-3 py-2 text-right">{d.score == null ? <span className="text-[#94A3B8]">—</span>
                          : <span className="font-semibold tabular-nums" style={{ color: TONE[scoreTone(d.score)].ink }}>{Math.round(d.score)}%</span>}</td>
                      </tr>))}
                  </tbody>
                </table>}
          </div>
          <aside className="border-t border-[#EEF1F5] bg-[#FCFDFE] p-4 xl:border-l xl:border-t-0">
            {picked ? <DevicePanel d={picked} onClose={() => setSel(null)} /> : <Help />}
          </aside>
        </div>
      </section>
      {picked && picked.versions > 0 && <History assetId={picked.asset_id} name={picked.name} />}
    </div>
  );
}

function Kpi({ label, value, sub, tone }: { label: string; value: React.ReactNode; sub: string; tone: Tone }) {
  return <div className={`rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
    <span className="flex items-center gap-1.5 text-[12px] font-semibold text-[#334155]"><i className="h-2 w-2 rounded-full" style={{ background: TONE[tone].c }} />{label}</span>
    <b className="mt-1 block text-[24px] leading-none tabular-nums" style={{ color: tone === 'bad' || tone === 'warn' ? TONE[tone].ink : '#0F172A' }}>{value}</b>
    <span className="text-[11.5px] text-[#64748B]">{sub}</span></div>;
}

function DeviceStatus({ d }: { d: CfgDevice }) {
  if (d.last_change_status === 'unapproved') return <Tag tone="bad" icon={<AlertTriangle size={11} />}>Changed without approval</Tag>;
  if (d.last_error) return <Tag tone="warn" icon={<XCircle size={11} />} title={d.last_error}>Backup failed</Tag>;
  if (!d.login) return <Tag tone="none" icon={<KeyRound size={11} />}>No SSH login</Tag>;
  if (!d.last_backup) return <Tag tone="none">Not backed up yet</Tag>;
  if (d.failed) return <Tag tone="warn">{d.failed} rule{d.failed === 1 ? '' : 's'} failing</Tag>;
  return <Tag tone="ok" icon={<CheckCircle2 size={11} />}>All good</Tag>;
}

function DevicePanel({ d, onClose }: { d: CfgDevice; onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['netcfg', 'device', d.asset_id], queryFn: () => netcfgApi.device(d.asset_id).then((r) => r.data) });
  const run = useMutation({ mutationFn: () => netcfgApi.backup(d.asset_id).then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: ['netcfg'] }) });
  const comp = q.data?.compliance ?? [];
  const fails = comp.filter((r) => r.status === 'fail');
  const latest = q.data?.versions[0];
  const res = run.data;
  return (
    <div className="flex flex-col gap-3">
      <header className="flex items-start gap-2">
        <div className="min-w-0 flex-1"><h2 className="m-0 truncate !text-[14.5px] font-semibold text-[#0F172A]" title={d.name}>{d.name}</h2>
          <p className="m-0 text-[12px] text-[#64748B]">{[d.ip, d.vendor].filter(Boolean).join(' · ')}{d.login ? ` · SSH login "${d.login}"` : ''}</p></div>
        <button type="button" onClick={onClose} aria-label="Close device details" className="grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
      </header>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={() => run.mutate()} disabled={run.isPending || !d.login} style={{ color: '#fff' }}
          className="inline-flex h-8 items-center gap-1.5 rounded-[9px] bg-[#28578F] px-3 text-[12px] font-semibold hover:bg-[#1F4673] disabled:opacity-50">
          <RefreshCw size={13} aria-hidden className={run.isPending ? 'animate-spin' : ''} />{run.isPending ? 'Backing up…' : 'Back up now'}</button>
        <Link href={`/assets/${d.asset_id}`} className="text-[12px] font-medium text-[#28578F] hover:underline">Open asset</Link>
      </div>
      {res && (res.ok ? <p role="status" className="m-0 rounded-[8px] bg-[#ECFDF3] px-2.5 py-1.5 text-[12px] text-[#166534]">
          {res.changed ? `Backed up: the config changed (${CHANGE[res.change ?? 'baseline'].label.toLowerCase()}).` : 'Backed up: no change since the last copy.'}</p>
        : <p role="alert" className="m-0 rounded-[8px] bg-[#FEF2F2] px-2.5 py-1.5 text-[12px] text-[#991B1B]">Backup did not work: {res.error}</p>)}
      {run.isError && <p role="alert" className="m-0 rounded-[8px] bg-[#FEF2F2] px-2.5 py-1.5 text-[12px] text-[#991B1B]">{errText(run.error)}</p>}
      {!d.login && <div className="rounded-[10px] border border-[#E2E8F0] bg-white px-3 py-2 text-[12px] text-[#475569]">
        <b className="text-[#0F172A]">No SSH login for this device.</b> CAIVA reads the running config with a read-only <code>show</code> command over SSH.
        {' '}Add one in <Link href="/admin/discover" className="font-semibold text-[#28578F] underline">Discover hosts</Link>: scan the device&apos;s IP with runner &quot;Cisco / Network device (SSH 22)&quot;, then import it with a read-only username and password.</div>}
      {d.last_error && !res && <div className="rounded-[10px] border border-[#FDE68A] bg-[#FEF7E6] px-3 py-2 text-[12px] text-[#92400E]">
        <b>Last backup failed {ago(d.last_attempt)}:</b> {d.last_error}</div>}
      {latest && <dl className="m-0 grid grid-cols-2 gap-1.5">
        {([['Last backup', d.last_backup ? ago(d.last_backup) : 'Never'], ['Copies kept', `${d.versions} version${d.versions === 1 ? '' : 's'}`],
          ['Last change', d.last_change ? ago(d.last_change) : 'None since the first backup'],
          ['Rules passed', latest.score == null ? '—' : `${Math.round(latest.score)}% (${comp.length - fails.length} of ${comp.length})`]] as [string, string][]).map(([k, v]) => (
          <div key={k} className="min-w-0 rounded-[8px] bg-white px-2.5 py-1.5 ring-1 ring-[#EEF1F5]"><dt className="text-[10.5px] font-medium uppercase tracking-[0.04em] text-[#94A3B8]">{k}</dt>
            <dd className="m-0 text-[12px] text-[#0F172A]">{v}</dd></div>))}</dl>}
      {latest && latest.change !== 'baseline' && <p className="m-0 flex items-start gap-2 text-[12px] text-[#475569]">
        <Tag tone={CHANGE[latest.change].tone}>{CHANGE[latest.change].label}</Tag><span>{CHANGE[latest.change].help}{latest.ticket ? ` Ticket #${latest.ticket}.` : ''}</span></p>}
      {q.isLoading ? <Loading rows={3} /> : comp.length > 0 && <section aria-label="Security rules">
        <h3 className="m-0 mb-1.5 flex items-center gap-1.5 !text-[13px] font-semibold text-[#0F172A]"><ShieldCheck size={14} aria-hidden />Security rules
          <span className="font-normal text-[#64748B]">· {fails.length ? `${fails.length} to fix` : 'all pass'}</span></h3>
        <ul className="m-0 flex list-none flex-col gap-1.5 p-0">{comp.map((r) => <RuleRow key={r.rule} r={r} />)}</ul>
      </section>}
      {!q.isLoading && !latest && d.login && <Empty compact icon={<FileCode2 size={16} />} title="No backup yet" body="Press Back up now to keep the first copy and check it against the security rules." />}
    </div>
  );
}

function RuleRow({ r }: { r: CfgRuleResult }) {
  const [open, setOpen] = useState(r.status === 'fail' && r.severity === 'high');
  const fail = r.status === 'fail';
  return (
    <li className="rounded-[8px] bg-white ring-1 ring-[#EEF1F5]">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left">
        {fail ? <XCircle size={14} className="shrink-0 text-[#DC2626]" aria-label="Fails" /> : <CheckCircle2 size={14} className="shrink-0 text-[#16A34A]" aria-label="Passes" />}
        <span className="min-w-0 flex-1 truncate text-[12px] text-[#0F172A]" title={r.title}>{r.title}</span>
        {fail && r.severity && <span className="text-[11px] font-medium text-[#64748B]">{r.severity === 'high' ? 'High risk' : r.severity === 'medium' ? 'Medium risk' : 'Low risk'}</span>}
        {open ? <ChevronDown size={13} className="text-[#94A3B8]" aria-hidden /> : <ChevronRight size={13} className="text-[#94A3B8]" aria-hidden />}
      </button>
      {open && <div className="flex flex-col gap-1 border-t border-[#EEF1F5] px-2.5 py-2 text-[12px] text-[#475569]">
        {r.why && <p className="m-0"><b className="text-[#0F172A]">Why it matters:</b> {r.why}</p>}
        {fail && r.detail && <p className="m-0"><b className="text-[#0F172A]">What CAIVA saw:</b> <code className="break-all">{r.detail}</code></p>}
        {fail && r.fix && <p className="m-0"><b className="text-[#0F172A]">How to fix:</b> <code className="break-all">{r.fix}</code></p>}
        {r.cis && <p className="m-0 text-[11.5px] text-[#64748B]">Benchmark: {r.cis}</p>}
      </div>}
    </li>
  );
}

function History({ assetId, name }: { assetId: number; name: string }) {
  const q = useQuery({ queryKey: ['netcfg', 'device', assetId], queryFn: () => netcfgApi.device(assetId).then((r) => r.data) });
  const versions = useMemo(() => q.data?.versions ?? [], [q.data]);
  const [pair, setPair] = useState<[number, number] | null>(null);
  const [view, setView] = useState<number | null>(null);
  useEffect(() => { setPair(versions.length > 1 ? [versions[1].id, versions[0].id] : null); setView(null); }, [assetId, versions]);
  const pickOld = (id: number) => pair && setPair([id, pair[1]]);
  const pickNew = (id: number) => pair && setPair([pair[0], id]);
  return (
    <section className={`rounded-[14px] bg-white ${CARD_SHADOW}`} aria-label={`Config history of ${name}`}>
      <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
        <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Config history · {name}</h2>
        <span className="text-[12px] text-[#64748B]">A new version is kept only when the config really changed. Passwords and keys are hidden before storing.</span>
      </div>
      <div className="grid lg:grid-cols-[320px_minmax(0,1fr)]">
        <ol className="m-0 max-h-[520px] list-none overflow-y-auto border-b border-[#EEF1F5] p-0 lg:border-b-0 lg:border-r">
          {versions.map((v, i) => <VersionRow key={v.id} v={v} first={i === versions.length - 1}
            isOld={pair?.[0] === v.id} isNew={pair?.[1] === v.id} canCompare={versions.length > 1}
            onOld={() => pickOld(v.id)} onNew={() => pickNew(v.id)} onView={() => setView(v.id)} />)}
        </ol>
        <div className="min-w-0 p-4">
          {view != null ? <FullConfig id={view} onBack={() => setView(null)} />
            : pair ? <DiffView from={pair[0]} to={pair[1]} />
            : <Empty icon={<FileCode2 size={18} />} title="Only one version so far" body="CAIVA compares versions once the config changes. Use View to read this copy." />}
        </div>
      </div>
    </section>
  );
}

function VersionRow({ v, first, isOld, isNew, canCompare, onOld, onNew, onView }: { v: CfgVersion; first: boolean; isOld: boolean; isNew: boolean; canCompare: boolean;
  onOld: () => void; onNew: () => void; onView: () => void }) {
  const c = CHANGE[v.change];
  return (
    <li className={`border-b border-[#EEF1F5] px-3 py-2 ${isOld || isNew ? 'bg-[#F1F6FC]' : ''}`}>
      <div className="flex items-center gap-2">
        <b className="text-[12.5px] text-[#0F172A]">{new Date(v.captured_at).toLocaleString()}</b>
        {!first && <Tag tone={c.tone} title={c.help}>{c.label}</Tag>}
      </div>
      <p className="m-0 text-[11.5px] text-[#64748B]">{v.lines} lines{v.added != null ? ` · +${v.added} / −${v.removed} lines` : ' · first copy'}
        {v.ticket ? ` · ticket #${v.ticket}` : ''}{v.score != null ? ` · ${Math.round(v.score)}% rules passed` : ''}</p>
      <div className="mt-1 flex flex-wrap gap-1">
        {canCompare && <>
          <button type="button" onClick={onOld} aria-pressed={isOld} className={`h-6 rounded-[7px] border px-2 text-[11px] ${isOld ? 'border-[#DC2626] bg-[#FEF2F2] text-[#991B1B]' : 'border-[#D7DCE3] text-[#475569]'}`}>Compare from</button>
          <button type="button" onClick={onNew} aria-pressed={isNew} className={`h-6 rounded-[7px] border px-2 text-[11px] ${isNew ? 'border-[#16A34A] bg-[#ECFDF3] text-[#166534]' : 'border-[#D7DCE3] text-[#475569]'}`}>Compare to</button></>}
        <button type="button" onClick={onView} className="h-6 rounded-[7px] border border-[#D7DCE3] px-2 text-[11px] text-[#28578F]">View</button>
      </div>
    </li>
  );
}

/** "<masked>" tokens shown as a clear "hidden" chip so nobody mistakes them for the real value. */
function Line({ text }: { text: string | null }) {
  if (text == null) return null;
  const parts = text.split(/(<masked(?::well-known)?>)/);
  return <>{parts.map((p, i) => p.startsWith('<masked') ? <span key={i} title={p.includes('well-known') ? 'A well-known default value (public / private), hidden' : 'Secret hidden by CAIVA'}
    className="mx-0.5 rounded bg-[#E2E8F0] px-1 text-[10.5px] font-semibold text-[#475569]">{p.includes('well-known') ? 'hidden: default community' : 'hidden'}</span> : <Fragment key={i}>{p}</Fragment>)}</>;
}

const ROW_BG: Record<DiffRow['t'], [string, string]> = { same: ['', ''], add: ['', 'bg-[#ECFDF3]'], del: ['bg-[#FEF2F2]', ''], chg: ['bg-[#FEF2F2]', 'bg-[#ECFDF3]'] };
const CONTEXT = 3;

function DiffView({ from, to }: { from: number; to: number }) {
  const q = useQuery({ queryKey: ['netcfg', 'diff', from, to], queryFn: () => netcfgApi.diff(from, to).then((r) => r.data) });
  const [onlyChanges, setOnlyChanges] = useState(true);
  const rows = useMemo(() => {
    const all = q.data?.rows ?? [];
    if (!onlyChanges) return all.map((r) => ({ r, gap: 0 }));
    const keep = all.map((r) => r.t !== 'same');
    const near = all.map((_, i) => keep.slice(Math.max(0, i - CONTEXT), i + CONTEXT + 1).some(Boolean));
    const out: { r: DiffRow | null; gap: number }[] = [];
    let skipped = 0;
    all.forEach((r, i) => { if (near[i]) { if (skipped) out.push({ r: null, gap: skipped }); skipped = 0; out.push({ r, gap: 0 }); } else skipped++; });
    if (skipped) out.push({ r: null, gap: skipped });
    return out;
  }, [q.data, onlyChanges]);
  if (q.isLoading) return <Loading rows={6} />;
  if (q.isError) return <p role="alert" className="m-0 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[12.5px] text-[#991B1B]">Could not compare: {errText(q.error)}</p>;
  const d = q.data!;
  const num = 'w-10 select-none pr-2 text-right align-top text-[#94A3B8]';
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-3 text-[12px]">
        <span className="font-semibold text-[#166534]">+{d.added} added</span><span className="font-semibold text-[#991B1B]">−{d.removed} removed</span>
        <label className="ml-auto inline-flex items-center gap-2 text-[#475569]"><input type="checkbox" checked={onlyChanges} onChange={(e) => setOnlyChanges(e.target.checked)} />Show only changes (with {CONTEXT} lines around)</label>
      </div>
      {!d.added && !d.removed ? <Empty compact title="These two versions are the same" /> : <>
        {/* side by side on wide screens */}
        <div className="hidden max-h-[520px] overflow-auto rounded-[10px] ring-1 ring-[#EEF1F5] md:block">
          <table className="w-full table-fixed border-collapse font-mono text-[11.5px] leading-[1.55]">
            <thead className="sticky top-0 bg-[#F8FAFC] text-[11px] text-[#64748B]"><tr><th className="w-10" /><th className="text-left font-medium">Before (red: removed)</th><th className="w-10" /><th className="text-left font-medium">After (green: added)</th></tr></thead>
            <tbody>{rows.map(({ r, gap }, i) => r == null
              ? <tr key={`g${i}`}><td colSpan={4} className="bg-[#F8FAFC] px-2 py-0.5 text-center text-[11px] text-[#94A3B8]">{gap} unchanged line{gap === 1 ? '' : 's'}</td></tr>
              : <tr key={i}>
                  <td className={`${num} ${ROW_BG[r.t][0]}`}>{r.a_no ?? ''}</td>
                  <td className={`whitespace-pre-wrap break-all px-2 ${ROW_BG[r.t][0]}`}>{r.t === 'del' || r.t === 'chg' ? <span className="sr-only">Removed: </span> : null}<Line text={r.a} /></td>
                  <td className={`${num} border-l border-[#EEF1F5] ${ROW_BG[r.t][1]}`}>{r.b_no ?? ''}</td>
                  <td className={`whitespace-pre-wrap break-all px-2 ${ROW_BG[r.t][1]}`}>{r.t === 'add' || r.t === 'chg' ? <span className="sr-only">Added: </span> : null}<Line text={r.b} /></td>
                </tr>)}</tbody>
          </table>
        </div>
        {/* unified on narrow screens */}
        <div className="max-h-[520px] overflow-auto rounded-[10px] font-mono text-[11.5px] leading-[1.55] ring-1 ring-[#EEF1F5] md:hidden">
          {rows.flatMap(({ r, gap }, i) => r == null ? [<div key={`g${i}`} className="bg-[#F8FAFC] px-2 text-center text-[11px] text-[#94A3B8]">{gap} unchanged</div>]
            : r.t === 'same' ? [<div key={i} className="flex"><span className={num}>{r.b_no}</span><span className="whitespace-pre-wrap break-all">  <Line text={r.b} /></span></div>]
            : [r.a != null && <div key={`${i}a`} className="flex bg-[#FEF2F2] text-[#991B1B]"><span className={num}>{r.a_no}</span><span className="whitespace-pre-wrap break-all">− <Line text={r.a} /></span></div>,
              r.b != null && <div key={`${i}b`} className="flex bg-[#ECFDF3] text-[#166534]"><span className={num}>{r.b_no}</span><span className="whitespace-pre-wrap break-all">+ <Line text={r.b} /></span></div>])}
        </div></>}
    </div>
  );
}

function FullConfig({ id, onBack }: { id: number; onBack: () => void }) {
  const q = useQuery({ queryKey: ['netcfg', 'version', id], queryFn: () => netcfgApi.version(id).then((r) => r.data) });
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <button type="button" onClick={onBack} className="h-7 rounded-[8px] border border-[#D7DCE3] px-2.5 text-[12px] text-[#334155]">Back to comparison</button>
        {q.data && <span className="text-[12px] text-[#64748B]">Version from {new Date(q.data.captured_at).toLocaleString()} · {q.data.lines} lines</span>}
      </div>
      {q.isLoading ? <Loading rows={6} /> : q.isError ? <p role="alert" className="m-0 text-[12.5px] text-[#991B1B]">{errText(q.error)}</p> :
        <div className="max-h-[520px] overflow-auto rounded-[10px] font-mono text-[11.5px] leading-[1.55] ring-1 ring-[#EEF1F5]">
          {(q.data?.content ?? '').split('\n').map((l, i) => <div key={i} className="flex"><span className="w-10 shrink-0 select-none pr-2 text-right text-[#94A3B8]">{i + 1}</span>
            <span className="whitespace-pre-wrap break-all"><Line text={l} /></span></div>)}
        </div>}
    </div>
  );
}

function Help() {
  return (
    <div className="flex flex-col gap-2 text-[12px] text-[#475569]">
      <h2 className="m-0 !text-[13.5px] font-semibold text-[#0F172A]">How config backup works</h2>
      <p className="m-0">Every day CAIVA reads the running configuration of each firewall, router and switch that has an SSH login, using a read-only <code>show</code> command. Nothing is ever changed on the device.</p>
      <ul className="m-0 flex list-disc flex-col gap-1 pl-4">
        <li><b>Versions</b>: a new copy is kept only when the config really changed (timestamps are ignored).</li>
        <li><b>Hidden secrets</b>: passwords, keys and SNMP communities are replaced by &quot;hidden&quot; before storing.</li>
        <li><b>Approved changes</b>: a change is approved when a Help Desk change ticket for the device (its configuration item) covers it. Otherwise an alarm is raised.</li>
        <li><b>Security rules</b>: each copy is checked against vendor best practice (CIS). A failing rule becomes a finding on the asset until it passes.</li>
      </ul>
      <p className="m-0">Pick a device to see its rules and history.</p>
    </div>
  );
}
