/**
 * Inventory -> Software register: GET /search/software (backend/grc/modules/global_search/software.py).
 * Built on the search engine's `packages` rows, so every number equals the Explore query and drawer behind it:
 * assets = `type:asset has:packages(...)`, vulnerabilities = the open findings IN the software (on an asset that has
 * it AND the finding names the product by title or CPE), opened in the findings drawer by id.
 */
import apiClient from '@/lib/api';

export type SoftwareVersion = { id: string; version: string; asset_ids: number[]; finding_ids: number[] };
export type SoftwareHost = {
  asset_id: number; asset_name: string; version: string;
  software_key: string | null;          // null: never identified by a scan, so it cannot be set up as its own asset
  benchmark: boolean;
  tracked_asset_id: number | null; tracked_asset_name: string | null; login_pending?: boolean;
};
export type SoftwareTitle = {
  key: string; name: string; product: string; publishers: string[];
  versions: SoftwareVersion[]; asset_ids: number[];
  finding_ids: number[] | null;         // null: the caller may not view vulnerabilities
  hosts: SoftwareHost[]; tracked: number;
};
export type SoftwareRegister = { rows: SoftwareTitle[]; total: number; with_vulns: boolean; vuln_basis: string; took_ms: number };

export const softwareRegisterKey = ['software-register'] as const;

export async function softwareRegister(fresh = false): Promise<SoftwareRegister> {
  return (await apiClient.get<SoftwareRegister>('/search/software', { params: fresh ? { fresh: true } : undefined })).data;
}
