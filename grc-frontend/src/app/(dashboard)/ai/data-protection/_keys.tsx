'use client';

/** Extension keys (GET/POST /data-protection/browser/keys, POST …/{id}/revoke): each PC's extension sends one to fetch
 *  the rules and report what it did. A new key is shown once with Copy; revoking asks first. */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, Plus } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { DENSE } from '../../admin/ai-guardrails/_box';
import { Empty, Failed, Loading, StatusChip, TD, TH, btn, input, primary, when } from '@/components/ai/ui';
import { useToast } from '@/components/ui/ToastProvider';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, createKey, errText, getKeys, revokeKey, type BrowserKey, type IssuedKey } from './_api';
import { Box, CopyButton } from './_parts';

/** The key list and the page (it counts the active keys). */
const refresh = (qc: ReturnType<typeof useQueryClient>) => { qc.invalidateQueries({ queryKey: QK.keys }); qc.invalidateQueries({ queryKey: QK.main }); };

function NewKey({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState('');
  const [issued, setIssued] = useState<IssuedKey | null>(null);
  const make = useMutation({
    mutationFn: () => createKey(name.trim()),
    onSuccess: (k) => { setIssued(k); refresh(qc); },
  });
  if (issued) {
    return (
      <div className="flex flex-col gap-2 border-b px-4 py-3" style={{ borderColor: T.line, background: '#FFFDF5' }} data-dp-new-key>
        <p className="m-0 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }} role="status">
          Copy this key now. It is shown only once: CAIVA keeps only a fingerprint of it.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <code className="min-w-0 flex-1 select-all break-all rounded-md border px-3 py-2 font-mono text-[12.5px]" style={{ borderColor: T.border, background: T.soft }}>{issued.key}</code>
          <CopyButton text={issued.key} what="the key" />
        </div>
        <p className="m-0 text-[12px]" style={{ color: T.muted }}>Put it in the policy below (the &quot;key&quot; line), or paste it in the extension&apos;s options on a test PC.</p>
        <div className="flex justify-end"><button type="button" className={primary} style={{ background: T.base }} onClick={onDone}>Done</button></div>
      </div>
    );
  }
  return (
    <form className="flex flex-wrap items-end gap-2 border-b px-4 py-3" style={{ borderColor: T.line }}
      onSubmit={(e) => { e.preventDefault(); if (name.trim()) make.mutate(); }}>
      <label className="flex min-w-[220px] flex-1 flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} autoFocus placeholder="e.g. Head office PCs"
          className={`${input} ${focusRing}`} style={{ borderColor: T.border }} />
      </label>
      <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={onDone} disabled={make.isPending}>Cancel</button>
      <button type="submit" className={primary} style={{ background: T.base }} disabled={!name.trim() || make.isPending}>{make.isPending ? 'Creating…' : 'Create key'}</button>
      {make.isError && <div className="w-full"><Failed message={errText(make.error, 'create')} /></div>}
    </form>
  );
}

export function KeysBox() {
  const qc = useQueryClient();
  const { toast } = useToast();
  const q = useQuery({ queryKey: QK.keys, queryFn: getKeys });
  const [adding, setAdding] = useState(false);
  const revoke = useMutation({
    mutationFn: (k: BrowserKey) => revokeKey(k.id),
    onSuccess: (_, k) => { refresh(qc); toast({ title: `Key "${k.name}" revoked`, type: 'success' }); },
    onError: (e) => toast({ title: 'Not revoked', message: errText(e, 'revoke'), type: 'error' }),
  });
  const ask = async (k: BrowserKey) => {
    if (await confirmDialog({ title: 'Revoke key', danger: true, confirmLabel: 'Revoke',
      message: `Revoke "${k.name}" (${k.prefix}…${k.last4 ?? ''})? PCs using it stop getting the rules and reporting at once. This cannot be undone.` })) revoke.mutate(k);
  };
  const canEdit = !!q.data?.can_edit;
  const keys = q.data?.keys ?? [];
  return (
    <Box title="Keys" sub="The extension on each PC uses a key to get your rules and report what it did. One key can serve many PCs."
      right={canEdit && !adding ? (
        <button type="button" className={primary} style={{ background: T.base }} onClick={() => setAdding(true)}><Plus size={14} aria-hidden /> New key</button>
      ) : undefined}>
      {adding && <NewKey onDone={() => setAdding(false)} />}
      {q.isLoading ? <Loading what="the keys" /> : q.isError ? <Failed message={errText(q.error, 'load')} onRetry={() => q.refetch()} /> : !keys.length ? (
        !adding && (
          <Empty title="No keys yet" action={canEdit ? <button type="button" className={primary} style={{ background: T.base }} onClick={() => setAdding(true)}><KeyRound size={14} aria-hidden /> Create the first key</button> : undefined}>
            Create a key, then put it in the extension&apos;s policy (Set up, below). Without one the extension does nothing.
          </Empty>
        )
      ) : (
        <div className="overflow-x-auto">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH} scope="col">Name</th><th className={TH} scope="col">Key</th><th className={TH} scope="col">Status</th>
              <th className={TH} scope="col">Created</th><th className={TH} scope="col">Last used</th>{canEdit && <th className={TH}><span className="sr-only">Actions</span></th>}</tr></thead>
            <tbody>{keys.map((k) => (
              <tr key={k.id} className="border-t" style={{ borderColor: T.line }} data-dp-key={k.id}>
                <td className={`${TD} font-semibold`}>{k.name}</td>
                <td className={TD}><code className="font-mono text-[11.5px]">{k.prefix}…{k.last4 ?? ''}</code></td>
                <td className={TD}><StatusChip status={k.state === 'revoked' ? 'revoked' : 'active'} /></td>
                <td className={`${TD} whitespace-nowrap`}>{when(k.created_at)}</td>
                <td className={`${TD} whitespace-nowrap`}>{k.last_used_at ? when(k.last_used_at) : <span style={{ color: T.faint }}>Never</span>}</td>
                {canEdit && <td className={`${TD} text-right`}>{k.state !== 'revoked' && (
                  <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger, background: '#fff' }} disabled={revoke.isPending}
                    onClick={() => ask(k)} aria-label={`Revoke ${k.name}`}>Revoke</button>)}</td>}
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </Box>
  );
}
