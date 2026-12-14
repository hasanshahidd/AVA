'use client';

/** AI Observability > Keys on PCs (/ai-keys/sightings): one row per AI provider key (fingerprint) the agent or the agentless
 *  scan found on PCs: its provider, last 4 characters, whether it is registered in CAIVA (the key of a provider connection under
 *  AI gateway > Providers), the PCs holding it and where, and what CAIVA knows of its use. Keys are used straight
 *  with the vendor, so CAIVA cannot tie a call to a key: use = the provider's own report and gateway calls (registered keys),
 *  and each holding PC's direct traffic to the key's provider (any key). CAIVA stores only a fingerprint and the last 4. */
import { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { KeyRound, ShieldQuestion } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { Empty, Failed, Loading, TD, TH, compact, dateOnly, errText, usd, when } from '@/components/ai/ui';
import { KEYS_QK, WhereUsedPanel, type Place } from '../gateway/_key_usage';

type Direct = { host_id: number; host_name: string | null; user: string | null; process: string | null; minutes: number; connections: number;
  origin: string; first_seen: string | null; last_seen: string | null; browser_or_chat_app: boolean };
type Report = { supported: boolean; watching: boolean; pulled_at: string | null; error: string | null; days: number; note: string | null;
  account_key_found?: boolean; account?: { requests: number; tokens: number; cost_usd: number };
  this_key?: { requests: number; tokens: number } | null };
type Use = {
  provider_report: Report | null;
  gateway: { days: number; calls: number; tokens: number; cost_usd: number; last_at: string | null } | null;
  direct: { service: string; service_name: string; rows: Direct[] } | null;
};
/** caiva = CAIVA's own server key (1A, never meant to sit on a PC); own = an account the organization added (1B). */
export type KeyAccount = { id: number; name: string; provider: string; kind: 'caiva' | 'own' };
type Group = {
  fp: string; provider: string; provider_label: string; hint: string | null; bank: boolean;
  account: KeyAccount | null; pcs: number; places: Place[]; last_seen: string | null; use?: Use;
};
type Side = { keys: number; pcs: number };
type View = { groups: Group[]; examples?: Group[]; summary: { bank_keys: Side; other_keys: Side }; can_edit: boolean };

const MUTED_CELL = { color: T.muted };
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? '' : 's'}`;
const minutes = (n: number) => (n >= 120 ? `${(n / 60).toFixed(n >= 600 ? 0 : 1)} h` : `${n} min`);

/** The Use column in short: what each source says, or a dash. */
function useLine(u?: Use): string {
  if (!u) return '—';
  const parts: string[] = [];
  const r = u.provider_report;
  if (r?.this_key) parts.push(`provider: ${compact(r.this_key.requests)} requests`);
  else if (r?.account) parts.push(`provider: ${compact(r.account.requests)} requests (whole account)`);
  if (u.gateway?.calls) parts.push(`gateway: ${compact(u.gateway.calls)} calls`);
  const d = u.direct?.rows ?? [];
  if (d.length) parts.push(`direct: ${minutes(d.reduce((n, x) => n + x.minutes, 0))} on ${plural(new Set(d.map((x) => x.host_id)).size, 'PC')}`);
  return parts.join(' · ') || '—';
}

const AMBER = '#B45309';
const LEAK = "should not sit on a PC";

/** "In CAIVA" as plain text (panel subtitles, tooltips). */
export function inCaivaText(a: Pick<KeyAccount, 'name' | 'kind'> | null): string {
  if (!a) return 'Not in CAIVA';
  return a.kind === 'caiva' ? `CAIVA's own key (1A): ${LEAK}` : `Your account in CAIVA (1B): ${a.name}`;
}

/** "In CAIVA" cell: CAIVA's own key (1A, a leak when on a PC), the organization's account (1B), or not in CAIVA. */
export function InCaiva({ account }: { account: Pick<KeyAccount, 'name' | 'kind'> | null }) {
  if (!account) return <span style={{ color: '#92400E' }} title={inCaivaText(account)}>Not in CAIVA</span>;
  if (account.kind === 'caiva') return (
    <span className="font-semibold" style={{ color: T.ink2 }} title={inCaivaText(account)}>
      CAIVA&apos;s own key (1A) <span style={{ color: AMBER }}>· {LEAK}</span>
    </span>
  );
  return <span style={{ color: T.success }} title={inCaivaText(account)}>Your account in CAIVA (1B): <span style={{ color: T.ink2 }}>{account.name}</span></span>;
}

function KeyRows({ groups, onOpen }: { groups: Group[]; onOpen: (g: Group) => void }) {
  return (
    <div className="overflow-x-auto">
      <table className={`w-full min-w-[820px] table-fixed border-collapse ${DENSE}`}>
        <colgroup><col style={{ width: '14%' }} /><col style={{ width: 90 }} /><col style={{ width: '22%' }} /><col style={{ width: 56 }} /><col /><col style={{ width: 120 }} /></colgroup>
        <thead><tr>
          <th className={TH}>Provider</th><th className={TH}>Key</th><th className={TH}>In CAIVA</th><th className={`${TH} text-right`}>PCs</th>
          <th className={TH} title="What CAIVA knows of its use: the provider's report and gateway calls (registered keys), and the holding PCs' direct traffic to the provider (any key)">Use</th>
          <th className={TH}>Last seen</th>
        </tr></thead>
        <tbody>
          {groups.map((g) => (
            <tr key={g.fp} onClick={() => onOpen(g)} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F7FAFC]" data-key-group={g.bank ? 'registered' : 'not-registered'}>
              <td className={TD}>
                <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(g); }} className={`truncate border-0 bg-transparent p-0 text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
                  {g.provider_label}
                </button>
              </td>
              <td className={`${TD} font-mono`}>••••{g.hint ?? '????'}</td>
              <td className={`${TD} truncate`}><InCaiva account={g.account} /></td>
              <td className={`${TD} text-right tabular-nums`}>{g.pcs}</td>
              <td className={`${TD} truncate`} title={useLine(g.use)}>{useLine(g.use)}</td>
              <td className={`${TD} tabular-nums`}>{when(g.last_seen)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Every PC holding the key: where it sits, the user, first / last seen, gone. */
function Holders({ places }: { places: Place[] }) {
  if (!places.length) return <Empty title="Not found on any PC now." />;
  return (
    <div className="overflow-x-auto">
      <table className={`w-full min-w-[680px] table-fixed border-collapse ${DENSE}`} data-key-places>
        <colgroup><col style={{ width: '20%' }} /><col /><col style={{ width: '14%' }} /><col style={{ width: 104 }} /><col style={{ width: 104 }} /><col style={{ width: 90 }} /></colgroup>
        <thead><tr>
          <th className={TH}>PC</th><th className={TH}>Where</th><th className={TH}>User</th><th className={TH}>First seen</th><th className={TH}>Last seen</th><th className={TH}>Gone</th>
        </tr></thead>
        <tbody>
          {places.map((p) => (
            <tr key={`${p.host_id}-${p.kind}-${p.where}`} className="border-b border-[#EEF1F4] last:border-0" style={p.gone_at ? { opacity: 0.6 } : undefined} data-key-place>
              <td className={TD}>
                <Link href={`/assets/${p.host_id}`} className={`block truncate font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{p.host_name ?? `Asset ${p.host_id}`}</Link>
              </td>
              <td className={TD} title={p.where}>
                <span className="block truncate font-mono text-[11.5px]">{p.where}</span>
                <span className="text-[10.5px]" style={MUTED_CELL}>{p.kind === 'env' ? 'environment variable' : 'file'}{p.scope ? ` · ${p.scope === 'machine' ? 'all users' : 'this user'}` : ''}{p.app ? ` · ${p.app}` : ''} · seen by {p.origin === 'agent' ? 'agent' : 'agentless scan'}</span>
              </td>
              <td className={`${TD} truncate`}>{p.user ?? <span style={MUTED_CELL}>{p.scope === 'machine' ? 'all users' : '—'}</span>}</td>
              <td className={`${TD} tabular-nums`}>{when(p.first_seen)}</td>
              <td className={`${TD} tabular-nums`}>{when(p.last_seen)}</td>
              <td className={`${TD} tabular-nums`}>{p.gone_at ? dateOnly(p.gone_at) : <span style={MUTED_CELL}>still there</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Registered keys: the provider's own report (when CAIVA reads it) and the calls through the AI gateway. */
function RegisteredUse({ g }: { g: Group }) {
  const r = g.use?.provider_report, gw = g.use?.gateway;
  const report = !r ? null : !r.supported ? (r.note ?? `${g.provider_label} gives no usage report CAIVA can read.`)
    : !r.watching ? 'CAIVA is not reading this provider\'s usage report. Turn it on with "Where it\'s used" below (needs the provider\'s admin key).'
    : r.error ? `The provider's report could not be read: ${r.error}`
    : r.this_key ? `This key: ${compact(r.this_key.requests)} requests, ${compact(r.this_key.tokens)} tokens in the last ${r.days} days (whole account: ${compact(r.account?.requests)} requests, ${usd(r.account?.cost_usd)}).`
    : `Whole provider account: ${compact(r.account?.requests)} requests, ${compact(r.account?.tokens)} tokens, ${usd(r.account?.cost_usd)} in the last ${r.days} days. The report does not single out this key.`;
  return (
    <ul className="m-0 flex list-disc flex-col gap-1 py-2.5 pl-8 pr-4 text-[12.5px]" style={{ color: T.text }} data-key-registered-use>
      <li><b>What the provider reports:</b> {report}{r?.pulled_at ? <span style={MUTED_CELL}> (read {when(r.pulled_at)})</span> : null}</li>
      <li><b>Through the CAIVA AI gateway</b> (this provider connection, last {gw?.days ?? 30} days): {gw?.calls
        ? `${compact(gw.calls)} calls, ${compact(gw.tokens)} tokens, ${usd(gw.cost_usd)}; last ${when(gw.last_at)}.` : 'no calls.'}</li>
    </ul>
  );
}

/** Any key: each holding PC's direct traffic to the key's provider, from the agent's network watch. */
function DirectUse({ g }: { g: Group }) {
  const d = g.use?.direct;
  if (!d) return <p className="m-0 px-4 py-2.5 text-[12.5px]" style={MUTED_CELL}>CAIVA does not watch network traffic to this provider.</p>;
  if (!d.rows.length) return <p className="m-0 px-4 py-2.5 text-[12.5px]" style={MUTED_CELL}>No traffic to {d.service_name} seen from these PCs since their network watch began.</p>;
  return (
    <div className="overflow-x-auto">
      <table className={`w-full min-w-[680px] table-fixed border-collapse ${DENSE}`} data-key-direct>
        <colgroup><col style={{ width: '20%' }} /><col /><col style={{ width: '14%' }} /><col style={{ width: 72 }} /><col style={{ width: 90 }} /><col style={{ width: 110 }} /></colgroup>
        <thead><tr>
          <th className={TH}>PC</th><th className={TH}>Program</th><th className={TH}>User</th>
          <th className={`${TH} text-right`} title="Minutes in which a connection was open (sampled every minute)">Minutes</th>
          <th className={`${TH} text-right`} title="Connections open at those minutes, added up">Connections</th><th className={TH}>Last seen</th>
        </tr></thead>
        <tbody>
          {d.rows.map((r) => (
            <tr key={`${r.host_id}|${r.user}|${r.process}`} className="border-b border-[#EEF1F4] last:border-0">
              <td className={`${TD} truncate font-semibold`}>{r.host_name ?? `Asset ${r.host_id}`}</td>
              <td className={`${TD} truncate`} title={r.process ?? undefined}>
                {r.process ?? <span style={MUTED_CELL}>unknown</span>}
                {r.browser_or_chat_app && <span className="ml-1 text-[10.5px]" style={MUTED_CELL} title="A browser or chat app usually signs in to the vendor's own site, not with an API key">browser or chat app</span>}
              </td>
              <td className={`${TD} truncate`}>{r.user ?? <span style={MUTED_CELL}>—</span>}</td>
              <td className={`${TD} text-right tabular-nums`}>{minutes(r.minutes)}</td>
              <td className={`${TD} text-right tabular-nums`}>{compact(r.connections)}</td>
              <td className={`${TD} tabular-nums`}>{when(r.last_seen)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function KeysOnPcsTab() {
  const [gone, setGone] = useState(false);
  const [showExamples, setShowExamples] = useState(false);
  const q = useQuery({
    queryKey: [...KEYS_QK.sightings, gone],
    queryFn: async () => (await apiClient.get<View>('/ai-keys/sightings', { params: { include_gone: gone } })).data,
    refetchInterval: 120_000,
  });
  const [open, setOpen] = useState<Group | null>(null);
  const [account, setAccount] = useState<number | null>(null);
  const d = q.data;
  const s = d?.summary;
  const caivaOwn = d?.groups.filter((g) => g.account?.kind === 'caiva') ?? [];
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-keys-on-pcs>
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-[12.5px]" style={{ color: T.muted }}>
          AI provider keys found on PCs, where each one sits and what CAIVA knows of its use. CAIVA keeps only a fingerprint of each key and its last 4 characters, never the key.
        </p>
        <HowThisWorks compact>
          <p className="mb-2">
            The CAIVA agent and the agentless scan look for AI provider keys (OpenAI, Anthropic, Google, Azure OpenAI, Groq, xAI, Mistral,
            Hugging Face, OpenRouter) in environment variables and in files in user folders and project folders on each drive.
            The key never leaves the PC: only a one-way fingerprint and the last 4 characters are sent.
          </p>
          <p className="mb-2">
            <b>CAIVA&apos;s own key (1A)</b>: the key CAIVA&apos;s own AI runs on. It belongs on the CAIVA server only, so on a PC it is a leak.
            <b> Your account in CAIVA (1B)</b>: the key has the same fingerprint as a provider connection your organization added under AI gateway &gt; Providers.
            <b> Not in CAIVA</b>: no provider connection in CAIVA has this key. CAIVA cannot tell whose key it is.
          </p>
          <p className="mb-2">
            Keys are used straight with the vendor, so CAIVA cannot tie a call to a key. For a registered key it shows the provider&apos;s own
            usage report and the calls through the AI gateway; for every key, each holding PC&apos;s direct traffic to that provider (by any key).
          </p>
          <p>CAIVA only watches: to stop a key, revoke it at the provider.</p>
        </HowThisWorks>
        <span className="flex-1" />
        <label className="flex items-center gap-1.5 text-[12px]" style={{ color: T.ink2 }}>
          <input type="checkbox" checked={gone} onChange={(e) => setGone(e.target.checked)} /> Show keys no longer found
        </label>
      </div>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /> : !d || !s ? <Loading what="keys found on PCs" /> : (
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="flex items-center gap-3 rounded-xl border bg-white px-4 py-3" style={{ borderColor: T.border }} data-summary="registered">
              <KeyRound size={18} style={{ color: T.base }} aria-hidden />
              <span className="text-[13px]" style={{ color: T.text }}>
                <b>{plural(s.bank_keys.keys, 'key')}</b> in CAIVA (1A CAIVA&apos;s own, 1B your accounts), found on <b>{plural(s.bank_keys.pcs, 'PC')}</b>
                {!!caivaOwn.length && <span style={{ color: AMBER }}> · {caivaOwn.length === 1 ? "CAIVA's own key (1A) is" : `${caivaOwn.length} are CAIVA's own key (1A)`} on {plural(new Set(caivaOwn.flatMap((g) => g.places.filter((p) => !p.gone_at).map((p) => p.host_id))).size, 'PC')}: {LEAK}</span>}
              </span>
            </div>
            <div className="flex items-center gap-3 rounded-xl border bg-white px-4 py-3" style={{ borderColor: T.border }} data-summary="not-registered">
              <ShieldQuestion size={18} style={{ color: s.other_keys.keys ? '#B45309' : T.muted }} aria-hidden />
              <span className="text-[13px]" style={{ color: T.text }}><b>{plural(s.other_keys.keys, 'key')}</b> not in CAIVA, found on <b>{plural(s.other_keys.pcs, 'PC')}</b></span>
            </div>
          </div>
          <Box title={`Keys found (${d.groups.length})`} sub="One row per key. Click a key for the PCs holding it, where, and its use.">
            {d.groups.length ? <KeyRows groups={d.groups} onOpen={setOpen} />
              : <Empty title="No AI keys found on PCs yet.">The agent looks through user folders and project folders on each drive every hour.</Empty>}
            {!!d.examples?.length && (
              <div className="border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.muted }} data-key-examples="">
                Hidden as examples ({d.examples.length}): made-up keys found only in test code or ending like a placeholder (…1234, …abcd, …testing-only).{' '}
                <button type="button" onClick={() => setShowExamples((v) => !v)} aria-expanded={showExamples}
                  className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{showExamples ? 'Hide' : 'Show'}</button>
              </div>
            )}
            {showExamples && !!d.examples?.length && <KeyRows groups={d.examples} onOpen={setOpen} />}
          </Box>
        </>
      )}
      {open && (
        <RightSlidePanel isOpen onClose={() => setOpen(null)} title={`${open.provider_label} key ••••${open.hint ?? '????'}`}
          subtitle={inCaivaText(open.account)} width="w-full max-w-3xl"
          footer={open.account ? (
            <div className="flex justify-end">
              <button type="button" onClick={() => { setAccount(open.account!.id); setOpen(null); }} className={`rounded-md border px-3 py-1.5 text-[12.5px] font-semibold ${focusRing}`} style={{ borderColor: T.base, color: T.base }}>
                Where it&apos;s used, with the provider&apos;s report
              </button>
            </div>
          ) : undefined}>
          <div className="flex flex-col gap-3">
            {!open.account && (
              <p className="rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }}>
                No provider connection in CAIVA has this key, so CAIVA has no provider report or gateway calls for it. Ask the people on these PCs what it is for.
              </p>
            )}
            <Box title={`PCs holding this key (${open.pcs})`}><Holders places={open.places} /></Box>
            {open.account && <Box title="Use: provider report and AI gateway"><RegisteredUse g={open} /></Box>}
            <Box title={`Use: direct traffic to ${open.use?.direct?.service_name ?? open.provider_label}`}
              sub={`Each holding PC's direct traffic to ${open.use?.direct?.service_name ?? open.provider_label} since the agent was installed (any key). The call goes straight to the vendor, so CAIVA cannot tie it to this key.`}>
              <DirectUse g={open} />
            </Box>
          </div>
        </RightSlidePanel>
      )}
      {account != null && <WhereUsedPanel connId={account} canEdit={!!d?.can_edit} onClose={() => setAccount(null)} />}
    </div>
  );
}
