import { apiClient } from './api';

export type ChangeStatus = 'baseline' | 'approved' | 'pending_approval' | 'unapproved';

export interface CfgDevice {
  asset_id: number; name: string; ip: string | null; vendor: string | null; driver: string; login: string | null;
  versions: number; last_backup: string | null; last_attempt: string | null; last_error: string | null;
  last_change: string | null; last_change_status: ChangeStatus | null; score: number | null; failed: number;
}
export interface CfgVersion {
  id: number; asset_id: number; driver: string | null; captured_at: string; lines: number; added: number | null; removed: number | null;
  change: ChangeStatus; ticket: string | null; alarm_id: number | null; score: number | null; trigger: string | null; failed: number;
  content?: string;
}
export interface CfgRuleResult {
  rule: string; status: 'pass' | 'fail'; detail: string | null; title: string; severity?: 'high' | 'medium' | 'low';
  why?: string; fix?: string; cis?: string | null;
}
export interface DiffRow { t: 'same' | 'add' | 'del' | 'chg'; a_no: number | null; a: string | null; b_no: number | null; b: string | null }
export interface CfgDiff { diff: string; added: number; removed: number; rows: DiffRow[] }
export interface BackupResult { asset_id?: number; ok?: boolean; error?: string; changed?: boolean; change?: ChangeStatus; devices?: number; failed?: number }

export const netcfgApi = {
  devices: () => apiClient.get<{ items: CfgDevice[] }>('/netcfg/devices'),
  device: (assetId: number) => apiClient.get<{ asset: { id: number; name: string; ip: string | null }; versions: CfgVersion[];
    compliance: CfgRuleResult[]; score: number | null }>(`/netcfg/devices/${assetId}`),
  version: (id: number) => apiClient.get<CfgVersion>(`/netcfg/versions/${id}`),
  diff: (fromId: number, toId: number) => apiClient.get<CfgDiff>('/netcfg/diff', { params: { from_id: fromId, to_id: toId } }),
  backup: (assetId: number) => apiClient.post<BackupResult>(`/netcfg/devices/${assetId}/backup`),
  backupAll: () => apiClient.post<BackupResult>('/netcfg/backup'),
};
