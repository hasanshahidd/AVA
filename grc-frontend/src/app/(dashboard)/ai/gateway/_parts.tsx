'use client';

/** Small pieces the gateway tabs share: a call's cost (with "at list price" or "no price set", never a made-up $0),
 *  the calling machine, and blocking a PC from the gateway (useBlocking + BlockButton). */
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Ban } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { confirmDialog } from '../../helpdesk/_confirm';
import { PRICES_HREF, QK, blockPc, getBlocked, unblockPc, type BlockedPc } from './_api';
import { btn, usd } from '@/components/ai/ui';

/** A cost: the amount (dotted when it is the model's public list price), or "no price set" when tokens were used
 *  but the model has no price; administrators get a link to set one. */
/** A real but tiny cost reads "< $0.0001", never "$0.0000" (which reads as free). */
export const money = (n: number) => (n > 0 && n < 0.0001 ? '< $0.0001' : usd(n));

/** A summed cost: "no price set" when nothing priced was spent but some calls had an unpriced model, a "*" when
 *  only some did (they are not in the sum). */
export function CostTotal({ cost, unpriced }: { cost: number; unpriced?: number }) {
  if (unpriced && !cost) return <span style={{ color: T.muted }} data-cost="unpriced">no price set</span>;
  if (!unpriced) return <>{money(cost)}</>;
  return (
    <span title={`${unpriced.toLocaleString()} call${unpriced === 1 ? '' : 's'} used a model with no price: not in this sum`}>
      {money(cost)}<span style={{ color: T.muted }}>*</span>
    </span>
  );
}

export function Cost({ cost, basis, tokens, canSet, long }: {
  cost: number | null; basis: 'list' | 'tenant' | null; tokens: number | null; canSet?: boolean; long?: boolean;
}) {
  if (cost == null) {
    if (tokens == null) return <>—</>;
    return (
      <span style={{ color: T.muted }} title="This model has no price: neither a list price CAIVA knows nor one set for this tenant." data-cost="unpriced">
        no price set{canSet && <> · <Link href={PRICES_HREF} className={`hover:underline ${focusRing}`} style={{ color: T.base }} onClick={(e) => e.stopPropagation()}>set price</Link></>}
      </span>
    );
  }
  if (basis !== 'list') return <span data-cost="tenant">{money(cost)}</span>;
  return long
    ? <span data-cost="list">{money(cost)} <span style={{ color: T.muted }}>at list price</span></span>
    : <span className="underline decoration-dotted underline-offset-2" title="At the model's public list price" data-cost="list">{money(cost)}</span>;
}

/** The calling machine: its asset (linked), else "CAIVA server" / "Unknown machine", with the address under it. */
export function Machine({ machine, ip, host, inline }: {
  machine: string | null; ip: string | null; host: { id: number; name: string | null } | null; inline?: boolean;
}) {
  const name = host
    ? <Link href={`/assets/${host.id}`} onClick={(e) => e.stopPropagation()} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{machine ?? host.name ?? `Asset ${host.id}`}</Link>
    : machine ? <span style={{ color: machine === 'Unknown machine' ? T.muted : T.text }}>{machine}</span> : <span style={{ color: T.muted }}>—</span>;
  return (
    <>
      {name}
      {ip && <span className={`${inline ? 'ml-1.5' : 'block truncate'} font-mono text-[10.5px]`} style={{ color: T.muted }}>{ip}</span>}
    </>
  );
}

const isLoopback = (ip: string | null) => !!ip && (ip === '::1' || ip.startsWith('127.'));

/** The blocked-PC list, whether the user may change it, and block / unblock with a confirmation. */
export function useBlocking() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.blocked, queryFn: getBlocked, staleTime: 30_000 });
  const done = () => qc.invalidateQueries({ queryKey: ['ai-gateway'] });
  const block = useMutation({ mutationFn: blockPc, onSuccess: done });
  const unblock = useMutation({ mutationFn: (b: BlockedPc) => unblockPc(b.id), onSuccess: done });
  const items = q.data?.items ?? [];
  const find = (ip: string | null, hostId: number | null) =>
    items.find((b) => (ip && b.client_ip === ip) || (hostId != null && b.host?.id === hostId));
  const askBlock = async (ip: string | null, hostId: number | null, name: string) => {
    if (await confirmDialog({ title: 'Block this PC', danger: true, confirmLabel: 'Block PC',
      message: `Every gateway call from ${name}${ip ? ` (${ip})` : ''} will be refused and counted under Refused, whatever key it sends. Other PCs are not affected. You can unblock it here, or wherever the PC is listed in Activity.` }))
      block.mutate({ client_ip: ip, host_id: hostId });
  };
  const askUnblock = async (b: BlockedPc) => {
    if (await confirmDialog({ title: 'Unblock PC', confirmLabel: 'Unblock',
      message: `${b.machine ?? b.client_ip ?? 'This PC'} can call the gateway again with a valid key.` })) unblock.mutate(b);
  };
  return { canEdit: !!q.data?.can_edit, items, isLoading: q.isLoading, error: q.error ?? block.error ?? unblock.error, find, askBlock, askUnblock,
    pending: block.isPending || unblock.isPending };
}

/** "Block this PC" / "Unblock" for one machine; nothing for the CAIVA server itself or users who cannot edit. */
export function BlockButton({ b, ip, hostId, name, small }: {
  b: ReturnType<typeof useBlocking>; ip: string | null; hostId: number | null; name: string; small?: boolean;
}) {
  if (!b.canEdit || (!ip && hostId == null) || (hostId == null && isLoopback(ip))) return null;
  const row = b.find(ip, hostId);
  const cls = `${small ? 'px-2 py-0.5 text-[11px]' : btn} inline-flex items-center gap-1 rounded-md border font-semibold ${focusRing}`;
  return row ? (
    <button type="button" className={cls} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} disabled={b.pending}
      onClick={(e) => { e.stopPropagation(); b.askUnblock(row); }} aria-label={`Unblock ${name}`} data-unblock-pc>
      Unblock
    </button>
  ) : (
    <button type="button" className={cls} style={{ borderColor: '#FECACA', color: T.danger, background: '#fff' }} disabled={b.pending}
      onClick={(e) => { e.stopPropagation(); b.askBlock(ip, hostId, name); }} aria-label={`Block ${name}`} data-block-pc>
      <Ban size={small ? 11 : 13} aria-hidden /> Block this PC
    </button>
  );
}
