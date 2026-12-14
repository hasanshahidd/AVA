'use client';

import { useMemo, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { connectorsApi, type ConnectorRow } from '@/lib/api';
import { AUTO_SYNC_CHOICES, clockTime, intervalLabel } from '@/components/integrations/autoSync';
import { ConnectorLogo } from '@/components/integrations/ConnectorLogo';
import { telemetryApi } from '@/lib/interactive/telemetry';
import { useToast } from '@/components/ui/ToastProvider';
import { T } from '@/lib/interactive/tokens';
import { Box } from '../../ai-guardrails/_box';

/** Unsaved edits. `own` holds only the connections whose own interval was changed (null = follow its type). */
type Draft = { default: number; categories: Record<string, number | null>; own: Record<number, number | null> };
type Source = 'own' | 'type' | 'all';

const every = (m: number) => (m ? `Every ${intervalLabel(m)}` : 'Off');
const SOURCE_TEXT: Record<Source, string> = { own: 'own setting', type: 'from its type', all: 'from all connectors' };
const SEL = 'rounded-md border bg-white px-1.5 py-0.5 text-[12px] disabled:bg-slate-50 disabled:text-slate-500';

function ownOf(c: ConnectorRow, d: Draft): number | null {
  return c.id in d.own ? d.own[c.id] : (c.sync_interval_minutes ?? null);
}

/** The interval in force for one connection under the draft: own > type > all (same order as connectors/auto_sync.py resolve). */
function effective(c: ConnectorRow, d: Draft): { minutes: number; source: Source } {
  const own = ownOf(c, d);
  if (own != null) return { minutes: own, source: 'own' };
  const cat = d.categories[c.category];
  if (cat != null) return { minutes: cat, source: 'type' };
  return { minutes: d.default, source: 'all' };
}

export default function SyncSchedule() {
  const qc = useQueryClient();
  const { toast } = useToast();
  // Same query keys as the Connectors page and the risk-scoring page, so the cache (and the one source of truth) is shared.
  const settingsQ = useQuery({ queryKey: ['connectors', 'auto-sync'], queryFn: async () => (await connectorsApi.getAutoSync()).data });
  const connsQ = useQuery({ queryKey: ['connectors', 'list'], queryFn: async () => (await connectorsApi.list()).data.items });
  const cfgQ = useQuery({ queryKey: ['risk-telemetry.config'], queryFn: telemetryApi.config });
  const [edit, setEdit] = useState<Draft | null>(null);

  const settings = settingsQ.data;
  const saved: Draft | null = settings ? { default: settings.default, categories: settings.categories, own: {} } : null;
  const draft = edit ?? saved;

  const types = useMemo(() => {
    const byKey = new Map((cfgQ.data?.types ?? []).map((t) => [t.key, t]));
    // only connections the scheduler syncs (effective_interval_minutes is null for categories it never syncs)
    const conns = (connsQ.data ?? []).filter((c) => c.is_active && c.effective_interval_minutes != null);
    const groups = new Map<string, ConnectorRow[]>();
    for (const c of conns) groups.set(c.category, [...(groups.get(c.category) ?? []), c]);
    return Array.from(groups, ([key, rows]) => ({
      key, rows,
      label: byKey.get(key)?.label ?? key.replace(/_/g, ' ').replace(/^./, (s) => s.toUpperCase()),
      freshDays: byKey.get(key)?.fresh_days,
    })).sort((a, b) => a.label.localeCompare(b.label));
  }, [connsQ.data, cfgQ.data]);

  const save = useMutation({
    mutationFn: async (d: Draft) => {
      if (!saved) return;
      const timersChanged = d.default !== saved.default || JSON.stringify(d.categories) !== JSON.stringify(saved.categories);
      if (timersChanged) await connectorsApi.putAutoSync({ default: d.default, categories: d.categories });
      // a connection's own interval is not part of the PUT: it is saved on the connection (same call the Connectors page uses)
      for (const [id, minutes] of Object.entries(d.own)) await connectorsApi.update(Number(id), { sync_interval_minutes: minutes });
    },
    onSuccess: () => {
      setEdit(null);
      toast({ title: 'Sync schedule saved', message: 'Each connector follows its new interval from the next minute.', type: 'success' });
    },
    onError: (e: any) => toast({ title: 'Sync schedule not saved', message: e?.response?.data?.detail || e?.message || 'Request failed', type: 'error' }),
    // after a partial save (timers stored, one connection failed) the screen must still show what was stored
    onSettled: () => qc.invalidateQueries({ queryKey: ['connectors'] }),
  });

  const saveBtn = settings?.can_edit && edit ? (
    <span className="flex items-center gap-2">
      <button type="button" className="text-[12px] text-slate-500 hover:text-slate-700" disabled={save.isPending} onClick={() => setEdit(null)}>Cancel</button>
      <button type="button" disabled={save.isPending} onClick={() => save.mutate(edit)}
        className="rounded-md px-2.5 py-1 text-[12px] font-semibold text-white disabled:opacity-60" style={{ background: T.base }}>
        {save.isPending ? 'Saving…' : 'Save'}
      </button>
    </span>
  ) : undefined;

  const box = (body: ReactNode) => (
    <Box title="Sync schedule" sub="CAIVA syncs each connector on its own at this interval. You can still press Sync on a connector yourself." right={saveBtn}>
      <div className="p-3 text-[12px]" style={{ color: T.ink2 }}>{body}</div>
    </Box>
  );

  if (settingsQ.isLoading || connsQ.isLoading) return box(<p style={{ color: T.muted }}>Loading sync schedule…</p>);
  if (settingsQ.isError || connsQ.isError || !draft || !settings) {
    return box(
      <p style={{ color: T.danger }}>
        Could not load the sync schedule.{' '}
        <button type="button" className="underline" onClick={() => { settingsQ.refetch(); connsQ.refetch(); }}>Try again</button>
      </p>,
    );
  }

  const canEdit = settings.can_edit;
  const set = (patch: Partial<Draft>) => setEdit({ ...draft, ...patch });

  return box(
    <div className="space-y-3">
      <label className="flex flex-wrap items-center gap-2 font-semibold" style={{ color: T.text }}>
        All connectors
        <select className={SEL} style={{ borderColor: T.border }} disabled={!canEdit} value={draft.default}
          onChange={(e) => set({ default: Number(e.target.value) })}>
          {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{every(m)}</option>)}
        </select>
        {!canEdit && <span className="font-normal" style={{ color: T.muted }}>Only Administrators can change these.</span>}
      </label>
      {cfgQ.isError && <p style={{ color: T.muted }}>Data-freshness windows could not be loaded, so stale-data notes are not shown.</p>}

      {types.length === 0 && <p style={{ color: T.muted }}>No connected connectors are synced on a schedule yet.</p>}
      {types.map((t) => {
        const catVal = draft.categories[t.key] ?? null;
        return (
          <div key={t.key} className="rounded-lg border" style={{ borderColor: T.border }}>
            <label className="flex flex-wrap items-center gap-2 border-b px-2.5 py-1.5 font-semibold" style={{ background: T.subtle, borderColor: T.border, color: T.text }}>
              {t.label}
              <select className={SEL} style={{ borderColor: T.border }} disabled={!canEdit} value={catVal ?? ''}
                onChange={(e) => set({ categories: { ...draft.categories, [t.key]: e.target.value === '' ? null : Number(e.target.value) } })}>
                <option value="">Same as all ({every(draft.default)})</option>
                {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{every(m)}</option>)}
              </select>
              {t.freshDays != null && <span className="font-normal" style={{ color: T.muted }}>Data stays current for {t.freshDays} days</span>}
            </label>
            <ul>
              {t.rows.map((c) => (
                <ConnRow key={c.id} conn={c} draft={draft} canEdit={canEdit} freshDays={t.freshDays}
                  typeMinutes={catVal ?? draft.default}
                  onOwn={(v) => set({ own: { ...draft.own, [c.id]: v } })} />
              ))}
            </ul>
          </div>
        );
      })}
    </div>,
  );
}

function ConnRow({ conn, draft, canEdit, freshDays, typeMinutes, onOwn }: {
  conn: ConnectorRow; draft: Draft; canEdit: boolean; freshDays?: number; typeMinutes: number; onOwn: (v: number | null) => void;
}) {
  const eff = effective(conn, draft);
  const own = ownOf(conn, draft);
  const changed = eff.minutes !== conn.effective_interval_minutes;
  const stale = freshDays != null && (eff.minutes === 0 || eff.minutes > freshDays * 24 * 60);
  const ok = conn.last_sync_status ? conn.last_sync_status === 'success' : null;
  return (
    <li className="border-b px-2.5 py-1.5 last:border-b-0" style={{ borderColor: T.line }}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="flex min-w-[180px] flex-1 items-center gap-2">
          <ConnectorLogo provider={conn.provider} label={conn.provider_label} size={22} />
          <span className="truncate font-medium" style={{ color: T.text }} title={conn.provider_label}>{conn.connection_name}</span>
        </span>
        <select aria-label={`Sync interval for ${conn.connection_name}`} className={SEL} style={{ borderColor: T.border }}
          disabled={!canEdit} value={own ?? ''} onChange={(e) => onOwn(e.target.value === '' ? null : Number(e.target.value))}>
          <option value="">Same as its type ({every(typeMinutes)})</option>
          {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{every(m)}</option>)}
        </select>
        <span className="w-[120px]" style={{ color: T.muted }}>{SOURCE_TEXT[eff.source]}</span>
        <span className="w-[150px]">
          Last: {conn.last_sync_at ? clockTime(conn.last_sync_at) : 'never'}
          {ok != null && <span className="ml-1 font-semibold" style={{ color: ok ? T.success : T.danger }}>{ok ? 'ok' : conn.last_sync_status}</span>}
        </span>
        <span className="w-[120px]">
          Next: {eff.minutes === 0 ? 'off' : changed ? 'after Save' : clockTime(conn.next_sync_at)}
        </span>
      </div>
      {stale && (
        <p className="mt-1 text-[11.5px]" style={{ color: T.warning }}>
          Syncs less often than its data stays current ({freshDays} days): its data can go stale and stop counting.
        </p>
      )}
    </li>
  );
}
