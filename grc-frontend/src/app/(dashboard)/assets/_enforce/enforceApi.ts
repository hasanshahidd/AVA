/*
 * Software enforcement (backend software_enforce/, /software-enforcement): reject any software found on PCs, or an
 * AI tool, and act on it there: stop now, keep stopped, allow again. Acting needs assets:software_enforcement:enforce
 * (Administrator, or the preset "Software Enforcement" role); reading needs assets:asset_inventory:view.
 * A software target key is "name|publisher" in lower case, the same on every PC; an AI target key is the catalogue key.
 */
import apiClient from '@/lib/api';

export const ENFORCE_PERMISSION = 'assets:software_enforcement:enforce';
/** browser_extension / web_domain: an exact extension id / host, blocked in the PCs' browsers by browser policy */
export type TargetType = 'software' | 'ai' | 'browser_extension' | 'web_domain';

/** the server's own normalisation (protected.norm): spaces collapsed, trimmed, lower case */
const norm = (s: string | null | undefined) => (s ?? '').replace(/\s+/g, ' ').trim().toLowerCase();
export const softwareKey = (name: string, publisher?: string | null) => `${norm(name)}|${norm(publisher)}`;

export type ActionKind = 'stop' | 'preview' | 'keep' | 'unkeep' | 'uninstall';   // keep / unkeep: agentless PCs (the agent keeps its own list)
export type ActionState = 'queued' | 'sent' | 'done' | 'partly' | 'not_found' | 'changed' | 'refused' | 'needs_admin'
  | 'not_supported' | 'failed' | 'expired' | 'cancelled';
export const ACTION_LABEL: Record<ActionState, string> = {
  queued: 'Waiting for the PC', sent: 'Sent to the PC', done: 'Done', partly: 'Partly done', not_found: 'Not running',
  changed: 'Changed on the PC', refused: 'Refused by the PC', needs_admin: 'Needs admin rights', not_supported: 'Not possible',
  failed: 'Failed', expired: 'Expired', cancelled: 'Cancelled (no longer rejected)',
};
const GREY = 'bg-[#F1F5F9] text-[#475569]';
export const ACTION_TONE: Record<ActionState, string> = {
  queued: 'bg-[#EFF5FA] text-[#005B96]', sent: 'bg-[#EFF5FA] text-[#005B96]', done: 'bg-[#E3F4EE] text-[#1F7A5A]',
  partly: 'bg-[#FFF4DB] text-[#8A5A00]', not_found: GREY, changed: 'bg-[#FFF4DB] text-[#8A5A00]',
  refused: 'bg-[#FBEAEA] text-[#B23A3A]', needs_admin: 'bg-[#FCEEE4] text-[#A4511F]', not_supported: GREY,
  failed: 'bg-[#FBEAEA] text-[#B23A3A]', expired: GREY, cancelled: GREY,
};
export type BlockState = 'blocked' | 'unblocked' | 'failed' | 'not_supported' | 'not_found' | 'needs_admin';
export const BLOCK_LABEL: Record<BlockState, string> = {
  blocked: 'Kept stopped', unblocked: 'Allowed again', failed: 'Keep stopped failed', not_supported: 'Not possible',
  not_found: 'Not found on the PC', needs_admin: 'Needs admin rights',
};
/** a PC's state for a decision: a website / extension key (web: / ext:) is blocked in the browsers, not "kept stopped" */
export const blockLabel = (state: BlockState, targetKey: string): string =>
  /^(web|ext):/.test(targetKey) ? ({ blocked: 'Blocked in the browsers', failed: 'Browser block failed' } as Partial<Record<BlockState, string>>)[state] ?? BLOCK_LABEL[state] ?? state
    : BLOCK_LABEL[state] ?? state;

export type PcAction = {
  id: number; host_asset_id: number; host_name: string | null; target_type: TargetType; key: string; name: string | null;
  kind: ActionKind; via: 'agent' | 'agentless' | null; state: ActionState; detail: string | null; programs: string[];
  result: { stopped?: number; still_running?: number; privileged?: boolean; notice?: boolean; files?: string[];
    processes?: { pid: number; path: string }[];
    /** check and uninstall: the exact uninstall command on this PC, or why there is none; uninstall: its exit code */
    uninstall?: string; uninstall_why?: string; exit_code?: number };
  requested_at: string | null; finished_at: string | null; expires_at: string;
};
export type PlanPc = {
  host_asset_id: number; host_name: string | null; via: 'agent' | 'agentless' | null; os_family: string | null; agent_version: string | null;
  privileged: boolean | null; online: boolean; where: string[]; versions: string[]; can: boolean; reason: string | null;
  note: string | null; protected: boolean;
  /** uninstall: the exact command the last check on this PC showed (the PC runs only that) */
  command?: string | null;
};
export type Plan = { target_type: TargetType; key: string; name: string; enabled: boolean; signing: boolean; can_act: number; pcs: PlanPc[] };
export type Decision = { id: number; target_key: string; name: string; publisher: string | null; asset_id: number | null;
  status: 'rejected' | 'allowed'; keep_stopped: boolean; reason: string | null; decided_at: string | null;
  blocks?: { asset_id: number; state: BlockState; detail: string | null; programs: string[]; updated_at: string | null }[] };
export type AssetItem = { target_key: string; name: string; protected: string | null; exact: boolean; decision: Decision | null;
  block: { state: BlockState; detail: string | null } | null; action: PcAction | null };

const B = '/software-enforcement';
export const enforceKeys = {
  all: ['software-enforcement'] as const,
  actions: (p: { target_type?: TargetType; target_key?: string; asset_id?: number; history?: boolean }) =>
    ['software-enforcement', 'actions', p.target_type ?? null, p.target_key ?? null, p.asset_id ?? null, !!p.history] as const,
  asset: (id: number) => ['software-enforcement', 'asset', id] as const,
  decisions: ['software-enforcement', 'decisions'] as const,
  settings: ['software-enforcement', 'settings'] as const,
};

export const enforcePlan = async (p: { target_type: TargetType; target_key: string; kind: 'stop' | 'keep' | 'preview' | 'uninstall'; asset_ids?: number[];
  /** the decision being saved is this PC's own: its current own decision does not count */ decide_for?: number }) =>
  (await apiClient.get<Plan>(`${B}/plan`, { params: { ...p, asset_ids: p.asset_ids?.join(',') || undefined } })).data;
export const enforceAction = async (body: { target_type: TargetType; target_key: string; kind: 'stop' | 'preview' | 'uninstall';
  asset_ids?: number[]; /** uninstall: the software's name, as the admin confirmed it */ confirm?: string }) =>
  (await apiClient.post<{ queued: number; not_possible: number; actions: PcAction[] }>(`${B}/actions`, body)).data;
export const enforceActions = async (p: { target_type?: TargetType; target_key?: string; asset_id?: number; history?: boolean }) =>
  (await apiClient.get<{ actions: PcAction[] }>(`${B}/actions`, { params: p })).data.actions;
export const enforceDecide = async (body: { target_type: TargetType; target_key: string; status: 'rejected' | 'allowed';
  keep_stopped?: boolean; reason?: string; asset_id?: number;
  /** a website / extension of this AI tool (catalogue key): its AI approval is saved too, one status */ ai_tool_key?: string }) =>
  (await apiClient.post(`${B}/decisions`, body)).data;
/** the server's key for a target (browser.check / softwareKey): web:<host> / ext:<id> */
export const normalKey = (t: TargetType, key: string) => t === 'web_domain' ? `web:${key.replace(/^web:/, '').trim().toLowerCase().replace(/\.$/, '').replace(/^www\./, '')}`
  : t === 'browser_extension' ? `ext:${key.replace(/^ext:/, '').trim().toLowerCase()}` : key;
export const enforceDecisions = async () => (await apiClient.get<{ decisions: Decision[] }>(`${B}/decisions`)).data.decisions;
export const enforceAsset = async (id: number) => (await apiClient.get<{ items: AssetItem[] }>(`${B}/asset/${id}`)).data.items;

export type ProtectedSettings = { categories: string[]; items: { name: string; publisher: string }[];
  /** the organization allows uninstall on PCs (off by default) */ uninstall: boolean; builtin: string[];
  category_choices: { key: string; label: string }[] };
export const protectedSettings = async () => (await apiClient.get<ProtectedSettings>(`${B}/settings`)).data;
export const saveProtectedSettings = async (body: { categories: string[]; items: { name: string; publisher?: string }[]; uninstall?: boolean }) =>
  (await apiClient.put<ProtectedSettings>(`${B}/settings`, body)).data;
