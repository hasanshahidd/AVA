'use client';

/** AI usage > "Your own AI accounts" (owner 2026-12-14): per AI account of the organization's own and per CAIVA
 *  key on it, the calls, tokens and cost of the period, from the AI gateway's request log (/ai-gateway/own-usage).
 *  Billed by the organization's provider to it, so never part of CAIVA's own usage (the other page). */
import { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../ai-guardrails/_box';
import { QK, errText, getOwnUsage, type Range, type UsageFigures } from '../../ai/gateway/_api';
import { RANGES } from '../../ai/gateway/_overview';
import { CostTotal } from '../../ai/gateway/_parts';
import { Empty, Failed, Loading, Segmented, TD, TH, compact } from '@/components/ai/ui';

function Figures({ f }: { f: UsageFigures }) {
  return (
    <>
      <td className={`${TD} text-right tabular-nums`}>{compact(f.requests)}</td>
      <td className={`${TD} text-right tabular-nums`}>{compact(f.tokens_in)}</td>
      <td className={`${TD} text-right tabular-nums`}>{compact(f.tokens_out)}</td>
      <td className={`${TD} text-right tabular-nums`}><CostTotal cost={f.cost_usd} unpriced={f.unpriced_requests} /></td>
    </>
  );
}

export function OwnAccountsUsage() {
  const [range, setRange] = useState<Range>('30d');
  const q = useQuery({ queryKey: QK.ownUsage(range), queryFn: () => getOwnUsage(range), refetchInterval: 60_000 });
  const d = q.data;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-usage-own>
      <p className="m-0 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }}>
        <b style={{ color: T.text }}>Billed by your provider to you; not part of CAIVA&apos;s usage.</b> These are your apps&apos; calls through the AI gateway
        on your organization&apos;s own AI accounts, with the CAIVA key each came with. Costs use the model price list (or your own price).
        The accounts and their keys are set up in <Link href="/ai/gateway?tab=providers" className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>AI gateway → Your own AI account</Link>.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Segmented label="Time range" value={range} options={RANGES} onChange={setRange} />
        {d && (
          <span className="text-[12.5px] tabular-nums" style={{ color: T.ink2 }} data-own-totals>
            <b>{compact(d.totals.requests)}</b> calls · <b>{compact(d.totals.tokens_in + d.totals.tokens_out)}</b> tokens · <b><CostTotal cost={d.totals.cost_usd} unpriced={d.totals.unpriced_requests} /></b>
          </span>
        )}
      </div>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />
        : !d ? <Loading what="your own AI accounts' usage" />
          : !d.accounts.length ? (
            <Box title="Your own AI accounts">
              <Empty title="No AI account of your own yet.">Add one with your own key under AI gateway → Your own AI account.</Empty>
            </Box>
          ) : d.accounts.map((a) => (
            <Box key={a.connection_id} title={a.name} sub={a.provider_label ?? undefined} data-own-account={a.connection_id}>
              <div className="overflow-x-auto">
                <table className={`w-full table-fixed border-collapse ${DENSE}`}>
                  <colgroup><col /><col style={{ width: 90 }} /><col style={{ width: 100 }} /><col style={{ width: 100 }} /><col style={{ width: 110 }} /></colgroup>
                  <thead>
                    <tr><th className={TH}>CAIVA key</th><th className={`${TH} text-right`}>Calls</th><th className={`${TH} text-right`}>Tokens in</th>
                      <th className={`${TH} text-right`}>Tokens out</th><th className={`${TH} text-right`}>Cost</th></tr>
                  </thead>
                  <tbody>
                    {!a.keys.length ? (
                      <tr><td colSpan={5} className={`${TD} py-4`} style={{ color: T.muted }}>No calls on this account in this period.</td></tr>
                    ) : a.keys.map((k) => (
                      <tr key={String(k.key_id)} className="border-b border-[#EEF1F4]" data-own-key={k.key_id ?? ''}>
                        <td className={`${TD} truncate font-semibold`} style={{ color: T.text }} title={k.name}>{k.name}</td>
                        <Figures f={k} />
                      </tr>
                    ))}
                    <tr style={{ background: T.soft }} data-own-account-total>
                      <td className={`${TD} font-semibold`} style={{ color: T.text }}>Account total</td>
                      <Figures f={a} />
                    </tr>
                  </tbody>
                </table>
              </div>
            </Box>
          ))}
    </div>
  );
}
