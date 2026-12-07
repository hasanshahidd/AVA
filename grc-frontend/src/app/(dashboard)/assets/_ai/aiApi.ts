/**
 * Inventory -> AI (/assets?tab=ai): the AI tools, runtimes and models found on hosts (router /ai-inventory).
 * An AI item lives on its host (platform_properties.ai_items); one row per (host, catalogue key), id
 * "{host_id}:{key}", with every user who runs it. It becomes its own asset only when tracked (Track as asset): tracked_asset_id.
 * Approval is per catalogue key across the estate, with an optional per-host override (asset_id).
 */
import apiClient, { assetsApi } from '@/lib/api';

export type AiApprovalStatus = 'approved' | 'approved_with_conditions' | 'rejected' | 'unreviewed';
export type AiSource = 'agent' | 'agentless' | 'probe' | 'netflow' | 'identity' | 'repo' | 'cloud';
export const SOURCE_LABEL: Record<AiSource, string> = {
  agent: 'Agent', agentless: 'Agentless scan', probe: 'Network probe', netflow: 'Network traffic',
  identity: 'Identity provider', repo: 'Code repository', cloud: 'Cloud account',
};
/** One cloud AI resource (§8.13). A null setting was not measured (no permission, or the API does not say). */
export type AiCloudResource = {
  provider?: string | null; region?: string | null; resource_id?: string | null; name?: string | null;
  model?: string | null; model_version?: string | null; sku?: string | null; capacity?: number | null;
  public_network_access?: boolean | null; private_endpoint?: boolean | null; guardrail_attached?: boolean | null;
  key_auth_enabled?: boolean | null; logging_enabled?: boolean | null;
  scope_id?: string | null; scope_name?: string | null; status?: string | null; access?: string | null;
};
/** One sub-section of a cloud account's AI read (platform_properties.ai_services.data.sections). */
export type AiServiceSection = {
  status: 'discovered' | 'permission_denied' | 'not_supported' | 'not_applicable' | 'unavailable' | 'error' | string;
  count?: number; note?: string; truncated?: boolean;
  failed?: { region?: string; account?: string; status: string; note?: string }[];
};
export type AiItem = {
  id: string; host_asset_id: number; host_name: string; tracked_asset_id: number | null;
  key: string; name: string; category: string; version: string | null; users: string[];
  running: boolean; listen: { port: number; bind: string }[]; exposed: boolean;
  models: { name: string; size_bytes: number | null; root_label?: string | null }[];
  approval: { status: AiApprovalStatus; conditions?: string | null };
  sources: AiSource[];
  source_detail?: Partial<Record<AiSource, { first_seen?: string | null; last_seen?: string | null }>>;
  /** the host's detected-software row behind this item, when the API names it (else read from the host) */
  software_key?: string | null;
  /** cloud items only: the account's resources of this kind */
  resources?: AiCloudResource[];
  /** a running model server (or cloud model deployment) an AI model connection can be made from */
  model_connection?: boolean;
  status: 'present' | 'removed'; first_seen: string | null; last_seen: string | null;
  provider?: string | null;
  /** the CISO-approved criticality assessment (Assets > Criticality assessments > AI systems) */
  assessment?: { level: string; total: number; assessment_id: number; assessed_at: string } | null;
  /** approved "Register an AI use case" tickets that name this tool */
  use_cases?: { ticket: number; owner: string | null; purpose: string | null; approved_at: string | null }[] | null;
};
export type AiContract = { id: number; reference: string; title: string; status: string; matched_name: string };
export type AiItemDetail = AiItem & { data_handling: string | null; contracts: AiContract[] };
export type AiCounts = { total: number; hosts: number; running: number; exposed: number; unapproved: number; tracked: number;
  by_category: Record<string, number>; by_approval: Record<string, number> };
export type AiItemsPage = { rows: AiItem[]; total: number; counts: AiCounts };

export const AI_STATUSES: AiApprovalStatus[] = ['approved', 'approved_with_conditions', 'rejected', 'unreviewed'];
export const APPROVAL_LABEL: Record<AiApprovalStatus, string> = {
  approved: 'Approved', approved_with_conditions: 'Approved with conditions', rejected: 'Rejected', unreviewed: 'Not reviewed',
};
/** "alice, bob +3": the first two users and how many more; '' when nobody in particular (a system-wide install) */
export const usersLabel = (users?: string[] | null) => { const u = users ?? []; return u.slice(0, 2).join(', ') + (u.length > 2 ? ` +${u.length - 2}` : ''); };
export const isApproved = (r: AiItem) => r.approval?.status === 'approved' || r.approval?.status === 'approved_with_conditions';
/** "local_model_server" -> "Local model server" */
export const categoryLabel = (c: string) => (c || 'other').replace(/_/g, ' ').replace(/^./, (x) => x.toUpperCase());
/** a bind address that only this host can reach */
export const isLoopback = (bind: string) => /^(127\.|::1$|localhost$)/.test(bind || '');

export const aiItemsKey = ['ai-inventory', 'items'] as const;
export const aiByHostKey = (hostId: number) => ['ai-inventory', 'by-host', hostId] as const;

const PAGE = 500;

export type AiItemScope = 'present' | 'all';

/** Every AI item of the estate (the register searches and filters them in the page, like Software); 'all' adds
 * the ones no longer seen. */
export async function aiItems(status: AiItemScope = 'present'): Promise<AiItemsPage> {
  const first = (await apiClient.get<AiItemsPage>('/ai-inventory/items', { params: { page: 1, limit: PAGE, status } })).data;
  const rows = [...first.rows];
  for (let page = 2; rows.length < first.total; page++) {
    const next = (await apiClient.get<AiItemsPage>('/ai-inventory/items', { params: { page, limit: PAGE, status } })).data;
    if (!next.rows.length) break;
    rows.push(...next.rows);
  }
  return { ...first, rows };
}

export const aiItemKey = (id: string) => ['ai-inventory', 'item', id] as const;
export const aiItem = async (id: string) => (await apiClient.get<AiItemDetail>(`/ai-inventory/items/${encodeURIComponent(id)}`)).data;

export async function aiByHost(hostId: number): Promise<AiItem[]> {
  const d = (await apiClient.get<AiItem[] | { rows: AiItem[] }>(`/ai-inventory/by-host/${hostId}`)).data;
  return Array.isArray(d) ? d : d.rows ?? [];
}

/* eslint-disable @typescript-eslint/no-explicit-any */
/** The host's detected software (same query as the asset page, so the cache is shared). */
export const hostSoftwareKey = (hostId: number) => ['asset-detected-software', hostId] as const;
export const hostSoftware = async (hostId: number) => (await assetsApi.getDetectedSoftware(hostId)).data as any;

/** What "Track as asset" sends for an AI item: the host's tagged software row's OWN software_key, or its name and
 * version when it has none (an older agentless row may keep e.g. "lm-studio", not the catalogue key). */
export function aiTrackEntry(r: AiItem, inventory?: any[] | null): { softwareKey: string | null; name: string; version?: string } {
  if (r.software_key !== undefined) return { softwareKey: r.software_key || null, name: r.name, version: r.version ?? undefined };
  const list = Array.isArray(inventory) ? inventory : [];
  const sw = list.find((s) => s?.ai_key === r.key) ?? list.find((s) => s?.software_key === r.key);
  if (!sw) return { softwareKey: null, name: r.name, version: r.version ?? undefined };  // found by a probe only
  return { softwareKey: sw.software_key || null, name: sw.name ?? sw.product ?? r.name, version: sw.version ?? r.version ?? undefined };
}
/* eslint-enable @typescript-eslint/no-explicit-any */

/** Tenant switches (admin:settings:edit): AI discovery on / off, and cloud-AI use under people's names (default: pseudonyms). */
export type AiSettings = { ai_discovery_enabled: boolean; ai_saas_named_users: boolean };
export const aiSettingsKey = ['ai-inventory', 'settings'] as const;
export const aiSettings = async () => (await apiClient.get<AiSettings>('/ai-inventory/settings')).data;
export const saveAiSettings = async (body: Partial<AiSettings>) => (await apiClient.put<AiSettings>('/ai-inventory/settings', body)).data;

export async function setAiApproval(body: { catalogue_key: string; status: AiApprovalStatus; conditions?: string | null; asset_id?: number | null }) {
  return (await apiClient.post('/ai-inventory/approvals', body)).data;
}

/* ─── code repositories (§8.15) ─────────────────────────────────────────── */

/** The asset's AI items as a CycloneDX 1.6 ML-BOM file (a blob; the caller saves it). */
export const downloadMlBom = async (assetId: number) =>
  (await apiClient.get(`/ai-inventory/ml-bom/${assetId}`, { responseType: 'blob' })).data as Blob;

export type RepoWebhookStatus = { asset_id: number; supported: boolean; configured: boolean; created_at: string | null;
  last_delivery_at: string | null; last_result: string | null };
/** setup's answer: the URL path and the secret are shown once, never again */
export type RepoWebhookSetup = { asset_id: number; path: string; secret: string; content_type: string; events: string[]; note: string };
export const repoWebhookKey = (assetId: number) => ['ai-inventory', 'repo-webhook', assetId] as const;
export const repoWebhookStatus = async (assetId: number) =>
  (await apiClient.get<RepoWebhookStatus>(`/ai-inventory/repo-webhooks/${assetId}`)).data;
export const setupRepoWebhook = async (assetId: number) =>
  (await apiClient.post<RepoWebhookSetup>(`/ai-inventory/repo-webhooks/${assetId}`)).data;
/** Absolute payload URL for GitHub: the API base (may be relative, e.g. "/api") + the returned path. */
export const webhookUrl = (path: string) =>
  new URL(`${(process.env.NEXT_PUBLIC_API_BASE_URL || '/api').replace(/\/$/, '')}${path}`, window.location.origin).href;
