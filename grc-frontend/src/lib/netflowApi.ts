import { apiClient } from './api';

export interface FlowAsset { id: number; name: string }
export interface FlowHost { ip: string | null; asset: FlowAsset | null; internet: boolean }
export interface FlowVol { bytes: number; packets: number; flows: number }
export interface FlowSummary {
  hours: number; resolution: 'raw' | 'hour' | 'day'; resolution_label: string;
  totals: FlowVol & { internal: number; outbound: number; inbound: number; other: number };
  series: { ts: string; bytes: number; internet: number }[];
  by_source: (FlowHost & FlowVol)[];
  by_destination: (FlowHost & FlowVol)[];
  by_conversation: ({ src: FlowHost; dst: FlowHost } & FlowVol)[];
  by_application: ({ protocol: number; port: number; name: string } & FlowVol)[];
  by_protocol: ({ protocol: number; name: string } & FlowVol)[];
  by_device: ({ asset_id: number | null; name: string | null; ip: string | null } & FlowVol)[];
  by_interface: ({ asset_id: number | null; device: string | null; direction: 'in' | 'out'; if_index: number; if_name: string | null } & FlowVol)[];
  internet_talkers: { asset: FlowAsset | null; ips: string[]; bytes: number }[];
}
export interface NewDestination { src_ip: string; asset: FlowAsset | null; dst_ip: string; bytes: number; first_seen: string; last_seen: string; learning: boolean }
export interface AiService {
  key: string; name: string | null; provider: string | null; data_note: string | null; bytes: number; last_seen: string | null;
  devices: { asset: FlowAsset | null; ip: string }[];
}
export interface AiTraffic { enabled: boolean; services: AiService[] }
export interface FlowStatus {
  last_bucket: string | null; retention_days: number; ports: { netflow: number; sflow: number };
  proxy_sources: { asset_id: number; name: string | null }[];
  exporters: { asset_id: number | null; name: string | null; ip: string | null; last: string }[];
}
export interface TraceHop {
  id: string; name: string; kind: string; asset_id: number | null; ip: string | null; status: string | null;
  in_port: string | null; out_port: string | null; alarms: { id: number; severity: string; kind: string; title: string; if_name: string | null }[];
}
export interface TraceLink {
  source: string; target: string; kind: 'measured' | 'declared' | 'inferred'; method: string; ports: string[];
  from_port: string | null; to_port: string | null; down: boolean;
  load: { util: number | null; in_bps: number | null; out_bps: number | null; up: boolean | null; if_name: string } | null;
}
export interface Trace { found: boolean; from?: string; to?: string; hops: TraceHop[]; links: TraceLink[]; notes: string[]; inferred?: boolean; broken?: boolean }

export type FlowFilters = { hours: number; exporter_id?: number; asset_id?: number; subnet?: string };

export const netflowApi = {
  summary: (p: FlowFilters & { limit?: number }) => apiClient.get<FlowSummary>('/netflow/summary', { params: p }),
  newDestinations: (hours = 24) => apiClient.get<{ items: NewDestination[] }>('/netflow/new-destinations', { params: { hours } }),
  status: () => apiClient.get<FlowStatus>('/netflow/status'),
  /** cloud AI services devices talked to (AI Discovery) */
  ai: (hours = 24) => apiClient.get<AiTraffic>('/netflow/ai', { params: { hours } }),
  /** devices whose syslog is a web-proxy access log (only AI-service use is kept); lives in the network monitoring settings */
  saveProxySources: (ids: number[]) => apiClient.put('/netmon/settings', { proxy_sources: ids }),
  trace: (from: string, to: string) => apiClient.get<Trace>('/netflow/trace', { params: { from, to } }),
  /** retention lives in the network monitoring settings */
  saveRetention: (days: number) => apiClient.put('/netmon/settings', { flow_retention_days: days }),
};

export function fmtBytes(v?: number | null): string {
  if (v == null) return '—';
  const u = [['TB', 1e12], ['GB', 1e9], ['MB', 1e6], ['kB', 1e3]] as const;
  for (const [name, d] of u) if (v >= d) return `${(v / d).toFixed(v / d >= 100 ? 0 : 1)} ${name}`;
  return `${Math.round(v)} B`;
}

/** A path / set of devices to emphasise on the network map. */
export interface MapHighlight { label: string; nodes: string[]; edges: [string, string][]; onClear?: () => void }
