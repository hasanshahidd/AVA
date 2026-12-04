import { apiClient } from './api';

export type AlarmSeverity = 'critical' | 'major' | 'minor' | 'warning' | 'info';
export type AlarmState = 'open' | 'acknowledged' | 'resolved';

export interface NetAlarm {
  id: number; key: string; kind: string; source: 'poll' | 'trap' | 'syslog'; severity: AlarmSeverity; state: AlarmState;
  title: string; detail: Record<string, unknown>; asset_id: number | null; connection_id: number | null; if_name: string | null;
  count: number; root_cause_id: number | null; in_maintenance: boolean; acked_by: string | null; assignee_id: number | null;
  assignee_name: string | null; resolved_by: string | null; ticket: string | null; comments: { at: string; by: string; text: string }[];
  first_seen: string; last_seen: string; acked_at: string | null; resolved_at: string | null; notified_at: string | null;
  asset?: { name: string; ip: string | null } | null;
}
export interface AlarmList {
  items: NetAlarm[]; in_maintenance: boolean;
  summary: Record<AlarmSeverity, number> & { active: number; symptoms: number; unacknowledged: number };
}
export interface NetEventRow {
  id: number; ts: string; kind: 'trap' | 'syslog'; source_ip: string; asset_id: number | null; asset?: { name: string; ip: string | null } | null;
  severity: AlarmSeverity; name: string | null; message: string | null; alarm_id: number | null;
}
export interface IfaceRow {
  connection_id: number; asset_id: number | null; if_index: number; if_name: string | null; if_alias: string | null;
  admin_up: boolean | null; oper_up: boolean | null; speed_bps: number | null; in_bps: number | null; out_bps: number | null;
  in_util: number | null; out_util: number | null; err_pct: number | null; ts: string;
}
export interface IfPoint { ts: string; in_bps: number | null; out_bps: number | null; in_util: number | null; out_util: number | null; err_pct: number | null; up: boolean | null; max_util?: number }
/** raw = 5-minute samples (up to 24 h), hour / day = averages from the rollups (up to 30 days / beyond). */
export type Resolution = 'raw' | 'hour' | 'day';
export interface PortLoad { util: number | null; in_bps: number | null; out_bps: number | null; err_pct: number | null; up: boolean | null; if_name: string }
export interface MaintWindow {
  id: number; name: string; reason: string | null; asset_ids: number[]; assets: { id: number; name: string; ip: string | null }[];
  state: 'planned' | 'active' | 'ended'; starts_at: string; ends_at: string; created_by: string | null;
}
export interface NetmonSettings {
  enabled: boolean; util_warn: number; util_crit: number; util_samples: number; err_pct: number; cpu_pct: number; mem_pct: number;
  event_retention_days: number; sample_retention_days: number;
  notify: { emails: string[]; slack: string | null; teams: string | null; webhook: string | null; in_app_user_ids: number[];
    min_severity: AlarmSeverity; on_resolve: boolean; sms: SmsSettings; telegram: { bot_token: string; chat_id: string }; whatsapp_to: string[] };
  hourly_retention_days?: number; daily_retention_days?: number;
}
export interface SmsSettings {
  provider: '' | 'twilio' | 'gateway'; to: string[]; twilio_sid: string; twilio_token: string; twilio_from: string; gateway_url: string; max_per_hour: number;
}
export type NotifyChannel = 'emails' | 'slack' | 'teams' | 'webhook' | 'sms' | 'telegram' | 'whatsapp';
export interface NotifySent { ts: string; channel: string; kind: 'alarm' | 'summary' | 'test' | 'suppressed'; alarm_id: number | null; ok: boolean; error: string | null }

export const netmonApi = {
  alarms: (p: { state?: string; severity?: string; asset_id?: number; q?: string }) => apiClient.get<AlarmList>('/netmon/alarms', { params: p }),
  ack: (id: number, note?: string) => apiClient.post<NetAlarm>(`/netmon/alarms/${id}/ack`, { note }),
  resolve: (id: number, note?: string) => apiClient.post<NetAlarm>(`/netmon/alarms/${id}/resolve`, { note }),
  comment: (id: number, note: string) => apiClient.post<NetAlarm>(`/netmon/alarms/${id}/comment`, { note }),
  assign: (id: number, user_id: number | null) => apiClient.post<NetAlarm>(`/netmon/alarms/${id}/assign`, { user_id }),
  ticket: (id: number) => apiClient.post<{ ticket: string; alarm: NetAlarm }>(`/netmon/alarms/${id}/ticket`),
  assignees: () => apiClient.get<{ id: number; name: string; email: string }[]>('/netmon/assignees'),
  events: (p: { kind?: string; severity?: string; q?: string; hours?: number; asset_id?: number }) =>
    apiClient.get<{ items: NetEventRow[] }>('/netmon/events', { params: p }),
  interfaces: (asset_id: number) => apiClient.get<{ items: IfaceRow[] }>('/netmon/interfaces', { params: { asset_id } }),
  series: (connection_id: number, if_index: number, hours = 24) =>
    apiClient.get<{ points: IfPoint[]; resolution: Resolution; label: string }>('/netmon/interfaces/series', { params: { connection_id, if_index, hours } }),
  links: () => apiClient.get<{ ports: Record<string, PortLoad> }>('/netmon/links'),
  maintenance: () => apiClient.get<{ items: MaintWindow[] }>('/netmon/maintenance'),
  createWindow: (b: { name: string; reason?: string; asset_ids: number[]; starts_at: string; ends_at: string }) =>
    apiClient.post<MaintWindow>('/netmon/maintenance', b),
  endWindow: (id: number) => apiClient.post(`/netmon/maintenance/${id}/end`),
  settings: () => apiClient.get<{ settings: NetmonSettings; devices: number; last_poll: string | null; last_event: string | null;
    whatsapp_ready: boolean; sent: NotifySent[] }>('/netmon/settings'),
  testNotify: (channel: NotifyChannel, notify?: Partial<NetmonSettings['notify']>) =>
    apiClient.post<{ ok: boolean; error: string | null }>('/netmon/notify/test', { channel, notify }),
  saveSettings: (s: Partial<NetmonSettings>) => apiClient.put<NetmonSettings>('/netmon/settings', s),
  pollNow: () => apiClient.post<{ devices?: number; unreachable?: number; skipped?: string }>('/netmon/poll'),
};

/** Same spelling the backend uses for alarm keys and /netmon/links: Gi1/0/3 == GigabitEthernet1/0/3. */
const IF_PREFIX: [string, string][] = [['tengigabitethernet', 'te'], ['twentyfivegige', 'twe'], ['fortygigabitethernet', 'fo'],
  ['hundredgige', 'hu'], ['gigabitethernet', 'gi'], ['fastethernet', 'fa'], ['port-channel', 'po'], ['ethernet', 'eth'], ['vlan', 'vl']];
export function ifKey(name?: string | null): string {
  const n = (name ?? '').trim().toLowerCase().replace(/\s+/g, '');
  const hit = IF_PREFIX.find(([long]) => n.startsWith(long));
  return hit ? hit[1] + n.slice(hit[0].length) : n;
}

export function fmtBps(v?: number | null): string {
  if (v == null) return '—';
  if (v >= 1e9) return `${(v / 1e9).toFixed(1)} Gbps`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)} Mbps`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(0)} kbps`;
  return `${Math.round(v)} bps`;
}
