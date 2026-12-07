'use client';

// Shared pieces of the Criticality Assessments page (page.tsx) and its AI systems tab (AiCriticalityTab.tsx):
// the drawer chrome, its tab bar and footer actions, the labelled form fields, the user picker and the current
// user's permissions. Moved out of page.tsx unchanged (a Next.js page file may not export them).

import { useCallback, useEffect } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import {
  Save, X, FileText, Loader2, UserCheck, MessageSquare, Paperclip, Activity,
  Download, ShieldCheck, ExternalLink,
} from 'lucide-react';
import apiClient, {
  criticalityApi,
  type IscaItem,
  type IacaItem,
  type AiCritItem,
  type CriticalityUserOption,
} from '@/lib/api';
import { BAND_LABELS, BAND_BADGE, type ScoringCriterion, type CriticalityBand } from '../_scoring';
import { useToast } from '@/components/ui/ToastProvider';

export type Kind = 'isca' | 'iaca' | 'ai';

// ── Drawer tab discriminator (only used when editing an existing item) ──
export type DrawerTab = 'fields' | 'comments' | 'evidence' | 'activity';

// /auth/me shape — kept local so we don't drag a heavy hook into here.
type CurrentUser = {
  id: number | null;
  is_admin: boolean;
  permissions: string[];
};

function useCurrentUser() {
  return useQuery<CurrentUser>({
    queryKey: ['current-user-criticality'],
    queryFn: async () => {
      const r = await apiClient.get('/auth/me');
      const u = r.data?.user ?? {};
      return {
        id: u.id ?? null,
        is_admin: !!u.is_admin,
        permissions: Array.isArray(u.permissions) ? u.permissions : [],
      };
    },
    staleTime: 60_000,
  });
}

function hasPermission(user: CurrentUser | undefined, perm: string): boolean {
  if (!user) return false;
  if (user.is_admin) return true;
  if (user.permissions.includes('*:*:*')) return true;
  if (user.permissions.includes(perm)) return true;
  // Wildcard match — e.g. assets:criticality_assessments:* covers _approve_ciso.
  const parts = perm.split(':');
  if (parts.length === 3) {
    if (user.permissions.includes(`${parts[0]}:${parts[1]}:*`)) return true;
    if (user.permissions.includes(`${parts[0]}:*:*`)) return true;
  }
  return false;
}

// ─── Shared bits ─────────────────────────────────────────────────────────

export function BandBadge({ level }: { level: CriticalityBand | null | undefined }) {
  if (!level) {
    return (
      <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium border bg-slate-50 text-slate-500 border-slate-200">
        Not scored
      </span>
    );
  }
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold border ${BAND_BADGE[level]}`}>
      {BAND_LABELS[level]}
    </span>
  );
}


function useUsers() {
  return useQuery<CriticalityUserOption[]>({
    queryKey: ['criticality.users'],
    queryFn: async () => (await criticalityApi.listUsers()).data,
    staleTime: 5 * 60_000,
  });
}

function UserPicker({
  value,
  onChange,
  onPick,
  placeholder = '— Unassigned —',
}: {
  value: number | null | undefined;
  onChange: (id: number | null) => void;
  /** Fired with the picked user so the parent can auto-fill contact fields. */
  onPick?: (user: CriticalityUserOption | null) => void;
  placeholder?: string;
}) {
  const usersQ = useUsers();
  const users = usersQ.data ?? [];
  return (
    <select
      value={value == null ? '' : String(value)}
      onChange={(e) => {
        const next = e.target.value === '' ? null : Number(e.target.value);
        onChange(next);
        onPick?.(next == null ? null : users.find((u) => u.id === next) ?? null);
      }}
      className="block w-full text-sm rounded-md border border-slate-300 bg-white text-slate-900 px-2 py-1.5 focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
    >
      <option value="">{placeholder}</option>
      {users.map((u) => (
        <option key={u.id} value={u.id}>
          {u.display_name}
          {u.email ? ` (${u.email})` : ''}
        </option>
      ))}
    </select>
  );
}

// ─── Tiny labelled-field helpers used by both drawers ────────────────────

export function FieldLabel({ children, hint }: { children: React.ReactNode; hint?: string }) {
  return (
    <label className="block text-[11px] font-medium text-slate-700 mb-1">
      {children}
      {hint && <span className="ml-1 text-[10px] text-slate-400 font-normal">{hint}</span>}
    </label>
  );
}

export function TextField({
  value, onChange, placeholder, type = 'text',
}: {
  value: string | number | null | undefined;
  onChange: (v: string) => void;
  placeholder?: string;
  type?: string;
}) {
  return (
    <input
      type={type}
      value={value == null ? '' : String(value)}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      className="block w-full text-sm rounded-md border border-slate-300 bg-white text-slate-900 px-2 py-1.5 focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
    />
  );
}

export function ScoreField({
  criterion, value, onChange,
}: {
  criterion: ScoringCriterion;
  value: number | null | undefined;
  onChange: (v: number | null) => void;
}) {
  return (
    <div>
      <FieldLabel hint={criterion.weight ? `weight ${criterion.weight}%` : undefined}>
        {criterion.label}
      </FieldLabel>
      <select
        value={value == null ? '' : String(value)}
        onChange={(e) =>
          onChange(e.target.value === '' ? null : Number(e.target.value))
        }
        className="block w-full text-sm rounded-md border border-slate-300 bg-white text-slate-900 px-2 py-1.5 focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
      >
        <option value="">—</option>
        {criterion.options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
      {criterion.description && (
        <p className="mt-0.5 text-[10px] text-slate-500">{criterion.description}</p>
      )}
    </div>
  );
}

export function Section({ title, icon: Icon, children }: { title: string; icon: typeof FileText; children: React.ReactNode }) {
  return (
    <fieldset className="border border-slate-200 rounded-lg p-4">
      <legend className="px-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500 inline-flex items-center gap-1.5">
        <Icon className="h-3.5 w-3.5" />
        {title}
      </legend>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">{children}</div>
    </fieldset>
  );
}

// Generic contact-block builder used 3x in each drawer.
export function ContactBlock<T extends Record<string, unknown>>({
  draft, setDraft, roleLabel, userIdKey, nameKey, designationKey, phoneKey, emailKey,
}: {
  draft: T;
  setDraft: (next: T) => void;
  roleLabel: string;
  userIdKey: keyof T;
  nameKey: keyof T;
  designationKey: keyof T;
  phoneKey: keyof T;
  emailKey: keyof T;
}) {
  const fillFromUser = useCallback(
    (user: CriticalityUserOption | null) => {
      const next = { ...draft } as Record<string, unknown>;
      next[userIdKey as string] = user?.id ?? null;
      if (user) {
        // Auto-populate when picking — but only into empty fields so we
        // don't overwrite user-entered overrides.
        if (!draft[nameKey]) next[nameKey as string] = user.display_name;
        if (!draft[designationKey] && user.designation) next[designationKey as string] = user.designation;
        if (!draft[emailKey] && user.email) next[emailKey as string] = user.email;
      }
      setDraft(next as T);
    },
    [draft, setDraft, userIdKey, nameKey, designationKey, emailKey],
  );

  return (
    <Section title={roleLabel} icon={UserCheck}>
      <div className="md:col-span-2">
        <FieldLabel hint="select from system users">{roleLabel}</FieldLabel>
        <UserPicker
          value={draft[userIdKey] as number | null | undefined}
          onChange={(id) => setDraft({ ...draft, [userIdKey]: id } as T)}
          onPick={fillFromUser}
        />
      </div>
      <div>
        <FieldLabel>Name</FieldLabel>
        <TextField
          value={draft[nameKey] as string | undefined}
          onChange={(v) => setDraft({ ...draft, [nameKey]: v } as T)}
        />
      </div>
      <div>
        <FieldLabel>Designation</FieldLabel>
        <TextField
          value={draft[designationKey] as string | undefined}
          onChange={(v) => setDraft({ ...draft, [designationKey]: v } as T)}
        />
      </div>
      <div>
        <FieldLabel>Contact (Ext / Cell)</FieldLabel>
        <TextField
          value={draft[phoneKey] as string | undefined}
          onChange={(v) => setDraft({ ...draft, [phoneKey]: v } as T)}
        />
      </div>
      <div>
        <FieldLabel>Email</FieldLabel>
        <TextField
          type="email"
          value={draft[emailKey] as string | undefined}
          onChange={(v) => setDraft({ ...draft, [emailKey]: v } as T)}
        />
      </div>
    </Section>
  );
}

// ─── Drawer-shared helpers used by both kinds ────────────────────────────

const _APPROVAL_LOCKED = new Set([
  'submitted', 'business_owner_review', 'ciso_review', 'approved',
]);
export function _editLocked(status: string | null | undefined): boolean {
  return _APPROVAL_LOCKED.has(status || 'draft');
}

export function useCurrentUserId(): number | null {
  const q = useCurrentUser();
  return q.data?.id ?? null;
}

export function useCanCiso(): boolean {
  const q = useCurrentUser();
  return hasPermission(q.data, 'assets:criticality_assessments:approve_ciso');
}

export function DrawerTabBar({
  tab, onChange, commentCount, evidenceCount,
}: {
  tab: DrawerTab;
  onChange: (t: DrawerTab) => void;
  commentCount: number;
  evidenceCount: number;
}) {
  const tabs: Array<{ key: DrawerTab; label: string; icon: typeof FileText; count?: number }> = [
    { key: 'fields',   label: 'Fields',   icon: FileText },
    { key: 'comments', label: 'Comments', icon: MessageSquare, count: commentCount },
    { key: 'evidence', label: 'Evidence', icon: Paperclip,    count: evidenceCount },
    { key: 'activity', label: 'Audit Log', icon: Activity },
  ];
  return (
    <div className="border-b border-slate-200 -mx-5 px-5">
      <nav className="flex gap-1 -mb-px">
        {tabs.map(({ key, label, icon: Icon, count }) => {
          const active = tab === key;
          return (
            <button
              key={key}
              type="button"
              onClick={() => onChange(key)}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors ${
                active
                  ? 'border-primary-600 text-primary-700'
                  : 'border-transparent text-slate-500 hover:text-slate-800'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
              {typeof count === 'number' && count > 0 && (
                <span className="ml-0.5 inline-flex items-center justify-center min-w-[16px] h-4 px-1 rounded-full bg-slate-200 text-[9px] font-semibold text-slate-700">
                  {count}
                </span>
              )}
            </button>
          );
        })}
      </nav>
    </div>
  );
}

export function FooterActions({
  kind, item,
}: {
  kind: Kind;
  item: IscaItem | IacaItem | AiCritItem;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const status = item.approval_status || 'draft';
  const band = item.criticality_level;
  // AI systems have no Risk Register link or bank print template: their result goes onto the AI item
  const isAi = kind === 'ai';
  const linkedRiskId = 'linked_risk_id' in item ? item.linked_risk_id : null;
  const canPromote = status === 'approved'
    && (band === 'mission_critical' || band === 'high')
    && !linkedRiskId;
  const canFollowUp = status === 'approved'
    && (band === 'mission_critical' || band === 'high');

  const promoteM = useMutation({
    mutationFn: () => criticalityApi.promote.toRisk(kind, item.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['criticality.isca.list'] });
      qc.invalidateQueries({ queryKey: ['criticality.iaca.list'] });
      qc.invalidateQueries({ queryKey: ['criticality.isca.detail', item.id] });
      qc.invalidateQueries({ queryKey: ['criticality.iaca.detail', item.id] });
      qc.invalidateQueries({ queryKey: ['criticality.activity', kind, item.id] });
    },
  });

  const followUpM = useMutation({
    mutationFn: () => criticalityApi.followUpTask(kind, item.id),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ['criticality.activity', kind, item.id] });
      if (r?.data?.task_id) {
        toast({ title: 'Follow-up task created', message: `Task #${r.data.task_id} created.`, type: 'success' });
      }
    },
  });

  const exportUrl = criticalityApi.exportXlsxUrl(kind, item.id);
  const handleExport = async () => {
    try {
      const r = await apiClient.get(exportUrl, { responseType: 'blob' });
      const url = URL.createObjectURL(r.data as Blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${item.name || `${kind}-${item.id}`}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      toast({ title: 'Export failed', message: 'Could not download the .xlsx export.', type: 'error' });
    }
  };

  return (
    <span className="inline-flex items-center gap-1.5">
      {isAi ? null : linkedRiskId ? (
        <Link
          href={`/erm/risks/${linkedRiskId}`}
          className="inline-flex items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 hover:bg-emerald-100"
        >
          <ShieldCheck className="h-3 w-3" />
          → Risk #{linkedRiskId}
        </Link>
      ) : (
        <button
          type="button"
          disabled={!canPromote || promoteM.isPending}
          title={canPromote ? 'Promote to Risk Register' : 'Approve & high/mission_critical needed'}
          onClick={() => promoteM.mutate()}
          className="inline-flex items-center gap-1 rounded-md border border-primary-200 bg-primary-50 px-2 py-0.5 text-[11px] font-medium text-primary-700 hover:bg-primary-100 disabled:opacity-40 disabled:cursor-not-allowed"
        >
          <ShieldCheck className="h-3 w-3" />
          Promote to Risk
        </button>
      )}
      <button
        type="button"
        disabled={!canFollowUp || followUpM.isPending}
        title={canFollowUp ? 'Create a Critical Task' : 'Approve & high/mission_critical needed'}
        onClick={() => followUpM.mutate()}
        className="inline-flex items-center gap-1 rounded-md border border-primary-200 bg-primary-50 px-2 py-0.5 text-[11px] font-medium text-primary-700 hover:bg-primary-100 disabled:opacity-40 disabled:cursor-not-allowed"
      >
        <ExternalLink className="h-3 w-3" />
        Follow-up task
      </button>
      <button
        type="button"
        onClick={handleExport}
        className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
        title="Download the bank template populated with this data"
      >
        <Download className="h-3 w-3" />
        Export .xlsx
      </button>
      {!isAi && <Link
        href={`/assets/criticality-assessments/${kind}/${item.id}/print`}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
        title="Print-ready view for PDF export"
      >
        <FileText className="h-3 w-3" />
        Print / PDF
      </Link>}
    </span>
  );
}

// ─── Generic drawer chrome ───────────────────────────────────────────────

export function Drawer({
  title, children, onClose, onSubmit, isPending, footerExtra,
  saveDisabled = false, saveHidden = false, headerExtra,
}: {
  title: string;
  children: React.ReactNode;
  onClose: () => void;
  onSubmit: () => void;
  isPending: boolean;
  footerExtra?: React.ReactNode;
  /** Disable Save (e.g. when the assessment is locked mid-review). */
  saveDisabled?: boolean;
  /** Hide Save entirely (e.g. when the drawer is on a non-fields tab). */
  saveHidden?: boolean;
  /** Element rendered next to the title — used for the StatusPill. */
  headerExtra?: React.ReactNode;
}) {
  // Right-side slide-out panel — mirrors the AssetModal at /assets and the
  // existing GovernanceDocument right-slide pattern. Esc closes; the
  // header/body/footer split is identical so the operator's muscle memory
  // carries over from one form to the next.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <>
      {/* Light backdrop — purely visual cue; clicking it doesn't dismiss
          because mid-edit data loss is more annoying than the dim. */}
      <div className="fixed inset-0 z-40 bg-black/30" aria-hidden="true" />
      <div className="fixed inset-y-0 right-0 z-50 flex w-full sm:w-[780px] flex-col bg-white shadow-2xl border-l border-slate-200">
        <div className="flex flex-shrink-0 items-center justify-between gap-3 border-b border-slate-200 px-6 py-4">
          <div className="flex items-center gap-3 min-w-0">
            <h2 className="text-sm font-semibold text-slate-900 truncate">{title}</h2>
            {headerExtra}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-slate-500 hover:text-slate-900 shrink-0"
            aria-label="Close"
          >
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className="flex-1 min-h-0 overflow-y-auto px-5 py-4 space-y-5">{children}</div>
        <div className="flex-shrink-0 flex items-center justify-between gap-3 border-t border-slate-200 px-6 py-4">
          <div className="min-w-0">{footerExtra}</div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-200 px-4 py-2 text-sm text-slate-700 hover:bg-slate-50"
            >
              Cancel
            </button>
            {!saveHidden && (
              <button
                type="button"
                onClick={onSubmit}
                disabled={isPending || saveDisabled}
                title={saveDisabled ? 'Locked: assessment is under review' : undefined}
                className="inline-flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm text-[#0a0a0a] hover:bg-primary-700 disabled:opacity-50"
              >
                {isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                {isPending ? 'Saving…' : 'Save'}
              </button>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
