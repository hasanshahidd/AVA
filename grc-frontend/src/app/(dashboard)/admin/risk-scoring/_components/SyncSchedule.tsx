'use client';

import { useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle } from 'lucide-react';
import { connectorsApi, type ConnectorRow } from '@/lib/api';
import { AUTO_SYNC_CHOICES, clockTime, intervalLabel } from '@/components/integrations/autoSync';
import { ConnectorLogo } from '@/components/integrations/ConnectorLogo';
import { telemetryApi } from '@/lib/interactive/telemetry';
import { useToast } from '@/components/ui/ToastProvider';
import { T } from '@/lib/interactive/tokens';
import { Box } from '../../ai-guardrails/_box';

/** Unsaved edits. `own` holds only the connections whose own interval was changed (null = follow the default). */
type Draft = { default: number; categories: Record<string, number | null>; own: Record<number, number | null> };

/** Types that never feed the score here: the bank's tickets live in CAIVA's own Help Desk, collab/transcribe put nothing on an asset. */
const NOT_SCORING = new Set(['ticketing', 'collab', 'transcribe']);
const SEL = 'h-7 rounded-md border bg-white px-1.5 text-[12.5px] disabled:bg-slate-50 disabled:text-slate-500';
const TH = 'border-b px-3 py-2 text-left text-[11.5px] font-medium text-slate-500';

const every = (m: number) => (m ? `Every ${intervalLabel(m)}` : 'Off');
const everyLc = (m: number) => (m ? `every ${intervalLabel(m)}` : 'off');

function ownOf(c: ConnectorRow, d: Draft): number | null {
  return c.id in d.own ? d.own[c.id] : (c.sync_interval_minutes ?? null);
}

/** The interval in force for one connection under the draft: own > type > all (same order as connectors/auto_sync.py resolve). */
function effective(c: ConnectorRow, d: Draft): number {
  return ownOf(c, d) ?? d.categories[c.category] ?? d.default;
}

/** The backend sends naive UTC timestamps (same parsing as clockTime). */
function toDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`);
  return isNaN(d.getTime()) ? null : d;
}
function span(ms: number): string {
  const m = Math.round(Math.abs(ms) / 60000);
  if (m < 1) return '';
  if (m < 60) return `${m} min`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h` : `${Math.round(h / 24)} d`;
}
function ago(iso: string | null | undefined): string {
  const d = toDate(iso);
  if (!d) return 'Never';
  const s = span(Date.now() - d.getTime());
  return s ? `${s} ago` : 'just now';
}
function until(iso: string | null | undefined): string {
  const d = toDate(iso);
  if (!d) return '—';
  const ms = d.getTime() - Date.now();
  if (ms <= 0) return 'due now';
  const s = span(ms);
  return s ? `in ${s}` : 'in under a minute';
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

  const { rows, types } = useMemo(() => {
    const scoring = new Map((cfgQ.data?.types ?? []).filter((t) => t.scores !== false && !NOT_SCORING.has(t.key)).map((t) => [t.key, t]));
    // only connections the scheduler syncs (effective_interval_minutes is null for categories it never syncs) that feed the score
    const list = (connsQ.data ?? [])
      .filter((c) => c.is_active && c.effective_interval_minutes != null && scoring.has(c.category))
      .sort((a, b) => a.connection_name.localeCompare(b.connection_name));
    return { rows: list, types: scoring };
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

  const actions = settings?.can_edit && edit ? (
    <span className="flex items-center gap-2 self-center">
      <button type="button" disabled={save.isPending} onClick={() => setEdit(null)}
        className="rounded-md border bg-white px-2.5 py-1 text-[12.5px] text-slate-600 hover:bg-slate-50 disabled:opacity-60" style={{ borderColor: T.border }}>
        Discard
      </button>
      <button type="button" disabled={save.isPending} onClick={() => save.mutate(edit)}
        className="rounded-md px-3 py-1 text-[12.5px] font-semibold text-white disabled:opacity-60" style={{ background: T.base }}>
        {save.isPending ? 'Saving…' : 'Save'}
      </button>
    </span>
  ) : undefined;

  const box = (body: ReactNode) => (
    <Box title="Sync schedule" sub="How often CAIVA syncs each connector that feeds risk scoring. You can still press Sync on a connector yourself." right={actions}>
      <div className="text-[13px]" style={{ color: T.ink2 }}>{body}</div>
    </Box>
  );

  if (settingsQ.isLoading || connsQ.isLoading || cfgQ.isLoading) return box(<p className="p-4" style={{ color: T.muted }}>Loading sync schedule…</p>);
  if (settingsQ.isError || connsQ.isError || cfgQ.isError || !draft || !saved || !settings) {
    return box(
      <p className="p-4" style={{ color: T.danger }}>
        Could not load the sync schedule.{' '}
        <button type="button" className="underline" onClick={() => { settingsQ.refetch(); connsQ.refetch(); cfgQ.refetch(); }}>Try again</button>
      </p>,
    );
  }

  const canEdit = settings.can_edit;
  // drop edits that put a value back, so Save/Discard only show while something really differs
  const set = (patch: Partial<Draft>) => {
    const next = { ...draft, ...patch };
    const own = Object.fromEntries(Object.entries(next.own).filter(([id, v]) => {
      const c = rows.find((r) => r.id === Number(id));
      return !c || v !== (c.sync_interval_minutes ?? null);
    }));
    const same = next.default === saved.default && JSON.stringify(next.categories) === JSON.stringify(saved.categories) && !Object.keys(own).length;
    setEdit(same ? null : { ...next, own });
  };

  return box(
    <>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b px-4 py-2.5" style={{ borderColor: T.border }}>
        <label className="flex items-center gap-2 font-semibold" style={{ color: T.text }}>
          Default:
          <select className={SEL} style={{ borderColor: T.border }} disabled={!canEdit} value={draft.default}
            onChange={(e) => set({ default: Number(e.target.value) })}>
            {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{every(m)}</option>)}
          </select>
        </label>
        <span className="text-[12.5px]" style={{ color: T.muted }}>
          used by every connector that has no interval of its own{!canEdit && ' · only Administrators can change these'}
        </span>
      </div>

      {rows.length === 0 ? (
        <div className="px-4 py-8 text-center">
          <p className="font-medium" style={{ color: T.text }}>No connectors feed risk scoring yet.</p>
          <p className="mt-1 text-[12.5px]" style={{ color: T.muted }}>
            Connect an EDR, vulnerability scanner or similar tool and it will show up here.{' '}
            <Link href="/admin/connectors" className="font-medium text-[#005B96] hover:underline">Go to Connectors</Link>
          </p>
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse [&_td]:!py-[5px] [&_th]:!py-[7px]">
            <thead className="bg-slate-50">
              <tr>
                <th className={TH} style={{ borderColor: T.border }}>Connector</th>
                <th className={`${TH} w-[260px]`} style={{ borderColor: T.border }}>Syncs every</th>
                <th className={`${TH} w-[150px]`} style={{ borderColor: T.border }}>Last sync</th>
                <th className={`${TH} w-[130px]`} style={{ borderColor: T.border }}>Next sync</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => {
                const type = types.get(c.category);
                const typeLabel = type?.label ?? c.category.replace(/_/g, ' ');
                return (
                  <Row key={c.id} conn={c} draft={draft} canEdit={canEdit} typeLabel={typeLabel} freshDays={type?.fresh_days}
                    onOwn={(v) => set({ own: { ...draft.own, [c.id]: v } })} />
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>,
  );
}

function Row({ conn, draft, canEdit, typeLabel, freshDays, onOwn }: {
  conn: ConnectorRow; draft: Draft; canEdit: boolean; typeLabel: string; freshDays?: number; onOwn: (v: number | null) => void;
}) {
  const eff = effective(conn, draft);
  const own = ownOf(conn, draft);
  const typeMin = draft.categories[conn.category];
  const unsaved = conn.id in draft.own || eff !== conn.effective_interval_minutes;
  const stale = freshDays != null && (eff === 0 || eff > freshDays * 24 * 60);
  const ok = conn.last_sync_status ? conn.last_sync_status === 'success' : null;
  const defaultLabel = typeMin != null ? `Default (${everyLc(typeMin)}, set for ${typeLabel})` : `Default (${everyLc(draft.default)})`;
  return (
    <tr className="border-b last:border-b-0" style={{ borderColor: T.line, background: unsaved ? '#FFFBEB' : undefined }}>
      <td className="px-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <ConnectorLogo provider={conn.provider} label={conn.provider_label} size={20} />
          <div className="min-w-0 leading-tight">
            <div className="truncate font-medium" style={{ color: T.text }} title={conn.provider_label}>{conn.connection_name}</div>
            <div className="truncate text-[11.5px]" style={{ color: T.muted }}>{typeLabel}</div>
          </div>
        </div>
      </td>
      <td className="px-3">
        <div className="flex items-center gap-1.5">
          <select aria-label={`Sync interval for ${conn.connection_name}`} className={`${SEL} w-[220px]`} style={{ borderColor: T.border }}
            disabled={!canEdit} value={own ?? ''} onChange={(e) => onOwn(e.target.value === '' ? null : Number(e.target.value))}>
            <option value="">{defaultLabel}</option>
            {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{every(m)}</option>)}
          </select>
          {stale && (
            <span title={`Syncs less often than its data stays current (${freshDays} days): its data can go stale and stop counting.`}>
              <AlertTriangle size={15} aria-hidden style={{ color: T.warning }} />
              <span className="sr-only">Data can go stale: syncs less often than every {freshDays} days.</span>
            </span>
          )}
        </div>
      </td>
      <td className="px-3 whitespace-nowrap" title={conn.last_sync_at ? clockTime(conn.last_sync_at) : undefined}>
        <span className="inline-flex items-center gap-1.5">
          {ok != null && (
            <span className="inline-block h-2 w-2 rounded-full" style={{ background: ok ? T.success : T.danger }}
              role="img" aria-label={ok ? 'Last sync succeeded' : `Last sync ${conn.last_sync_status}`} title={ok ? 'ok' : conn.last_sync_status ?? undefined} />
          )}
          {ago(conn.last_sync_at)}
        </span>
      </td>
      <td className="px-3 whitespace-nowrap" title={!unsaved && eff ? clockTime(conn.next_sync_at) : undefined}
        style={{ color: unsaved || !eff ? T.muted : undefined }}>
        {eff === 0 ? 'Off' : unsaved ? 'after Save' : until(conn.next_sync_at)}
      </td>
    </tr>
  );
}
