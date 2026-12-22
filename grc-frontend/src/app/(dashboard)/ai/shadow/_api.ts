/** Shadow AI (backend ai_inventory/shadow.py): GET /ai-inventory/shadow, needs assets:ai_governance:view. */
import apiClient from '@/lib/api';
import { registerHref as aiRegisterHref, type AiApprovalStatus } from '../../assets/_ai/aiApi';

export type Where = 'desktop_app' | 'browser_site' | 'browser_ext' | 'api_key' | 'connector';
export const WHERE: Where[] = ['desktop_app', 'browser_site', 'browser_ext', 'api_key', 'connector'];
export const WHERE_LABEL: Record<Where, string> = {
  desktop_app: 'Desktop app', browser_site: 'Browser website', browser_ext: 'Browser extension',
  api_key: 'AI key on PC', connector: 'Network (connector)',
};
export const WHERE_HELP: Record<Where, string> = {
  desktop_app: 'A program on the PC: found installed or running, or a program (not a browser) talking to the AI service.',
  browser_site: 'A browser on the PC talking to the AI website (network watch: active minutes), or a visit in the browser history (visits per day). Only AI sites leave the PC; no page title or chat text.',
  browser_ext: 'An AI browser extension in a browser profile on the PC.',
  api_key: 'A key for the AI provider found on the PC (CAIVA never reads or keeps the key itself).',
  connector: 'Seen by the bank\'s own network: NetFlow, proxy logs or sign-in grants (Entra, Okta, Google). CAIVA sees it here but cannot block it there.',
};
export const CATEGORY_LABEL: Record<string, string> = {
  chat: 'Chat', coding: 'Coding', image: 'Image', meeting: 'Meeting notes', writing: 'Writing', search: 'Search',
  api: 'AI API', media: 'Voice and video', desktop_app: 'Desktop app', coding_tool: 'Coding tool', ide_extension: 'IDE extension',
  browser_extension: 'Browser extension', cloud_ai_service: 'Cloud AI', local_model_server: 'Local model', ai_web_ui: 'Local AI web app',
};

export type Risk = 'low' | 'medium' | 'high';
export type ShadowStatus = 'unreviewed' | 'rule_broken' | 'rejected';   // rejected: not used since, its browser block shown
/** What blocking a site / extension in the browsers did on a PC (software enforcement), most telling first. */
export type BlockState = 'blocked' | 'needs_admin' | 'failed' | 'not_supported' | 'not_found' | 'unblocked';
export const BLOCK_STATES: BlockState[] = ['blocked', 'needs_admin', 'failed', 'not_supported', 'not_found', 'unblocked'];
export const BLOCK_LABEL: Record<BlockState, string> = { blocked: 'Blocked in browsers', needs_admin: 'Needs admin',
  failed: 'Block failed', not_supported: 'Cannot block here', not_found: 'No browser to block', unblocked: 'Unblocked' };
export type ShadowRow = {
  key: string; name: string; provider: string | null; category: string; site_risk: Risk | null;
  where: Where; via: string[]; host_id: number | null; host_name: string | null; department: string | null;
  user: string | null; account: 'company' | null; first_seen: string | null; last_seen: string | null; count: number; visits: number;
  targets: string[];   // what the browsers can block: sites (browser_site) or extension ids (browser_ext)
  block: { state: BlockState; detail: string | null } | null;   // this PC's browser-block result
  status: ShadowStatus; approval: { status: AiApprovalStatus; reason: string | null; decided_at: string | null };
  risk: Risk; risk_reasons: string[];
};
export type ShadowGate = { pc_blocked: number; browser_blocked: number | null; gateway: boolean; network_only: boolean };
export type ShadowTool = {
  key: string; name: string; provider: string | null; category: string; site_risk: Risk | null; status: ShadowStatus;
  approval: ShadowRow['approval']; where: Where[]; people: number; pcs: number; first_seen: string | null; last_seen: string | null;
  uses: number; risk: Risk; gate: ShadowGate | null; new: boolean;
  /** the AI catalogue's own name (findings use it); sessions: AI Observability has sessions for this tool */
  catalogue_name: string | null; sessions: boolean;
  /** PCs per browser-block state, over the tool's sites and extensions on every PC */
  blocks: Partial<Record<BlockState, number>>;
};
export type ShadowDay = { day: string; total: number } & Record<Where, number>;
export type Shadow = {
  days: number; generated_at: string; truncated: boolean; rows: ShadowRow[]; tools: ShadowTool[]; trend: ShadowDay[];
  sensitive_departments: string[];
  /** Which sources are connected (connected = data kept, or set up) */
  setup: { network_watch: boolean; browser_history: boolean; netflow: boolean; proxy: boolean; proxy_sources: number;
    identity: boolean; identity_connectors: number };
  counts: { tools: number; rule_broken: number; new_this_week: number; high_risk: number; people: number; pcs: number; by_where: Record<Where, number> };
};

export const shadowKey = (days: number) => ['ai-inventory', 'shadow', days] as const;
export const getShadow = async (days: number) => (await apiClient.get<Shadow>('/ai-inventory/shadow', { params: { days } })).data;

/** What the count of a use means, by where it was seen. */
export function activity(r: Pick<ShadowRow, 'where' | 'count' | 'via' | 'visits'>): string {
  // browser history gives visits, the network watch active minutes: a browser row can have both
  const visits = r.visits ? `${r.visits.toLocaleString()} visit${r.visits === 1 ? '' : 's'}` : '';
  if (!r.count) return visits || (r.where === 'connector' && r.via.some((v) => v.startsWith('identity:')) ? 'signed in' : 'present');
  const n = r.where === 'connector' ? `${r.count.toLocaleString()} requests` : `${r.count.toLocaleString()} active min`;
  return visits ? `${visits} · ${n}` : n;
}

/** Where a Shadow AI row leads: the tool in the AI register, the PC's AI tab, the tool's sessions in AI Observability. */
export const registerHref = (name: string) => aiRegisterHref({ q: name });   // the register's own search (c.aireg.q)
export const pcHref = (hostId: number) => `/assets/${hostId}?tab=ai`;
export const sessionsHref = (key: string, hostId?: number | null) =>
  `/ai/observability?tab=sessions&app=${encodeURIComponent(key)}${hostId ? `&host=${hostId}` : ''}`;
