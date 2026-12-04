import { apiClient } from './api';

export type NetKind = 'internet' | 'subnet' | 'firewall' | 'router' | 'switch' | 'ap' | 'server' | 'workstation' | 'hypervisor'
  | 'storage' | 'database' | 'printer' | 'camera' | 'voip' | 'ups' | 'cloud' | 'device';
export type NetStatus = 'ok' | 'warn' | 'crit' | 'error' | 'offline' | 'none';

export interface NetNode {
  id: string; kind: NetKind; name: string; asset_id?: number; ip?: string | null; ips?: string[]; subnet?: string | null;
  public?: boolean; segment?: string | null; status?: NetStatus; issue?: string | null; monitored?: boolean;
  criticality?: string | null; internet_facing?: boolean; os?: string | null; vendor?: string | null; location?: string | null;
  last_seen?: string | null;
  driver?: string | null; cpu?: number | null; mem?: number | null; vlans?: number[]; vlan_ports?: Record<string, string[]>;
  stp?: { is_root?: boolean; root_port?: string | null; blocked: string[] };
  wireless?: { role?: 'controller'; status?: 'up' | 'down'; clients?: number | null; aps?: number; aps_down?: number; controller?: string };
}
export interface NetEdge { source: string; target: string; kind: 'measured' | 'declared' | 'inferred'; method: string; ports: string[]; status: 'up' | 'down' }
export interface NetSubnet { cidr: string; segment: string | null; anchor: string; gateway_asset_id: number | null; devices: number }
export interface NetMap {
  nodes: NetNode[]; edges: NetEdge[]; subnets: NetSubnet[]; hosts: { host: string; vm: string }[];
  vlans?: { id: number; name: string; switches: number }[];
  unplaced: { asset_id: number; name: string; kind: NetKind; reason: string }[];
  stats: { assets: number; by_kind: Record<string, number>; excluded: number; unplaced: number; truncated: number;
    links: Record<'measured' | 'declared' | 'inferred', number>; down: number; problems: number };
}

export const networkMapApi = { get: () => apiClient.get<NetMap>('/network-map') };
