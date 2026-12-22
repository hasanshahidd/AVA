'use client';

/** The request log's "Refused" view: calls stopped before a route (no or malformed key, unknown, revoked or expired
 *  key, blocked PC). Each row is one PC + key prefix + reason in one minute, with how many attempts it holds; only
 *  the key's prefix is ever kept. Administrators block or unblock the PC from its row. */
import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { QK, errText, getRefusals, type Range, type RefusalReason } from './_api';
import { BlockButton, Machine, useBlocking } from './_parts';
import { Empty, Failed, Loading, TD, TH, btn, compact, when } from '@/components/ai/ui';

const PAGE_SIZE = 25;
const REASON_COLOR: Record<RefusalReason, string> = {
  invalid_key: '#64748B', unknown_key: '#B45309', key_revoked: '#B91C1C', key_expired: '#B45309', pc_blocked: '#7C3AED',
  mcp_server: '#0E7490', mcp_tool: '#0E7490',
};

export function RefusedTable({ range, keyId, q }: { range: Range; keyId?: string; q?: string }) {
  const [reason, setReason] = useState('');
  const [paging, setPaging] = useState({ base: '', page: 1 });
  const base = JSON.stringify({ range, keyId, q, reason });
  const page = paging.base === base ? paging.page : 1;
  const params = { range, page, page_size: PAGE_SIZE, ...(keyId ? { key_id: keyId } : {}), ...(q ? { q } : {}), ...(reason ? { reason } : {}) };
  const r = useQuery({ queryKey: QK.refusals(params), queryFn: () => getRefusals(params), placeholderData: keepPreviousData, refetchInterval: 60_000 });
  const b = useBlocking();
  const d = r.data;
  const pages = d ? Math.max(1, Math.ceil(d.total / PAGE_SIZE)) : 1;
  return (
    <Box title="Refused calls" data-ai-gateway-refused
      sub={d ? `${compact(d.attempts)} attempt${d.attempts === 1 ? '' : 's'} in ${d.total.toLocaleString()} row${d.total === 1 ? '' : 's'}: one row per PC, key and reason per minute. Only the start of a key is kept, never the key. A call that names no tenant (no gateway key and no tenant address) cannot be listed here.` : undefined}
      right={d && (
        <select aria-label="Reason" value={reason} onChange={(e) => setReason(e.target.value)}
          className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: reason ? T.base : T.border, color: reason ? T.base : T.ink2 }}>
          <option value="">Reason: all</option>
          {Object.entries(d.reasons).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      )}>
      {b.error && <div className="p-3"><Failed message={errText(b.error)} /></div>}
      {r.isError ? <div className="p-3"><Failed message={errText(r.error, 'view')} onRetry={() => r.refetch()} /></div>
        : !d ? <Loading what="the refused calls" />
          : !d.items.length ? (
            <Empty title="No refused calls in this range.">Calls with a wrong, revoked or expired key, or from a blocked PC, show here.</Empty>
          ) : (
            <div className="overflow-x-auto">
              <table className={`w-full min-w-[980px] table-fixed border-collapse ${DENSE}`}>
                <colgroup>
                  <col style={{ width: 140 }} /><col style={{ width: 132 }} /><col /><col style={{ width: '22%' }} /><col style={{ width: 84 }} />
                  <col style={{ width: 110 }} />{b.canEdit && <col style={{ width: 124 }} />}
                </colgroup>
                <thead>
                  <tr>
                    <th className={TH}>Last attempt</th><th className={TH}>Reason</th><th className={TH}>PC / server</th><th className={TH}>Key</th>
                    <th className={`${TH} text-right`}>Attempts</th><th className={TH}>Endpoint</th>{b.canEdit && <th className={TH}><span className="sr-only">Actions</span></th>}
                  </tr>
                </thead>
                <tbody>
                  {d.items.map((x) => (
                    <tr key={x.id} className="border-b border-[#EEF1F4] last:border-0" data-refused-row={x.reason}>
                      <td className={`${TD} tabular-nums`} title={x.count > 1 ? `First at ${when(x.first_at)}` : undefined}>{when(x.last_at)}</td>
                      <td className={TD}><span className="font-semibold" style={{ color: REASON_COLOR[x.reason] }}>{x.reason_label}</span></td>
                      <td className={`${TD} truncate`}><Machine machine={x.machine} ip={x.client_ip} host={x.host} />{x.blocked && x.reason !== 'pc_blocked' && <span className="ml-1 text-[10.5px] font-semibold" style={{ color: '#7C3AED' }}>blocked now</span>}</td>
                      <td className={`${TD} truncate`} title={x.key_prefix ? `${x.key_prefix}… (only the start of the key is kept)` : 'No key was sent'}>
                        {x.key_name ? <span style={{ color: T.text }}>{x.key_name}</span> : null}
                        <span className={`${x.key_name ? 'block' : ''} truncate font-mono text-[11px]`} style={{ color: T.muted }}>{x.key_prefix ? `${x.key_prefix}…` : 'no key sent'}</span>
                      </td>
                      <td className={`${TD} text-right tabular-nums font-semibold`}>{x.count.toLocaleString()}</td>
                      <td className={`${TD} truncate text-[12px]`} style={{ color: T.muted }}>{x.endpoint ?? '—'}</td>
                      {b.canEdit && <td className={`${TD} text-right`}><BlockButton b={b} ip={x.client_ip} hostId={x.host?.id ?? null} name={x.machine ?? x.client_ip ?? 'this PC'} small /></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      {d && d.total > PAGE_SIZE && (
        <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.ink2 }}>
          <span className="tabular-nums">Page {page} of {pages}</span>
          <button type="button" className={`${btn} inline-flex items-center`} style={{ borderColor: T.border }} disabled={page <= 1}
            onClick={() => setPaging({ base, page: page - 1 })} aria-label="Previous page"><ChevronLeft size={14} aria-hidden /></button>
          <button type="button" className={`${btn} inline-flex items-center`} style={{ borderColor: T.border }} disabled={page >= pages}
            onClick={() => setPaging({ base, page: page + 1 })} aria-label="Next page"><ChevronRight size={14} aria-hidden /></button>
        </div>
      )}
    </Box>
  );
}
