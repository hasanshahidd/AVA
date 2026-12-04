import { apiClient } from './api';

export type SlaStatus = 'ok' | 'at_risk' | 'breached';
export interface Avail { pct: number; down_seconds: number; counted_seconds: number; maintenance_seconds: number; outages: number }
export interface NetServiceRow {
  id: number; name: string; description: string | null; sla_target: number; asset_ids: number[];
  members: { id: number; name: string; ip: string | null }[];
  hd_service: { id: number; code: string; name: string } | null;
  report: { day: Avail; week: Avail; month: Avail; daily: { date: string; pct: number; down_seconds: number }[]; status: SlaStatus; down_now: number[]; target: number };
}
export interface ServiceIn { name: string; description?: string | null; asset_ids: number[]; sla_target: number; hd_business_service_id?: number | null }
export interface CollectorAgent { id: number; name: string; hostname: string | null; ip: string | null; status: string; last_heartbeat_at: string | null }
export interface NetSiteRow {
  id: number; name: string; collector_agent_id: number | null; collector: CollectorAgent | null; subnets: string[]; asset_ids: number[];
  devices: number; last_ingest_at: string | null; last_ingest: Record<string, number | string | null>;
}
export interface SiteIn { name: string; collector_agent_id: number | null; subnets: string[]; asset_ids: number[] }

export const netsvcApi = {
  services: () => apiClient.get<{ items: NetServiceRow[] }>('/netsvc/services'),
  createService: (b: ServiceIn) => apiClient.post<NetServiceRow>('/netsvc/services', b),
  updateService: (id: number, b: ServiceIn) => apiClient.put<NetServiceRow>(`/netsvc/services/${id}`, b),
  deleteService: (id: number) => apiClient.delete(`/netsvc/services/${id}`),
  serviceMap: (id: number) => apiClient.get<{ nodes: string[]; edges: [string, string][]; missing: number }>(`/netsvc/services/${id}/map`),
  hdServices: () => apiClient.get<{ items: { id: number; code: string; name: string }[] }>('/netsvc/hd-services'),
  sites: () => apiClient.get<{ items: NetSiteRow[]; agents: CollectorAgent[] }>('/netsvc/sites'),
  createSite: (b: SiteIn) => apiClient.post<NetSiteRow>('/netsvc/sites', b),
  updateSite: (id: number, b: SiteIn) => apiClient.put<NetSiteRow>(`/netsvc/sites/${id}`, b),
  deleteSite: (id: number) => apiClient.delete(`/netsvc/sites/${id}`),
};

export const errText = (e: unknown, fallback = 'Something went wrong. Try again.') => {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d[0] && typeof d[0] === 'object' && 'msg' in d[0]) return String((d[0] as { msg: string }).msg);
  return fallback;
};
