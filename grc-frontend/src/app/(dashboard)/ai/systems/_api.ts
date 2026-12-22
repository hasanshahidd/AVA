/** AI systems register API (/ai-systems, backend modules/ai_systems): types and fetchers. Private file. */
import apiClient from '@/lib/api';
import { downloadBlob } from '@/lib/interactive/export/raster';

const BASE = '/ai-systems';

export type Opt = { value: string; label: string };
export type Stage = 'planned' | 'building' | 'testing' | 'live' | 'retired';
export type Level = 'low' | 'medium' | 'high' | 'critical';
export type RiskStatus = 'open' | 'mitigating' | 'accepted' | 'closed';
export type ToolRef = { key: string; name: string };
/** side: whose AI account the route runs on, CAIVA's own model or the organization's own account (never mixed). */
export type RouteRef = { id: number; name: string; model: string; side: 'caiva' | 'own' };
export type CritRef = { id: number; name: string; level: string | null; status: string | null; score: number | null };
export type Rollup = { open: number; top_score: number | null };
/** A PC or server the system runs on, with the AI tools it uses there and the computer users seen running them. */
export type HostRef = { id: number; name: string; ip: string | null; tools: ToolRef[]; users: string[] };

export type AiSystem = {
  id: number; name: string; kind: 'vendor' | 'in_house'; stage: Stage; purpose: string | null; model: string | null; vendor: string | null;
  owner_user_id: number | null; owner: string | null; data_classes: string[]; data_notes: string | null; notes: string | null;
  ai_items: ToolRef[]; gateway_routes: RouteRef[]; hosts: HostRef[]; criticality: CritRef | null; use_cases: number; risks: Rollup;
  created_at: string | null; updated_at: string | null;
};
export type SystemBody = {
  name: string; kind: AiSystem['kind']; stage: Stage; purpose: string | null; owner_user_id: number | null; model: string | null;
  vendor: string | null; data_classes: string[]; data_notes: string | null; ai_item_keys: string[]; gateway_route_ids: number[];
  host_ids: number[]; criticality_item_id: number | null; notes: string | null;
};

/** decision: the Help Desk approval (waiting / approved / rejected) or the ticket's own status. */
export type UseCase = {
  ticket_id: number; subject: string; requested_by: string | null; requested_at: string | null; decision: string;
  purpose: string | null; owner: string | null; owner_email: string | null; data_classes: string[]; affected: string | null;
  ai_tools: ToolRef[]; known_risks: boolean | null; risk_notes: string | null; system: { id: number; name: string } | null; risks: Rollup;
};
export type UseCaseForm = { item_id: number; category_id: number | null; service_id: number | null; name: string };

export type AiRisk = {
  id: number; title: string; description: string | null; category: string | null; likelihood: number | null; impact: number | null;
  score: number | null; level: Level | null; owner_user_id: number | null; owner: string | null; mitigation: string | null;
  review_date: string | null; overdue: boolean; status: RiskStatus; system: { id: number; name: string } | null;
  use_case: { ticket_id: number; subject: string | null } | null; source: string; finding_key: string | null; can_delete: boolean;
  created_at: string | null; updated_at: string | null;
};
export type RiskBody = {
  title: string; description: string | null; category: string; likelihood: number; impact: number; owner_user_id: number | null;
  mitigation: string | null; review_date: string | null; status: RiskStatus; system_id: number | null; use_case_ticket_id: number | null;
  finding_key?: string | null;
};
export type Suggestion = {
  finding_key: string; title: string; severity: string; impact: number; likelihood: number; score: number; level: Level;
  findings: number; host_count: number; hosts: string[]; description: string | null; mitigation: string | null;
};

export type Meta = {
  stages: Opt[]; kinds: Opt[]; data_classes: string[]; affected: string[]; risk_categories: string[]; risk_statuses: Opt[];
  users: { id: number; name: string }[]; ai_tools: (ToolRef & { hosts: number })[]; gateway_routes: RouteRef[]; hosts: HostRef[]; criticality: CritRef[];
  systems: { id: number; name: string }[]; usecase_form: UseCaseForm | null; can_manage: boolean;
};

export const QK = {
  meta: ['ai-systems', 'meta'] as const, systems: ['ai-systems', 'systems'] as const, useCases: ['ai-systems', 'use-cases'] as const,
  risks: ['ai-systems', 'risks'] as const, suggested: ['ai-systems', 'suggested'] as const,
};

export const getMeta = async () => (await apiClient.get<Meta>(`${BASE}/meta`)).data;
export const getSystems = async () => (await apiClient.get<{ systems: AiSystem[]; can_manage: boolean }>(`${BASE}/systems`)).data;
export const saveSystem = async ({ id, body }: { id: number | null; body: SystemBody }) =>
  (id == null ? await apiClient.post<AiSystem>(`${BASE}/systems`, body) : await apiClient.put<AiSystem>(`${BASE}/systems/${id}`, body)).data;
export type UsageRow = { requests: number; errors: number; blocked: number; masked: number; tokens_in: number; tokens_out: number; cost_usd: number };
/** The system's gateway calls over `days` (its linked routes only). total is null when it links no route. */
export type SystemUsage = {
  days: number; total: UsageRow | null; routes: (RouteRef & UsageRow)[];
  keys: { name: string; requests: number; cost_usd: number }[]; machines: { id: number | null; label: string; requests: number }[];
};
export const getSystemUsage = async (id: number, days = 30) => (await apiClient.get<SystemUsage>(`${BASE}/systems/${id}/usage`, { params: { days } })).data;
export const deleteSystem = async (id: number) => { await apiClient.delete(`${BASE}/systems/${id}`); };

export const getUseCases = async () =>
  (await apiClient.get<{ use_cases: UseCase[]; form: UseCaseForm | null; can_manage: boolean }>(`${BASE}/use-cases`)).data;
export const linkUseCase = async ({ ticketId, systemId }: { ticketId: number; systemId: number | null }) =>
  (await apiClient.put<UseCase>(`${BASE}/use-cases/${ticketId}/system`, { system_id: systemId })).data;

export const getRisks = async () => (await apiClient.get<{ risks: AiRisk[]; can_manage: boolean }>(`${BASE}/risks`)).data;
export const getSuggested = async () => (await apiClient.get<{ suggestions: Suggestion[] }>(`${BASE}/risks/suggested`)).data;
export const saveRisk = async ({ id, body }: { id: number | null; body: RiskBody }) =>
  (id == null ? await apiClient.post<AiRisk>(`${BASE}/risks`, body) : await apiClient.put<AiRisk>(`${BASE}/risks/${id}`, body)).data;
export const deleteRisk = async (id: number) => { await apiClient.delete(`${BASE}/risks/${id}`); };

export async function downloadRegister() {
  const r = await apiClient.get(`${BASE}/export`, { responseType: 'blob' });
  downloadBlob(`ai-systems-register-${new Date().toISOString().slice(0, 10)}.xlsx`, r.data as Blob);
}

/** The Help Desk "Register an AI use case" form, opened at its details step (the portal wizard reads ?step=&cat=&svc=&item=). */
export const useCaseFormHref = (f: UseCaseForm) =>
  `/helpdesk/portal/request?step=3&cat=${f.category_id != null ? `c${f.category_id}` : ''}&svc=${f.service_id != null ? `s${f.service_id}` : '__general'}&item=item-${f.item_id}`;
/** A discovered AI tool in the IT Asset Inventory AI register. */
export const toolHref = (t: ToolRef) => `/assets?tab=ai&q=${encodeURIComponent(t.name)}`;
export const critHref = (id: number) => `/assets/criticality-assessments?open=ai:${id}`;
export const ticketHref = (id: number) => `/helpdesk/tickets/${id}`;
/** A gateway route on its account tab: CAIVA's own model or your own AI account. */
export const routeHref = (r: RouteRef) => `/ai/gateway?tab=${r.side === 'caiva' ? 'keys' : 'providers'}`;
export const gatewayRequestsHref = '/ai/gateway?tab=activity&view=requests';
/** A PC or server's AI tab, and its AI sessions in AI Observability. */
export const hostAiHref = (id: number) => `/assets/${id}?tab=ai`;
export const hostUsageHref = (id: number) => `/ai/observability?tab=sessions&host=${id}`;
export const hostShadowHref = (id: number) => `/ai/shadow?view=uses&focus=pcs:${id}`;   // unapproved AI on that machine
/** The AI Systems register opened at one system (its search box). */
export const systemHref = (name: string) => `/ai/systems?q=${encodeURIComponent(name)}`;
/** AI Vendors opened at a vendor name (its search box). */
export const vendorHref = (name: string) => `/ai/vendors?q=${encodeURIComponent(name)}`;
