/**
 * Inventory -> AI (/assets?tab=ai): the AI tools, runtimes and models found on hosts (router /ai-inventory).
 * An AI item lives on its host (platform_properties.ai_items); one row per (host, catalogue key), id
 * "{host_id}:{key}", with every user who runs it. It becomes its own asset only when tracked (Track as asset): tracked_asset_id.
 * Approval is per catalogue key across the estate, with an optional per-host override (asset_id).
 */
import apiClient, { assetsApi } from '@/lib/api';
import { utc } from '@/lib/interactive/tokens';

export type AiApprovalStatus = 'approved' | 'approved_with_conditions' | 'rejected' | 'unreviewed';
export type AiSource = 'agent' | 'agentless' | 'probe' | 'netflow' | 'identity' | 'repo' | 'cloud' | 'inventory' | 'gateway' | 'otel';
export const SOURCE_LABEL: Record<AiSource, string> = {
  agent: 'Agent', agentless: 'Agentless scan', probe: 'Network probe', netflow: 'Network traffic',
  identity: 'Identity provider', repo: 'Code repository', cloud: 'Cloud account',
  inventory: "Host's installed software", gateway: 'AI gateway', otel: "The app's own usage data",
};
/** What each collector is, for the "Seen by" tooltips. */
export const SOURCE_HELP: Record<AiSource, string> = {
  agent: 'The CAIVA agent on the host read it (processes, ports, files, models).',
  agentless: 'A credentialed agentless scan (SSH or WinRM) read it on the host.',
  probe: 'The network discovery probe found its API answering on an open port.',
  netflow: 'Network traffic from the host went to this AI service.',
  identity: 'An identity provider shows people granted access to this AI app.',
  repo: 'A repository scan found it in the code.',
  cloud: 'The cloud account connector read it.',
  inventory: "Matched in the host's installed-software list.",
  gateway: 'A route of the CAIVA AI gateway: calls to it go through the gateway and its guardrails.',
  otel: 'The app sent its own usage data (OpenTelemetry) to AI Observability from this host.',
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
/** A model's latest LLM evaluation gate (F17, ai_evaluations; backend ai_inventory/router.py _models). */
export type AiModelEvaluation = {
  experiment_id: number; name: string; gate: 'pass' | 'fail'; failed_names?: string[]; pass_rate?: number | null;
  evaluated_at?: string | null;
};
export type AiItem = {
  /** a gateway route (source "gateway") has no host: host fields may be 0 / empty */
  id: string; host_asset_id: number; host_name: string; host_ip?: string | null; tracked_asset_id: number | null;
  key: string; name: string; category: string; category_label?: string | null; version: string | null; users: string[];
  running: boolean | null; listen: { port: number; bind: string }[]; exposed: boolean;
  models: { name: string; size_bytes: number | null; root_label?: string | null; latest_evaluation?: AiModelEvaluation | null }[];
  /** MCP servers configured for this tool: name and the command it starts (env and args values are never kept) */
  mcp_servers?: { name: string | null; command: string | null }[];
  approval: { status: AiApprovalStatus; conditions?: string | null };
  /** a tool someone chose to use (approval applies); libraries, model files, MCP configs and GPUs are facts, not tools */
  needs_approval?: boolean;
  /** 0-100: the weighted factor scores (only measured factors count); same factors as Risk Posture's AI dimension */
  risk?: number; factor_scores?: Partial<Record<AiFactor, number>>; scored_at?: string | null;
  /** "local" | "cloud" | ... from the catalogue */
  deployment?: string | null; removed_at?: string | null; repo_path?: string | null;
  gpus?: { model?: string | null; vram_bytes?: number | null }[];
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
/** The decision that applies to this item: a per-host override ("asset") or the estate-wide one ("estate").
 *  decided_by is a user id (the API returns no name); there is no history endpoint yet. */
export type AiApprovalDetail = { status: AiApprovalStatus; scope: 'asset' | 'estate' | null; conditions: string | null;
  decided_by: number | null; decided_at: string | null };
export type AiItemDetail = AiItem & { data_handling: string | null; contracts: AiContract[]; approval_detail?: AiApprovalDetail | null };
export type AiCounts = { total: number; hosts: number; running: number; exposed: number; unapproved: number; tracked: number;
  by_category: Record<string, number>; by_approval: Record<string, number> };
export type AiItemsPage = { rows: AiItem[]; total: number; counts: AiCounts };

export const AI_STATUSES: AiApprovalStatus[] = ['approved', 'approved_with_conditions', 'rejected', 'unreviewed'];
export const APPROVAL_LABEL: Record<AiApprovalStatus, string> = {
  approved: 'Approved', approved_with_conditions: 'Approved with conditions', rejected: 'Rejected', unreviewed: 'Not reviewed',
};
export type AiFactor = 'exposure' | 'approval' | 'mcp_capability' | 'model_source' | 'secrets_exposure' | 'assessment' | 'evaluation';
/** Mirrors backend ai_inventory/service.py FACTOR_WEIGHTS (sum 100). */
export const FACTORS: { key: AiFactor; label: string; weight: number; help: string }[] = [
  { key: 'exposure', label: 'Network exposure', weight: 23, help: 'Its API listens on a network interface other machines can reach (or a cloud resource allows public access).' },
  { key: 'approval', label: 'Approval', weight: 18, help: 'Rejected scores full, not reviewed 60%; approved (with or without conditions) adds nothing.' },
  { key: 'mcp_capability', label: 'MCP agent tools', weight: 13, help: 'MCP servers let the AI run tools. A shell or file-system server scores highest.' },
  { key: 'model_source', label: 'Model source', weight: 9, help: 'Models pulled from a public hub or community source score higher than curated library models.' },
  { key: 'secrets_exposure', label: 'Data exposure', weight: 13, help: 'An unauthenticated API on the network (models and prompts readable by anyone), or prompts that leave the estate to a cloud service.' },
  { key: 'assessment', label: 'Criticality assessment', weight: 14, help: 'The CISO-approved AI criticality assessment band.' },
  { key: 'evaluation', label: 'LLM evaluation', weight: 10, help: 'The latest LLM evaluation of each model: a failed bias or toxicity gate scores full, another failed gate 60%, a passed gate 0. Never evaluated = not measured.' },
];
/** Risk Posture's bands (backend risk_posture/service.py RISK_BANDS), so an AI score reads like every other risk score. */
export function riskBand(score?: number | null): { key: string; label: string; ink: string; bg: string; bar: string } {
  const s = score ?? 0;
  if (s >= 75) return { key: 'severe', label: 'Severe', ink: '#B23A3A', bg: '#FBEAEA', bar: '#B23A3A' };
  if (s >= 50) return { key: 'elevated', label: 'Elevated', ink: '#A4511F', bg: '#FCEEE4', bar: '#C0682F' };
  if (s >= 25) return { key: 'watch', label: 'Watch', ink: '#9A6410', bg: '#FBF2DF', bar: '#D69E2E' };
  return { key: 'contained', label: 'Contained', ink: '#1F7A54', bg: '#E7F5EE', bar: '#3BA776' };
}
/** A route of the CAIVA AI gateway: no host, no users, nothing to track. */
export const isGatewayRow = (r: Pick<AiItem, 'sources' | 'host_asset_id'>) => !!r.sources?.includes('gateway') || !r.host_asset_id;
/** Categories a repository's SDK finding skips (backend repo_scan.NOT_SDK_CATEGORIES). */
const NOT_SDK = new Set(['model_file', 'mcp_config', 'gpu']);
/** Whether an approval decision changes anything for this row: a tool (raises "Unapproved AI tool"), or an AI SDK in a
 *  code repository (raises "Unapproved AI SDK in code"). Same rules as backend findings.py / repo_scan.py. */
export const approvalApplies = (r: Pick<AiItem, 'needs_approval' | 'sources' | 'category'>) =>
  !!r.needs_approval || (!!r.sources?.includes('repo') && !NOT_SDK.has(r.category));
/** Rejected or not reviewed, where a decision matters (the "Not approved" card and filter). */
export const isUnapproved = (r: AiItem) => approvalApplies(r) && !isApproved(r);
/** The catalogue's own label when the API sends it. */
export const catLabel = (r: Pick<AiItem, 'category' | 'category_label'>) => r.category_label || categoryLabel(r.category);
/** Categories that are AI the company itself runs (code libraries, model servers, cloud AI platforms): an LLM
 *  evaluation can test them. Staff tools (desktop apps, IDE add-ins, web UIs, cloud AI services) are approved or
 *  rejected, never tested. */
const TESTABLE = new Set(['python_library', 'js_library', 'go_library', 'local_model_server', 'cloud_ai_platform']);
export const testApplies = (r: Pick<AiItem, 'category' | 'models' | 'model_connection' | 'factor_scores'>) =>
  TESTABLE.has(r.category) || !!r.models?.length || !!r.model_connection || r.factor_scores?.evaluation != null;
/** Server datetimes are naive UTC. */
export const fmtWhen = (s?: string | null) => utc(s)?.toLocaleString() ?? '';
/** All AI discovery findings carry this plugin family (findings.py and repo_scan.py). */
export const AI_FINDING_FAMILY = 'AI Discovery';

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

/* ─── the item's activity and the AI & LLM Overview (assets:asset_inventory:view; evaluation and gateway parts only
   with assets:ai_governance:view too; backend ai_inventory/overview.py) ── */

/** A latest completed evaluation: names, gate and metric means only. */
export type AiEvalVerdict = {
  experiment_id: number; name: string; status: string; gate: 'pass' | 'fail' | 'incomplete' | null; model: string;
  connection_id: number | null; connection: string | null; provider: string | null; pass_rate: number | null;
  completed_at: string | null; failed: string[];
  metrics: { key: string; name: string; mean: number | null; threshold: number | null; direction: 'higher' | 'lower' | null; pass: boolean | null }[];
};
/** Gateway metrics of one window (ai_gateway/customer/stats.py _row + p50/p95). */
export type AiTraffic = { requests: number; errors: number; blocked: number; error_rate: number; tokens_in: number;
  tokens_out: number; cost_usd: number; unpriced_requests: number; p50_ms: number | null; p95_ms: number | null };
export type AiRouteHealth = { status: 'healthy' | 'degraded' | 'down' | 'low_traffic' | 'idle'; requests: number; error_rate: number;
  p95_ms: number | null; last_success: string | null; last_error: string | null };
/** governance false: the caller lacks assets:ai_governance:view and gets nothing else */
export type AiActivity = { item_id: string; governance: false } | {
  item_id: string; governance?: true; as_of: string;
  connections: { id: number; name: string; provider: string; provider_label: string; models: string[]; source: string; ai_item_ref: string | null }[];
  evaluations: AiEvalVerdict[];
  routes: { id: number; name: string; model: string; connection_id: number; enabled: boolean; item_id: string;
    last_24h: AiTraffic | null; last_7d: AiTraffic | null; health: AiRouteHealth | null }[];
  traffic: Record<'24h' | '7d', AiTraffic> | null;
  health_thresholds: Record<string, number> | null;
};
export const aiActivityKey = (id: string) => ['ai-inventory', 'activity', id] as const;
export const aiActivity = async (id: string) => (await apiClient.get<AiActivity>(`/ai-inventory/items/${encodeURIComponent(id)}/activity`)).data;

export type AiOverviewItem = {
  id: string; name: string; key: string; category: string; category_label: string; host_asset_id: number | null;
  host_name: string | null; risk: number; exposed: boolean; running: boolean | null; approval: AiApprovalStatus;
  needs_approval: boolean; unapproved: boolean; sources: AiSource[]; provider: string | null; platform: string;
  model_count: number; families: string[]; first_seen: string | null; last_seen: string | null;
};
export type AiCount = { key: string; count: number; label?: string; items?: number };
export type AiOverview = {
  as_of: string;
  /** models = distinct model names; with_models = items holding or serving at least one (the has_models filter) */
  kpis: { items: number; tools: number; models: number; with_models: number; model_entries: number; hosts: number; running: number; exposed: number;
    unapproved: number; high_risk: number; cloud: number; gateway_routes: number; removed: number };
  by_category: AiCount[]; by_provider: AiCount[]; by_family: AiCount[]; by_platform: AiCount[]; by_source: AiCount[]; by_approval: AiCount[];
  hosts: { host_asset_id: number; host_name: string; host_ip: string | null; platform: string; items: number; max_risk: number;
    exposed: number; unapproved: number; item_ids: string[] }[];
  /** the categories an approval decision applies to (the "AI tools" KPI's register filter) */
  tool_categories: { key: string; label: string }[];
  /** hosts: the top MAX_HOSTS by AI risk of hosts_total; items: only those hosts' items plus the gateway routes */
  hosts_total: number; items: AiOverviewItem[];
  /** false: no assets:ai_governance:view, so evaluations and gateway are left out */
  governance: boolean;
  trend: { week: string; found: number; removed: number; present: number }[];
  /** null: that part could not be read (its tables missing or unreadable); the rest still shows. Absent without governance. */
  events: { id: number; event: string; at: string; item_id?: string; host_asset_id?: number; host_name?: string; key?: string;
    name?: string; exposed?: boolean; port?: number | null; model?: string; experiment_id?: number; experiment_name?: string;
    failed_metrics?: string[] }[] | null;
  evaluations?: { models: number; pass: number; fail: number; incomplete: number; active: number; recent: AiEvalVerdict[] } | null;
  gateway?: { range: '7d'; totals: AiTraffic & { rpm_avg?: number }; previous: AiTraffic;
    timeline: { t: string; requests: number; errors: number; tokens_in: number; tokens_out: number; cost_usd: number }[];
    routes: { id: string; label: string; status: AiRouteHealth['status']; requests: number; error_rate: number; p95_ms: number | null;
      last_success: string | null; last_error: string | null }[];
    health: Partial<Record<AiRouteHealth['status'], number>>; thresholds: Record<string, number> } | null;
};
export const aiOverviewKey = ['ai-inventory', 'overview'] as const;
export const aiOverview = async () => (await apiClient.get<AiOverview>('/ai-inventory/overview')).data;

/** A link into the register (/assets?tab=ai) with its list filters (?c.aireg.<facet>=…), so the list equals the number. */
export const registerHref = (filters: Record<string, string> = {}) => {
  const p = new URLSearchParams({ tab: 'ai' });
  Object.entries(filters).forEach(([k, v]) => p.set(`c.aireg.${k}`, v));
  return `/assets?${p.toString()}`;
};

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
export type AiSettings = { ai_discovery_enabled: boolean; ai_saas_named_users: boolean; ai_block_rejected_on_pcs: boolean; ai_block_on_linux_mac: boolean;
  /** Shadow AI: department names whose AI use counts as higher risk */
  ai_shadow_sensitive_departments?: string[];
  /** Shadow AI: full URLs of AI-site visits from the PCs' browser histories (default off: site and day only) */
  ai_browser_full_urls: boolean };
export const aiSettingsKey = ['ai-inventory', 'settings'] as const;
export const aiSettings = async () => (await apiClient.get<AiSettings>('/ai-inventory/settings')).data;
export const saveAiSettings = async (body: Partial<AiSettings>) => (await apiClient.put<AiSettings>('/ai-inventory/settings', body)).data;

export async function setAiApproval(body: { catalogue_key: string; status: AiApprovalStatus; conditions?: string | null; asset_id?: number | null;
  block_on_pcs?: boolean; block_mode?: '' | 'deny_run' }) {
  return (await apiClient.post('/ai-inventory/approvals', body)).data;
}

/* ─── blocking rejected AI tools on PCs (backend ai_inventory/pc_block.py) ── */

export type AiPcBlockState = 'blocked' | 'failed' | 'not_supported' | 'not_found' | 'pending' | 'needs_admin';
export const PC_BLOCK_LABEL: Record<AiPcBlockState, string> = {
  blocked: 'Blocked', failed: 'Block failed', not_supported: 'Not supported', not_found: 'Not on this PC', pending: 'Waiting for the PC',
  needs_admin: 'Needs admin rights',
};
/** One tool on one PC. programs are file names only. */
export type AiPcBlock = { host_asset_id: number; host_name: string | null; key: string; name: string; state: AiPcBlockState;
  detail: string | null; programs: string[]; updated_at: string | null };
/** enabled: the tenant switch; unix_enabled: also on Linux and Mac; block_on_pcs: the tool's rejection blocks it (null: not rejected for the organization) */
export type AiPcBlocks = { enabled: boolean; unix_enabled?: boolean; blockable: boolean | null; block_on_pcs: boolean | null;
  block_mode?: 'deny_run' | null; pcs: AiPcBlock[] };
export const aiPcBlocksKey = (p: { key?: string; asset_id?: number }) => ['ai-inventory', 'pc-blocks', p.key ?? null, p.asset_id ?? null] as const;
export const aiPcBlocks = async (p: { key?: string; asset_id?: number }) =>
  (await apiClient.get<AiPcBlocks>('/ai-inventory/pc-blocks', { params: p })).data;
/* ─── one-time actions on PCs: stop now / preview, through the shared software enforcement API (backend
 *     software_enforce/, target_type "ai", assets:software_enforcement:enforce) ── */

export type AiPcActionKind = 'stop' | 'preview';
export type AiPcActionState = 'queued' | 'sent' | 'done' | 'partly' | 'not_found' | 'changed' | 'refused' | 'needs_admin' | 'not_supported'
  | 'failed' | 'expired' | 'cancelled';
export const PC_ACTION_LABEL: Record<AiPcActionState, string> = {
  queued: 'Waiting for the PC', sent: 'Sent to the PC', done: 'Done', partly: 'Partly done', not_found: 'Not running',
  changed: 'Changed on the PC', refused: 'Refused by the PC', needs_admin: 'Needs admin rights', not_supported: 'Not possible', failed: 'Failed', expired: 'Expired', cancelled: 'Cancelled (no longer rejected)',
};
export type AiPcAction = { id: number; host_asset_id: number; host_name: string | null; key: string; kind: AiPcActionKind;
  via: 'agent' | 'agentless' | null; state: AiPcActionState; detail: string | null; programs: string[];
  result: { stopped?: number; still_running?: number; privileged?: boolean; notice?: boolean };
  requested_at: string | null; finished_at: string | null; expires_at: string };
/** per PC, before acting: can it act there, or why not */
export type AiPcPlan = { key: string; name: string; enabled: boolean; signing: boolean; can_act: number;
  pcs: { host_asset_id: number; host_name: string | null; via: 'agent' | null; os_family: string | null; agent_version: string | null;
    privileged: boolean | null; online: boolean; can: boolean; reason: string | null; note: string | null }[] };
export const aiPcActionsKey = (p: { key?: string; asset_id?: number }) => ['ai-inventory', 'pc-actions', p.key ?? null, p.asset_id ?? null] as const;
export const aiPcActions = async (p: { key?: string; asset_id?: number }) =>
  (await apiClient.get<{ actions: AiPcAction[] }>('/software-enforcement/actions', { params: { target_type: 'ai', target_key: p.key, asset_id: p.asset_id } })).data;
/** asked before the rejection is saved; kind keep = the standing block (agent 1.5.0+) */
export const aiPcPlan = async (key: string, kind: 'stop' | 'keep') =>
  (await apiClient.get<AiPcPlan>('/software-enforcement/plan', { params: { target_type: 'ai', target_key: key, kind } })).data;
export const requestAiPcAction = async ({ key, ...body }: { key: string; kind: AiPcActionKind; asset_ids?: number[] }) =>
  (await apiClient.post<{ queued: number; not_possible: number; actions: AiPcAction[] }>('/software-enforcement/actions', { target_type: 'ai', target_key: key, ...body })).data;

/** The web domains of the AI tools rejected for the whole organization, as a CSV block list for a proxy (a blob). */
export const downloadBlockList = async () =>
  (await apiClient.get('/ai-inventory/block-list.csv', { responseType: 'blob' })).data as Blob;

/** One AI tool across the estate (GET /ai-inventory/tools): the bank-wide decision, PCs with their own decision,
 *  usage, and a rules-based suggestion with its reasons (backend recommend.py). */
export type AiToolSuggestion = { suggested: Exclude<AiApprovalStatus, 'unreviewed'>; points: number; reasons: string[]; conditions: string | null };
export type AiTool = {
  key: string; name: string; category: string; category_label: string; provider: string | null; deployment: string | null;
  known: boolean; hosts: number; users: number; exposed_hosts: number; shell_hosts: number; rule_hits: number; sdk: boolean;
  decision: AiApprovalDetail; recommendation: AiToolSuggestion;
  exceptions: { host_asset_id: number; host_name: string; status: AiApprovalStatus; conditions: string | null }[];
  host_list: { host_asset_id: number; host_name: string | null }[];
};
export const aiToolsKey = ['ai-inventory', 'tools'] as const;
export const aiTools = async () => (await apiClient.get<{ tools: AiTool[] }>('/ai-inventory/tools')).data.tools;
/** Where a tool is approved or rejected: AI Observability > AI tools, on that tool's row. */
export const reviewHref = (key: string) => `/ai/observability?tab=tools&tool=${encodeURIComponent(key)}`;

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
