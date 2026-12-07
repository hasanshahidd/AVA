'use client';

// Criticality Assessments > AI systems (F16): one assessment per AI item (an AI tool on a host, Inventory > AI),
// through the shared submit -> business owner -> CISO flow. Backend: modules/ai_inventory/criticality.py.

import { useState, useMemo, useEffect } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { Plus, Sparkles, Layers } from 'lucide-react';
import { criticalityApi, type AiCritItem, type AiCritPick } from '@/lib/api';
import { AI_CRITERIA, BAND_LABELS, aiBand, aiTotal, type CriticalityBand } from '../_scoring';
import { ApprovalBar, StatusPill, type ApprovalCapableItem } from './ApprovalBar';
import { ActivityPanel } from './ActivityPanel';
import { CommentsPanel } from './CommentsPanel';
import { EvidencePanel } from './EvidencePanel';
import {
  BandBadge, ContactBlock, Drawer, DrawerTabBar, FieldLabel, FooterActions, ScoreField, Section, TextField,
  _editLocked, useCanCiso, useCurrentUserId, type DrawerTab,
} from './drawerKit';

// ─── AI systems panel (F16) ──────────────────────────────────────────────
// One assessment = one AI item (an AI tool on a host, Inventory > AI). The CISO sign-off writes the
// band onto that item, where it becomes the "assessment" factor of the host's AI risk.

export function AiPanel({
  pendingOpenId, pendingCreateItemId, onConsumeAction,
}: {
  pendingOpenId?: number | null;
  pendingCreateItemId?: string | null;
  onConsumeAction?: () => void;
}) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<Partial<AiCritItem> | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [createInitial, setCreateInitial] = useState<Partial<AiCritItem>>({});

  const listQ = useQuery<AiCritItem[]>({
    queryKey: ['criticality.ai.list'],
    queryFn: async () => (await criticalityApi.ai.list()).data,
  });

  useEffect(() => {
    if (pendingOpenId && (listQ.data ?? []).length > 0) {
      const item = (listQ.data ?? []).find((r) => r.id === pendingOpenId);
      if (item) {
        setEditing(item);
        onConsumeAction?.();
      }
    } else if (pendingCreateItemId) {
      setCreateInitial({ ai_item_id: pendingCreateItemId });
      setShowCreate(true);
      onConsumeAction?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingOpenId, pendingCreateItemId, listQ.data]);

  const done = () => {
    qc.invalidateQueries({ queryKey: ['criticality.ai.list'] });
    qc.invalidateQueries({ queryKey: ['criticality.ai.items'] });
  };
  const createM = useMutation({
    mutationFn: (data: Partial<AiCritItem>) => criticalityApi.ai.create(data),
    onSuccess: () => { done(); setShowCreate(false); setCreateInitial({}); },
  });
  const updateM = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<AiCritItem> }) => criticalityApi.ai.update(id, data),
    onSuccess: () => { done(); setEditing(null); },
  });
  const deleteM = useMutation({
    mutationFn: (id: number) => criticalityApi.ai.delete(id),
    onSuccess: done,
  });
  const saveErr = (createM.error || updateM.error) as { response?: { data?: { detail?: unknown } } } | null;

  const items = listQ.data ?? [];

  return (
    <section className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold text-slate-900">AI System Criticality Assessment</h2>
        <button
          type="button"
          onClick={() => setShowCreate(true)}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-[#0a0a0a] bg-primary-600 rounded-md hover:bg-primary-700"
        >
          <Plus className="h-3.5 w-3.5" />
          New AI assessment
        </button>
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
        <table className="min-w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-3 py-2">AI system</th>
              <th className="px-3 py-2">AI tool · Host</th>
              <th className="px-3 py-2">Business Owner</th>
              <th className="px-3 py-2">Status</th>
              <th className="px-3 py-2 text-right">Total</th>
              <th className="px-3 py-2">Criticality</th>
              <th className="px-3 py-2 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {listQ.isLoading ? (
              <tr><td colSpan={7} className="px-3 py-6 text-center text-xs text-slate-500">Loading…</td></tr>
            ) : listQ.isError ? (
              <tr><td colSpan={7} className="px-3 py-6 text-center text-xs text-rose-600">Couldn&apos;t load the AI assessments.</td></tr>
            ) : items.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-3 py-6 text-center text-xs text-slate-500">
                  No AI assessments yet. Click <em>New AI assessment</em> and pick an AI tool from Inventory &gt; AI.
                </td>
              </tr>
            ) : (
              items.map((r) => (
                <tr key={r.id} className="hover:bg-slate-50">
                  <td className="px-3 py-2 align-top">
                    <p className="text-sm font-medium text-slate-900">{r.name}</p>
                    {r.category_label && <p className="text-[11px] text-slate-500">{r.category_label}{r.provider ? ` · ${r.provider}` : ''}</p>}
                  </td>
                  <td className="px-3 py-2 align-top text-xs text-slate-700">
                    <Link href={`/assets?tab=ai&ai.pick=${encodeURIComponent(r.ai_item_id)}`} className="text-primary-700 hover:underline">
                      {r.ai_name || r.catalogue_key}
                    </Link>
                    <span className="text-slate-500"> · {r.host_name || `#${r.host_asset_id}`}</span>
                  </td>
                  <td className="px-3 py-2 align-top text-xs text-slate-700">
                    {r.business_owner_user_name || r.business_owner_name || <span className="text-slate-400">—</span>}
                  </td>
                  <td className="px-3 py-2 align-top"><StatusPill status={r.approval_status} /></td>
                  <td className="px-3 py-2 align-top text-right text-sm font-mono text-slate-900">
                    {r.total_score ?? <span className="text-slate-400">—</span>}
                  </td>
                  <td className="px-3 py-2 align-top"><BandBadge level={r.criticality_level || null} /></td>
                  <td className="px-3 py-2 align-top text-right whitespace-nowrap space-x-2">
                    <button type="button" onClick={() => setEditing(r)} className="text-xs text-primary-700 hover:underline">Edit</button>
                    <button
                      type="button"
                      onClick={() => {
                        if (confirm(`Delete "${r.name}"? This cannot be undone. An approved result is also taken off the AI item.`)) {
                          deleteM.mutate(r.id);
                        }
                      }}
                      className="text-xs text-rose-600 hover:underline"
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {(showCreate || editing) && (
        <AiDrawer
          initial={editing ?? createInitial}
          isEditing={!!editing}
          isPending={createM.isPending || updateM.isPending}
          error={saveErr ? String(saveErr.response?.data?.detail ?? 'Save failed.') : null}
          onClose={() => {
            setShowCreate(false);
            setEditing(null);
            setCreateInitial({});
            createM.reset();
            updateM.reset();
          }}
          onSubmit={(data) => {
            if (editing && editing.id) updateM.mutate({ id: editing.id, data });
            else createM.mutate(data);
          }}
        />
      )}
    </section>
  );
}

function AiItemPicker({ value, onPick }: { value: string | undefined; onPick: (p: AiCritPick | null) => void }) {
  const q = useQuery<AiCritPick[]>({
    queryKey: ['criticality.ai.items'],
    queryFn: async () => (await criticalityApi.ai.items()).data,
    staleTime: 60_000,
  });
  const rows = q.data ?? [];
  return (
    <select
      value={value ?? ''}
      onChange={(e) => onPick(rows.find((r) => r.id === e.target.value) ?? null)}
      className="block w-full text-sm rounded-md border border-slate-300 bg-white text-slate-900 px-2 py-1.5 focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
    >
      <option value="">{q.isLoading ? 'Loading AI tools…' : rows.length ? '— Pick an AI tool on a host —' : 'No AI tools found in Inventory > AI'}</option>
      {rows.map((r) => (
        <option key={r.id} value={r.id}>
          {r.name} · {r.host_name}{r.assessment ? ` (assessed: ${BAND_LABELS[r.assessment.level as CriticalityBand] ?? r.assessment.level})` : ''}
        </option>
      ))}
    </select>
  );
}

const AI_EDITABLE: Array<keyof AiCritItem> = [
  'name', 'description', 'date_of_assessment', 'comments', ...AI_CRITERIA.map((c) => c.field as keyof AiCritItem),
  'business_owner_user_id', 'business_owner_name', 'business_owner_designation', 'business_owner_phone', 'business_owner_email',
  'assessor_user_id', 'assessor_name', 'assessor_designation', 'assessor_phone', 'assessor_email',
];

function AiDrawer({
  initial, isEditing, isPending, error, onClose, onSubmit,
}: {
  initial: Partial<AiCritItem>;
  isEditing: boolean;
  isPending: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (data: Partial<AiCritItem>) => void;
}) {
  const [draft, setDraft] = useState<Partial<AiCritItem>>({ ...initial });
  const [tab, setTab] = useState<DrawerTab>('fields');
  const total = useMemo(() => aiTotal(draft as Record<string, number | null | undefined>), [draft]);
  const band = useMemo(() => aiBand(total), [total]);
  const currentUserId = useCurrentUserId();
  const canCiso = useCanCiso();

  const detailQ = useQuery({
    queryKey: ['criticality.ai.detail', initial.id],
    queryFn: async () => (await criticalityApi.ai.get(initial.id as number)).data,
    enabled: isEditing && !!initial.id,
  });
  const live: Partial<AiCritItem> = detailQ.data ?? initial;
  const editLocked = isEditing && _editLocked(live.approval_status);

  // only what the server's AIBase accepts; the AI item itself is fixed once created
  const payload = (): Partial<AiCritItem> => {
    const keys = [...AI_EDITABLE, ...(isEditing ? [] : ['ai_item_id' as const])];
    return Object.fromEntries(keys.filter((k) => k in draft).map((k) => [k, draft[k]])) as Partial<AiCritItem>;
  };

  return (
    <Drawer
      title={isEditing ? `Edit AI assessment: ${initial.name ?? `#${initial.id}`}` : 'New AI System Criticality Assessment'}
      onClose={onClose}
      onSubmit={() => onSubmit(payload())}
      isPending={isPending}
      saveDisabled={editLocked}
      saveHidden={isEditing && tab !== 'fields'}
      headerExtra={isEditing ? <StatusPill status={live.approval_status || 'draft'} /> : null}
      footerExtra={
        <div className="text-[11px] text-slate-600 flex items-center gap-3 flex-wrap">
          <span>Total: <span className="font-mono font-semibold text-slate-900">{total ?? '—'}</span></span>
          <BandBadge level={band} />
          {isEditing && initial.id && <FooterActions kind="ai" item={live as AiCritItem} />}
        </div>
      }
    >
      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">{error}</div>}
      {isEditing && initial.id && (
        <>
          <ApprovalBar kind="ai" item={live as ApprovalCapableItem} currentUserId={currentUserId} canCisoApprove={canCiso} />
          <DrawerTabBar tab={tab} onChange={setTab} commentCount={live.comment_count ?? 0} evidenceCount={live.evidence_count ?? 0} />
        </>
      )}

      {(!isEditing || tab === 'fields') && (
        <>
          {editLocked && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
              This assessment is currently <strong>{live.approval_status}</strong>. Return it to the assessor before editing.
            </div>
          )}
          <Section title="AI system" icon={Sparkles}>
            <div className="md:col-span-2">
              <FieldLabel hint={isEditing ? 'fixed once created' : 'required · from Inventory > AI'}>AI tool on a host</FieldLabel>
              {isEditing ? (
                <p className="text-sm text-slate-900">
                  <Link href={`/assets?tab=ai&ai.pick=${encodeURIComponent(live.ai_item_id || '')}`} className="text-primary-700 hover:underline">
                    {live.ai_name || live.catalogue_key}
                  </Link>
                  <span className="text-slate-500"> · {live.host_name}</span>
                </p>
              ) : (
                <AiItemPicker
                  value={draft.ai_item_id}
                  onPick={(p) => setDraft((d) => ({ ...d, ai_item_id: p?.id, name: d.name || (p ? `${p.name} on ${p.host_name}` : d.name) }))}
                />
              )}
            </div>
            <div className="md:col-span-2">
              <FieldLabel hint="required">Name</FieldLabel>
              <TextField value={draft.name} onChange={(v) => setDraft({ ...draft, name: v })} />
            </div>
            <div className="md:col-span-2">
              <FieldLabel>What it is used for</FieldLabel>
              <textarea
                rows={2}
                value={draft.description ?? ''}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                className="block w-full text-sm rounded-md border border-slate-300 bg-white text-slate-900 px-2 py-1.5 focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
              />
            </div>
            <div>
              <FieldLabel>Date of Assessment</FieldLabel>
              <TextField type="date" value={draft.date_of_assessment as string | undefined} onChange={(v) => setDraft({ ...draft, date_of_assessment: v || null })} />
            </div>
          </Section>

          <ContactBlock<Partial<AiCritItem>>
            draft={draft} setDraft={setDraft}
            roleLabel="Business Owner"
            userIdKey="business_owner_user_id" nameKey="business_owner_name" designationKey="business_owner_designation"
            phoneKey="business_owner_phone" emailKey="business_owner_email"
          />
          <ContactBlock<Partial<AiCritItem>>
            draft={draft} setDraft={setDraft}
            roleLabel="Assessor"
            userIdKey="assessor_user_id" nameKey="assessor_name" designationKey="assessor_designation"
            phoneKey="assessor_phone" emailKey="assessor_email"
          />

          <Section title="Scoring criteria (all five needed for a total)" icon={Sparkles}>
            {AI_CRITERIA.map((c) => (
              <ScoreField
                key={c.field}
                criterion={c}
                value={(draft as Record<string, number | null | undefined>)[c.field]}
                onChange={(v) => setDraft({ ...draft, [c.field]: v })}
              />
            ))}
          </Section>

          <Section title="Comments" icon={Layers}>
            <div className="md:col-span-2">
              <textarea
                rows={3}
                value={draft.comments ?? ''}
                onChange={(e) => setDraft({ ...draft, comments: e.target.value })}
                placeholder="Additional comments or justification for scores…"
                className="block w-full text-sm rounded-md border border-slate-300 bg-white text-slate-900 px-2 py-1.5 focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
              />
            </div>
          </Section>
        </>
      )}

      {isEditing && initial.id && tab === 'comments' && <CommentsPanel kind="ai" itemId={initial.id as number} />}
      {isEditing && initial.id && tab === 'evidence' && <EvidencePanel kind="ai" itemId={initial.id as number} />}
      {isEditing && initial.id && tab === 'activity' && <ActivityPanel kind="ai" itemId={initial.id as number} />}
    </Drawer>
  );
}
