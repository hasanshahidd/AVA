/**
 * Inventory -> AI (/assets?tab=ai): the AI tools, runtimes and models found on hosts (router /ai-inventory).
 * An AI item lives on its host (platform_properties.ai_items); one row per (host, catalogue key, user), id
 * "{host_id}:{key}:{user}". It becomes its own asset only when tracked (Track as asset): tracked_asset_id.
 * Approval is per catalogue key across the estate, with an optional per-host override (asset_id).
 */
import apiClient from '@/lib/api';

export type AiApprovalStatus = 'approved' | 'approved_with_conditions' | 'rejected' | 'unreviewed';
export type AiSource = 'agent' | 'agentless' | 'probe';
export type AiItem = {
  id: string; host_asset_id: number; host_name: string; tracked_asset_id: number | null;
  key: string; name: string; category: string; version: string | null; user: string | null;
  running: boolean; listen: { port: number; bind: string }[]; exposed: boolean;
  models: { name: string; size_bytes: number | null; root_label?: string | null }[];
  approval: { status: AiApprovalStatus; conditions?: string | null };
  sources: Partial<Record<AiSource, { first_seen?: string | null; last_seen?: string | null }>>;
  status: 'present' | 'removed'; first_seen: string | null; last_seen: string | null;
};
export type AiCounts = { total: number; running: number; exposed: number; unapproved: number; models: number; by_category: Record<string, number> };
export type AiItemsPage = { rows: AiItem[]; total: number; counts: AiCounts };

export const AI_STATUSES: AiApprovalStatus[] = ['approved', 'approved_with_conditions', 'rejected', 'unreviewed'];
export const APPROVAL_LABEL: Record<AiApprovalStatus, string> = {
  approved: 'Approved', approved_with_conditions: 'Approved with conditions', rejected: 'Rejected', unreviewed: 'Not reviewed',
};
export const isApproved = (r: AiItem) => r.approval?.status === 'approved' || r.approval?.status === 'approved_with_conditions';
/** "local_model_server" -> "Local model server" */
export const categoryLabel = (c: string) => (c || 'other').replace(/_/g, ' ').replace(/^./, (x) => x.toUpperCase());
/** a bind address that only this host can reach */
export const isLoopback = (bind: string) => /^(127\.|::1$|localhost$)/.test(bind || '');

export const aiItemsKey = ['ai-inventory', 'items'] as const;
export const aiByHostKey = (hostId: number) => ['ai-inventory', 'by-host', hostId] as const;

const PAGE = 500;

/** Every AI item of the estate (the register searches and filters them in the page, like Software). */
export async function aiItems(): Promise<AiItemsPage> {
  const first = (await apiClient.get<AiItemsPage>('/ai-inventory/items', { params: { page: 1, limit: PAGE } })).data;
  const rows = [...first.rows];
  for (let page = 2; rows.length < first.total; page++) {
    const next = (await apiClient.get<AiItemsPage>('/ai-inventory/items', { params: { page, limit: PAGE } })).data;
    if (!next.rows.length) break;
    rows.push(...next.rows);
  }
  return { ...first, rows };
}

export async function aiByHost(hostId: number): Promise<AiItem[]> {
  const d = (await apiClient.get<AiItem[] | { rows: AiItem[] }>(`/ai-inventory/by-host/${hostId}`)).data;
  return Array.isArray(d) ? d : d.rows ?? [];
}

export async function setAiApproval(body: { catalogue_key: string; status: AiApprovalStatus; conditions?: string | null; asset_id?: number | null }) {
  return (await apiClient.post('/ai-inventory/approvals', body)).data;
}
