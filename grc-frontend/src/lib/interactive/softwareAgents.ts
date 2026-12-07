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
  /** 'host': no login, the Windows / Linux / macOS agent reads it (no agent of its own); 'own': it has its own login */
  read_by?: 'host' | 'own';
};
export type AgentLoginMode = 'prompt' | 'saved' | 'none';
export type InstallOs = { command: string; steps: string[]; service: string; state_dir: string } | null;
export type ForSoftware = {
  available: boolean; reason: string | null;
  agent: { key: string; name: string; versions: string[]; os_supported: string[]; collects: string[]; cis?: string | null; level?: AgentLevel;
    /** per OS: does this agent need a database login there (databases on Windows; Linux without peer / socket auth) */
    login_needed?: { windows?: boolean; linux?: boolean } } | null;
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
  forSoftware: async (p: { software_key: string; name?: string; host_asset_id?: number | null; child_asset_id?: number | null; reachability?: 'public' | 'private'; issue?: boolean; login?: AgentLoginMode | null }) =>
    (await apiClient.get('/agents/software-agents/for-software', { params: Object.fromEntries(Object.entries(p).filter(([, v]) => v != null && v !== '')) })).data as ForSoftware,
  /** how the software asset's agent signs in to its database (A: typed on the server, B: a saved login it fetches) */
  setLogin: async (assetId: number, body: { mode: AgentLoginMode; credential_id?: number; connection_id?: number;
    user?: string; password?: string; host?: string; port?: number; database?: string }) =>
    (await apiClient.put(`/agents/software-agents/login/${assetId}`, body)).data as { ok: boolean; mode: AgentLoginMode; label?: string | null },
  status: async (agentId: number) => (await apiClient.get(`/agents/software-agents/status/${agentId}`)).data as SwAgentStatus,
};

export const LEVEL_LABEL: Record<AgentLevel, string> = { os: 'Agent', full: 'Agent', app: 'Read by the host agent', planned: 'Not built yet' };
