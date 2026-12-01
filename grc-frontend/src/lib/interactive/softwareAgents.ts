/**
 * Agent library + software-agent install API (backend: routers/software_agents_router.py).
 * Contract documented in docs/agents/SOFTWARE-AGENTS.md.
 */
import apiClient from '@/lib/api';

export type AgentLevel = 'os' | 'full' | 'app' | 'planned';
export type LibraryAgent = {
  key: string; name: string; category: string; level: AgentLevel; built: boolean; os: string[];
  arch?: Record<string, string[]>; version: string | null; collects: string[]; cis?: string | null;
  mode: string | null; binaries: Record<string, boolean>; kind?: string;
};
export type InstallOs = { command: string; steps: string[]; service: string; state_dir: string } | null;
export type ForSoftware = {
  available: boolean; reason: string | null;
  agent: { key: string; name: string; versions: string[]; os_supported: string[]; collects: string[]; cis?: string | null; level?: AgentLevel } | null;
  agent_id?: number; bound_asset_id?: number | null; expires_in?: number;
  /** the host's OS family when CAIVA knows it: the install panel opens on that tab */
  host_os?: 'linux' | 'windows' | null;
  install: { linux: InstallOs; windows: InstallOs } | null;
};
export type SwAgentStatus = {
  agent_id: number; status: string; connected: boolean; reported: boolean; hostname: string | null;
  asset_id: number | null; asset_name: string | null; product: string | null; version: string | null;
  last_heartbeat_at: string | null; last_result_at: string | null;
};

export const softwareAgentsApi = {
  library: async () => (await apiClient.get('/agents/software-agents/library')).data as { agents: LibraryAgent[]; os_agent_version: string; software_agent_version: string },
  forSoftware: async (p: { software_key: string; name?: string; host_asset_id?: number | null; child_asset_id?: number | null; reachability?: 'public' | 'private'; issue?: boolean }) =>
    (await apiClient.get('/agents/software-agents/for-software', { params: Object.fromEntries(Object.entries(p).filter(([, v]) => v != null && v !== '')) })).data as ForSoftware,
  status: async (agentId: number) => (await apiClient.get(`/agents/software-agents/status/${agentId}`)).data as SwAgentStatus,
};

export const LEVEL_LABEL: Record<AgentLevel, string> = { os: 'Full agent', full: 'Full agent', app: 'App agent', planned: 'Not built yet' };
