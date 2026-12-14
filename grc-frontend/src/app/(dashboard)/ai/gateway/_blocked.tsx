'use client';

/** "Blocked PCs" on the Keys & access tab: the machines whose gateway calls are refused whatever key they send, with
 *  how many attempts they made since; administrators unblock one, or block an address by hand (PCs are usually
 *  blocked from the Request log, its Refused view or the Overview's By PC table). */
import { useState } from 'react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { errText } from './_api';
import { Machine, useBlocking } from './_parts';
import { Failed, Loading, TD, TH, btn, compact, input, when } from '@/components/ai/ui';

const IP = /^(\d{1,3}(\.\d{1,3}){3}|[0-9a-fA-F:]+:[0-9a-fA-F:]*)$/;

export function BlockedPcs({ openRefused }: { openRefused: () => void }) {
  const b = useBlocking();
  const [ip, setIp] = useState('');
  const ok = IP.test(ip.trim());
  return (
    <Box title="Blocked PCs" data-blocked-pcs
      sub="Calls from these machines are refused whatever key they send, and counted under Request log → Refused. A blocked inventory asset stays blocked on any of its addresses.">
      {b.error && <div className="p-3"><Failed message={errText(b.error)} /></div>}
      {b.isLoading ? <Loading what="the blocked PCs" /> : (
        <div className="flex flex-col">
          {!b.items.length ? (
            <p className="px-4 py-4 text-[12.5px]" style={{ color: T.muted }}>No PC is blocked.{b.canEdit ? ' Use "Block this PC" on a request, a refused call or a row of the By PC table.' : ''}</p>
          ) : (
            <div className="overflow-x-auto">
              <table className={`w-full min-w-[760px] table-fixed border-collapse ${DENSE}`}>
                <colgroup><col /><col style={{ width: '24%' }} /><col style={{ width: 170 }} /><col style={{ width: 120 }} />{b.canEdit && <col style={{ width: 96 }} />}</colgroup>
                <thead>
                  <tr>
                    <th className={TH}>PC / server</th><th className={TH}>Note</th><th className={TH}>Blocked</th><th className={`${TH} text-right`}>Refused (30 days)</th>
                    {b.canEdit && <th className={TH}><span className="sr-only">Actions</span></th>}
                  </tr>
                </thead>
                <tbody>
                  {b.items.map((x) => (
                    <tr key={x.id} className="border-b border-[#EEF1F4] last:border-0" data-blocked-row>
                      <td className={`${TD} truncate`}><Machine machine={x.machine} ip={x.client_ip} host={x.host} /></td>
                      <td className={`${TD} truncate`} title={x.note ?? undefined}>{x.note ?? <span style={{ color: T.muted }}>—</span>}</td>
                      <td className={TD}><span className="tabular-nums">{when(x.blocked_at)}</span><span className="block truncate text-[11px]" style={{ color: T.muted }}>{x.blocked_by}</span></td>
                      <td className={`${TD} text-right tabular-nums`}>
                        {x.refused_30d ? <button type="button" onClick={openRefused} className={`hover:underline ${focusRing}`} style={{ color: T.base }}>{compact(x.refused_30d)}</button> : '0'}
                      </td>
                      {b.canEdit && (
                        <td className={`${TD} text-right`}>
                          <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2 }} disabled={b.pending}
                            onClick={() => b.askUnblock(x)} aria-label={`Unblock ${x.machine ?? x.client_ip}`}>Unblock</button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {b.canEdit && (
            <form className="flex flex-wrap items-center gap-2 border-t px-4 py-2.5" style={{ borderColor: T.border }}
              onSubmit={(e) => { e.preventDefault(); if (ok) { b.askBlock(ip.trim(), null, ip.trim()); setIp(''); } }}>
              <label className="text-[12.5px]" style={{ color: T.ink2 }} htmlFor="block-ip">Block an address</label>
              <input id="block-ip" value={ip} onChange={(e) => setIp(e.target.value)} placeholder="e.g. 10.20.4.17" maxLength={45}
                className={`${input} ${focusRing} w-[180px] py-1 font-mono text-[12.5px]`} style={{ borderColor: ip && !ok ? T.danger : T.border }} aria-invalid={!!ip && !ok} />
              <button type="submit" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} disabled={!ok || b.pending}>Block</button>
            </form>
          )}
        </div>
      )}
    </Box>
  );
}
