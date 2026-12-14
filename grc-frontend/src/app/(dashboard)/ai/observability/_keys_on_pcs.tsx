'use client';

/** AI Observability > Keys on PCs (/ai-keys/sightings): AI provider keys the agent or the agentless scan found on PCs, split
 *  into the bank's keys (the key of a provider account under AI gateway > Providers) and other keys (personal or unknown, a strong
 *  shadow-AI signal). Click a key for the PCs holding it. CAIVA stores only a fingerprint and the last 4 characters. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { KeyRound, ShieldAlert } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { Empty, Failed, Loading, TD, TH, errText, when } from '@/components/ai/ui';
import { KEYS_QK, PlacesTable, WhereUsedPanel, type Place } from '../gateway/_key_usage';

type Group = {
  fp: string; provider: string; provider_label: string; hint: string | null; bank: boolean;
  account: { id: number; name: string; provider: string } | null; pcs: number; places: Place[]; last_seen: string | null;
};
type Side = { keys: number; pcs: number };
type View = { groups: Group[]; summary: { bank_keys: Side; other_keys: Side }; can_edit: boolean };

function KeyRows({ groups, onOpen }: { groups: Group[]; onOpen: (g: Group) => void }) {
  return (
    <table className={`w-full table-fixed border-collapse ${DENSE}`}>
      <colgroup><col style={{ width: '22%' }} /><col style={{ width: 110 }} /><col /><col style={{ width: 80 }} /><col style={{ width: 130 }} /></colgroup>
      <thead><tr>
        <th className={TH}>Provider</th><th className={TH}>Key</th><th className={TH}>Account</th><th className={`${TH} text-right`}>PCs</th><th className={TH}>Last seen</th>
      </tr></thead>
      <tbody>
        {groups.map((g) => (
          <tr key={g.fp} onClick={() => onOpen(g)} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F7FAFC]" data-key-group={g.bank ? 'bank' : 'other'}>
            <td className={TD}>
              <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(g); }} className={`truncate border-0 bg-transparent p-0 text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
                {g.provider_label}
              </button>
            </td>
            <td className={`${TD} font-mono`}>••••{g.hint ?? '????'}</td>
            <td className={`${TD} truncate`}>{g.account ? g.account.name : <span style={{ color: T.muted }}>not one of the bank&apos;s keys</span>}</td>
            <td className={`${TD} text-right tabular-nums`}>{g.pcs}</td>
            <td className={`${TD} tabular-nums`}>{when(g.last_seen)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function KeysOnPcsTab() {
  const [gone, setGone] = useState(false);
  const q = useQuery({
    queryKey: [...KEYS_QK.sightings, gone],
    queryFn: async () => (await apiClient.get<View>('/ai-keys/sightings', { params: { include_gone: gone } })).data,
    refetchInterval: 120_000,
  });
  const [open, setOpen] = useState<Group | null>(null);
  const [account, setAccount] = useState<number | null>(null);
  const d = q.data;
  const bank = d?.groups.filter((g) => g.bank) ?? [];
  const other = d?.groups.filter((g) => !g.bank) ?? [];
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-keys-on-pcs>
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-[12.5px]" style={{ color: T.muted }}>
          AI provider keys found on PCs in environment variables and app config files. CAIVA only stores a fingerprint of each key and its last 4 characters, never the key.
        </p>
        <HowThisWorks compact>
          <p className="mb-2">
            The CAIVA agent and the agentless scan look for AI provider keys (OpenAI, Anthropic, Google, Azure OpenAI, Groq, xAI, Mistral,
            Hugging Face, OpenRouter) in environment variables and in the config files of AI tools such as Codex, VS Code, Continue and Aider.
            The key never leaves the PC: only a one-way fingerprint and the last 4 characters are sent.
          </p>
          <p className="mb-2">
            <b>The bank&apos;s keys</b> have the same fingerprint as a provider account&apos;s key under AI gateway &gt; Providers. <b>Other keys</b> are
            personal or unknown keys: someone uses AI with a key the bank does not control, a strong shadow-AI signal.
          </p>
          <p>CAIVA only watches: to stop a key, revoke it at the provider.</p>
        </HowThisWorks>
        <span className="flex-1" />
        <label className="flex items-center gap-1.5 text-[12px]" style={{ color: T.ink2 }}>
          <input type="checkbox" checked={gone} onChange={(e) => setGone(e.target.checked)} /> Show keys no longer found
        </label>
      </div>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /> : !d ? <Loading what="keys found on PCs" /> : (
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="flex items-center gap-3 rounded-xl border bg-white px-4 py-3" style={{ borderColor: T.border }} data-summary="bank">
              <KeyRound size={18} style={{ color: T.base }} aria-hidden />
              <span className="text-[13px]" style={{ color: T.text }}><b>{d.summary.bank_keys.keys}</b> of the bank&apos;s keys found on <b>{d.summary.bank_keys.pcs}</b> PC{d.summary.bank_keys.pcs === 1 ? '' : 's'}</span>
            </div>
            <div className="flex items-center gap-3 rounded-xl border px-4 py-3" style={{ borderColor: d.summary.other_keys.keys ? '#FDE68A' : T.border, background: d.summary.other_keys.keys ? '#FFFBEB' : '#fff' }} data-summary="other">
              <ShieldAlert size={18} style={{ color: d.summary.other_keys.keys ? '#B45309' : T.muted }} aria-hidden />
              <span className="text-[13px]" style={{ color: T.text }}><b>{d.summary.other_keys.keys}</b> other key{d.summary.other_keys.keys === 1 ? '' : 's'} (personal or unknown) found on <b>{d.summary.other_keys.pcs}</b> PC{d.summary.other_keys.pcs === 1 ? '' : 's'}</span>
            </div>
          </div>
          <Box title={`The bank's keys (${bank.length})`} sub="Keys of the provider accounts under AI gateway > Providers.">
            {bank.length ? <KeyRows groups={bank} onOpen={setOpen} /> : <Empty title="None of the bank's keys found on a PC.">A provider account&apos;s key shows here once a PC holding it is scanned.</Empty>}
          </Box>
          <Box title={`Other keys: personal or unknown (${other.length})`} sub="Keys the bank does not hold under AI gateway > Providers: AI used outside the bank's control.">
            {other.length ? <KeyRows groups={other} onOpen={setOpen} /> : <Empty title="No other keys found." />}
          </Box>
        </>
      )}
      {open && (
        <RightSlidePanel isOpen onClose={() => setOpen(null)} title={`${open.provider_label} key ••••${open.hint ?? '????'}`}
          subtitle={open.account ? `The bank's key: ${open.account.name}` : 'Not one of the bank\'s keys (personal or unknown)'} width="w-full max-w-3xl"
          footer={open.account ? (
            <div className="flex justify-end">
              <button type="button" onClick={() => { setAccount(open.account!.id); setOpen(null); }} className={`rounded-md border px-3 py-1.5 text-[12.5px] font-semibold ${focusRing}`} style={{ borderColor: T.base, color: T.base }}>
                Where it&apos;s used, with the provider&apos;s report
              </button>
            </div>
          ) : undefined}>
          <div className="flex flex-col gap-3">
            {!open.account && (
              <p className="rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }}>
                This key does not match any provider account of the bank. Ask the people on these PCs what it is for; a personal key sends bank data to an account the bank cannot see.
              </p>
            )}
            <Box title={`PCs holding this key (${open.pcs})`}><PlacesTable places={open.places} /></Box>
          </div>
        </RightSlidePanel>
      )}
      {account != null && <WhereUsedPanel connId={account} canEdit={!!d?.can_edit} onClose={() => setAccount(null)} />}
    </div>
  );
}
