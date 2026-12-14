'use client';

/** "Bypassing the gateway" tab (key bypass): PCs and programs that reached an AI provider's API directly instead of through CAIVA,
 *  from the AI network watch. Browsers, the providers' chat apps and the CAIVA server itself are left out.
 *  Administrators raise them as findings on each PC's asset. */
import { useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ShieldAlert } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, errText, getBypass, raiseBypassFindings, type Range } from './_api';
import { RANGES } from './_overview';
import { Empty, Failed, Loading, Segmented, TD, TH, compact, primary, when } from '@/components/ai/ui';

export function BypassTab({ goRoutes }: { goRoutes: () => void }) {
  const qc = useQueryClient();
  const [range, setRange] = useState<Range>('7d');
  const q = useQuery({ queryKey: QK.bypass(range), queryFn: () => getBypass(range), refetchInterval: 120_000 });
  const raise = useMutation({ mutationFn: () => raiseBypassFindings(range), onSuccess: () => qc.invalidateQueries({ queryKey: QK.bypass(range) }) });
  const d = q.data;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-bypass>
      <div className="flex flex-wrap items-center gap-2">
        <Segmented label="Time range" value={range} options={RANGES} onChange={setRange} />
        <span className="flex-1" />
        <HowThisWorks compact>
          <p className="mb-2">
            CAIVA&apos;s AI network watch (the agent, or the agentless scan) records which program on each PC talked to which AI service.
            Here are the programs that reached a provider the gateway fronts (one you have an AI model connection for) directly, so they hold a
            working provider key of their own and skip the gateway&apos;s guardrails, budgets and log.
          </p>
          <p>
            Left out: browsers and the providers&apos; own chat apps (web chat, not an API call), and the CAIVA server itself. The watch records
            the service, not the exact address, so check the program before acting. No content is read.
          </p>
        </HowThisWorks>
      </div>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />
        : !d ? <Loading what="direct AI provider use" />
          : (
            <>
              <p className="flex items-start gap-2 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }} data-advice>
                <ShieldAlert size={15} className="mt-0.5 shrink-0" aria-hidden />
                <span><b>{d.advice}</b> Then give each program a gateway key instead, and block the provider&apos;s API at the proxy for everything but the CAIVA server.</span>
              </p>
              <Box title="Bypassing the gateway"
                sub={d.rows.length ? `${d.pcs.toLocaleString()} PC${d.pcs === 1 ? '' : 's'} · ${d.programs.toLocaleString()} program${d.programs === 1 ? '' : 's'} reached ${d.services.map((s) => s.name).join(', ')} directly` : undefined}
                right={d.can_edit && d.rows.length ? (
                  <button type="button" className={primary} style={{ background: T.base }} disabled={raise.isPending} onClick={async () => {
                    if (await confirmDialog({ title: 'Raise as findings', confirmLabel: 'Raise findings',
                      message: `Add a finding on each of the ${d.pcs.toLocaleString()} PC${d.pcs === 1 ? '' : 's'} for each provider it reached directly. A PC that already has the finding keeps one.` })) raise.mutate();
                  }}>
                    Raise as findings
                  </button>
                ) : undefined}>
                {raise.isError && <div className="p-3"><Failed message={errText(raise.error)} /></div>}
                {raise.isSuccess && (
                  <p role="status" className="px-4 pt-3 text-[12.5px]" style={{ color: T.success }}>
                    {raise.data.findings.toLocaleString()} finding{raise.data.findings === 1 ? '' : 's'} on {raise.data.pcs.toLocaleString()} PC{raise.data.pcs === 1 ? '' : 's'}: see each asset&apos;s findings.
                  </p>
                )}
                {!d.services.length ? (
                  <Empty title="No AI provider connected yet." action={<button type="button" onClick={goRoutes} className={`text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Add a provider</button>}>
                    Once the gateway fronts a provider (an AI model connection for OpenAI, Anthropic and the like), programs that call that provider directly show here.
                  </Empty>
                ) : !d.network_watch ? (
                  <Empty title="The AI network watch has not reported yet.">
                    It needs the CAIVA agent (1.4.1 or later) or an agentless scan on the PCs. Nothing can be checked until then.
                  </Empty>
                ) : !d.rows.length ? (
                  <Empty title="Nothing bypassed the gateway in this period.">
                    No program reached {d.services.map((s) => s.name).join(', ')} directly from a watched PC.
                  </Empty>
                ) : (
                  <div className="overflow-x-auto">
                    <table className={`w-full min-w-[900px] table-fixed border-collapse ${DENSE}`}>
                      <colgroup>
                        <col style={{ width: '20%' }} /><col style={{ width: '18%' }} /><col /><col style={{ width: '14%' }} />
                        <col style={{ width: 70 }} /><col style={{ width: 120 }} />
                      </colgroup>
                      <thead>
                        <tr>
                          <th className={TH}>PC / server</th><th className={TH}>Provider</th><th className={TH}>Program</th><th className={TH}>User</th>
                          <th className={`${TH} text-right`}>Minutes</th><th className={TH}>Last seen</th>
                        </tr>
                      </thead>
                      <tbody>
                        {d.rows.map((r) => (
                          <tr key={`${r.host_id}-${r.service}-${r.user}-${r.process}`} className="border-b border-[#EEF1F4] last:border-0" data-bypass-row>
                            <td className={TD}>
                              <Link href={`/assets/${r.host_id}`} className={`block truncate font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}
                                title={`Open the asset ${r.host_name ?? r.host_id}`}>{r.host_name ?? `Asset ${r.host_id}`}</Link>
                              {r.host_ip && <span className="block truncate font-mono text-[10.5px]" style={{ color: T.muted }}>{r.host_ip}</span>}
                            </td>
                            <td className={`${TD} truncate`}>{r.service_name}</td>
                            <td className={`${TD} truncate`} title={r.process_path ?? undefined}><span className="font-mono text-[11.5px]">{r.process ?? 'unknown program'}</span></td>
                            <td className={`${TD} truncate`}>{r.user ?? <span style={{ color: T.muted }}>—</span>}</td>
                            <td className={`${TD} text-right tabular-nums`} title={`${r.connections.toLocaleString()} connections seen`}>{compact(r.minutes)}</td>
                            <td className={`${TD} tabular-nums`}>{when(r.last_seen)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Box>
            </>
          )}
    </div>
  );
}
