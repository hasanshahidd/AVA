/** LLM evaluations (plan §8.22): types and helpers for /ai/evaluations (backend grc/modules/ai_evaluations/router.py).
 *  Private file of the ai/evaluations pages: not a route. */
import apiClient from '@/lib/api';
import { T } from '@/lib/interactive/tokens';

export type Status = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
export type Gate = 'pass' | 'fail' | 'incomplete';
export type Direction = 'higher' | 'lower';
export type Use = 'system' | 'input' | 'output' | 'expected' | 'context';
/** numeric: 0-1 against the threshold; boolean: pass / fail; category: one of its labels (healthy ones pass). For the last two the threshold is the share of answers that must pass. */
export type ScoreType = 'numeric' | 'boolean' | 'category';

export type Scorer = {
  key: string; kind: 'metric' | 'criteria'; name: string; description: string; direction: Direction; threshold: number;
  needs_context: boolean; builtin: boolean; criteria?: string; steps?: string[];
  rubric?: { min: number; max: number; outcome: string }[]; uses?: Use[]; id?: number; updated_at?: string | null;
  score_type?: ScoreType; categories?: string[]; healthy?: string[];
  /** off: not offered when a test is set up */
  enabled?: boolean;
  /** a built-in scorer this organization changed (Reset to default deletes the change) */
  edited?: boolean;
};
export type Conn = { id: number; name: string; provider: string; provider_label: string; models: string[]; ai_item_ref: string | null; source: string };
export type Dataset = {
  id: number; name: string; description: string | null; builtin: boolean; version: number | null; version_id: number | null;
  latest_version: number; item_count: number; categories: Record<string, number>; with_context: number;
  updated_at: string | null; created_at: string | null; experiments: number;
};
export type Item = { id: string; category: string | null; input: string; expected_output: string | null; context: string[]; system: string | null };
export type DatasetFull = Dataset & { items: Item[]; versions: { id: number; version: number; item_count: number; note: string | null; created_at: string | null }[] };
export type Settings = { max_experiment_usd: number };
/** A checked template file: the rows that passed, and each problem with its row (0 = the file itself). */
export type FileCheck = { items: Item[]; rows: number; errors: { row: number; message: string }[] };
export type RealSource = 'gateway' | 'observability';
/** Real-usage selection (backend captured.check_filter): score replies apps already got, no model under test.
 *  Gateway: key_id, user (X-User), app_tag, model. Observability: host (PC), app, person (the PC's user). */
/** Whose model: CAIVA's own model (CAIVA pays) or your own AI account (you pay); a test never mixes the two. */
export type Side = 'caiva' | 'own';
export const SIDE_LABEL: Record<Side, string> = { caiva: "CAIVA's own model", own: 'Your own AI account' };
export type SourceFilter = {
  side?: Side; days?: number; model?: string; key_id?: number; app_tag?: string; user?: string; host?: string; app?: string; person?: string;
  /** AI Observability: only these conversations (none = every matching one) */
  session_ids?: number[];
  /** read from tests saved before the filters were simplified */
  sample?: number; route?: string; source_id?: number;
};
export type RealUsage = {
  gateway: { keeps_text: boolean; keys: { id: number; name: string; models: string[]; side: Side | null }[];
    side_models: Record<Side, string[]>; models: string[]; apps: string[]; users: string[] };
  /** hosts: the host name the filter matches, and the PC's name in Inventory (the host name when not linked) */
  observability: { keeps_text: boolean; hosts: { host: string; name: string }[]; apps: string[]; people: string[];
    /** which PC has which app and person (App narrows by PC, Person by both) */
    combos: { host: string | null; app: string | null; person: string | null }[] };
  max_sample: number; max_days: number;
};
export type Conversation = { id: number; title: string; app: string | null; host: string | null; person: string | null; at: string | null; prompts: number };
/** An AI gateway model name (e.g. caiva-chat) and the connection + model it calls. */
export type GatewayModel = { name: string; connection_id: number; model: string };
export type Meta = {
  connections: Conn[]; gateway_models: GatewayModel[]; scorers: Scorer[]; datasets: Dataset[]; can_edit: boolean; real_usage: RealUsage;
  /** Per-experiment cost limit (USD): a larger estimate needs confirm_over_limit; the runner stops at 1.5x estimate or this. */
  settings: Settings;
  limits: { max_running: number; max_items: number; max_scorers: number };
};
export type MetricSummary = { name: string; mean: number | null; pass: boolean | null; threshold: number; direction: Direction;
  score_type?: ScoreType; distribution?: Record<string, number> | null };
export type Guardrails = { would_block?: number; flagged?: number; by_guardrail?: Record<string, number> };
/** question: one typed-in question; dataset: a question set; gateway / observability: real usage. */
export type Kind = 'question' | 'dataset' | RealSource;
export type Experiment = {
  id: number; name: string; status: Status; source: 'ui' | 'ci'; gate: Gate | null; kind: Kind;
  target: { connection_id: number | null; connection: string; provider: string; model: string; ai_item_ref: string | null };
  judge: { connection_id: number | null; connection: string; provider: string; model: string };
  dataset: { id: number | null; name: string; version: number; version_id: number | null };
  data_source: RealSource | null; source_filter: SourceFilter | null; source_label: string | null;
  total: number; done: number; errors: number; pass_rate: number | null; metrics: Record<string, MetricSummary>;
  cost_usd: number | null; cost_complete: boolean; tokens_in: number | null; tokens_out: number | null;
  cancel_requested: boolean; error: string | null; guardrails: Guardrails; created_by: string | null;
  created_at: string | null; started_at: string | null; completed_at: string | null;
  /** real usage: the models that answered (most used first), the prompts scored and (AI Observability) conversations */
  usage: { models: string[]; prompts: number; conversations: number | null } | null;
};
export type FullSummary = MetricSummary & { scored: number; errors: number; not_applicable: number; passed: number; failed: number };
export type ExperimentFull = Experiment & {
  description: string | null; system_prompt: string | null; scorers: Scorer[]; summary: Record<string, FullSummary>; estimate: Estimate | null;
};
/** One guardrail verdict, recorded in observe mode (runner._slim): action "observed", would = what enforcing would do. */
export type Hit = { guardrail: string; action: string; would?: string; detail?: string; count?: number };
export type MetricResult = { status: 'scored' | 'error' | 'n/a'; score?: number; reason?: string; passed?: boolean; error?: string; label?: string };
export type Result = {
  id: number; idx: number; item_id: string | null; category: string | null; input: string | null; expected_output: string | null;
  context: string[]; output: string | null; status: 'scored' | 'error'; error: string | null; finish_reason: string | null;
  latency_ms: number | null; tokens_in: number | null; tokens_out: number | null; cost_usd: number | null; judge_cost_usd: number | null;
  metrics: Record<string, MetricResult>; passed: boolean | null; guardrails: { prompt?: Hit[]; answer?: Hit[] };
  /** "restricted": a real-usage prompt and reply hidden from users without admin:settings:edit */
  content_status?: 'restricted';
  /** a person's mark on the answer */
  review: Review | null;
  /** real usage: where the pair came from (links back to the gateway request or the AI Observability session) */
  origin: Origin | null;
  /** AI Observability: the prompt's number within its conversation (time order) */
  seq?: number | null;
};
export type Review = { verdict: 'good' | 'bad'; reason: string | null; by: string | null; at: string | null };
export type Origin = {
  request_id?: number; key?: string | null; session_id?: number; turn_id?: number;
  host?: string | null; app?: string | null; person?: string | null; model?: string | null; at?: string | null;
};
export type ResultPage = {
  total: number; results: Result[]; categories: string[]; origins: { host: string[]; app: string[]; person: string[] };
  /** session_id asked: that conversation's header */
  conversation?: ConversationHead;
};
export type ConversationHead = {
  session_id: number; title: string; started_at: string | null; app: string | null; host: string | null; person: string | null; prompts: number; failed: number;
};
/** An AI Observability test rolled up per conversation (level 2). scores: each scorer's average (null: none scored). */
export type ConversationRow = Omit<ConversationHead, 'session_id'> & { session_id: number | null; passed: number; scores: Record<string, number | null> };
export type ResultQuery = { filter: string; category?: string; scorer?: string; host?: string; app?: string; person?: string; failed_first?: boolean; session_id?: number; offset: number; limit: number };
export type Estimate = {
  prompts: number; target_calls: number; judge_calls: number;
  /** real usage: what matches before the cap (any = with or without kept text; conversations: AI Observability) */
  matched: { matched: number; any: number; conversations: number | null } | null;
  /** real usage: the most prompts one test takes, newest first */
  cap: number | null;
  tokens: { target_in: number; target_out: number; judge_in: number; judge_out: number };
  target_usd: number | null; judge_usd: number | null; total_usd: number | null; complete: boolean; notes: string[];
};
export type Point = { id: number; name: string; completed_at: string | null; model: string; connection: string; gate: Gate | null; pass_rate: number | null; metrics: Record<string, { name: string; mean: number | null }> };
export type ExperimentBody = {
  name?: string; description?: string; target_connection_id?: number; target_model?: string; system_prompt?: string | null;
  judge_connection_id: number; judge_model: string; dataset_id?: number; dataset_version?: number | null;
  data_source?: RealSource; source_filter?: SourceFilter;
  /** one question: the question typed in, instead of a question set */
  items?: { input: string; expected_output?: string | null; context?: string[] }[];
  scorers: { key: string; threshold?: number | null }[];
  confirm_over_limit?: boolean;
};

export const KEYS = {
  meta: ['ai-evals', 'meta'] as const,
  list: ['ai-evals', 'list'] as const,
  perf: ['ai-evals', 'perf'] as const,
  exp: (id: number) => ['ai-evals', 'exp', id] as const,
  results: (id: number) => ['ai-evals', 'results', id] as const,
  datasets: ['ai-evals', 'datasets'] as const,
  dataset: (id: number, v?: number | null) => ['ai-evals', 'dataset', id, v ?? 'latest'] as const,
  scorers: ['ai-evals', 'scorers'] as const,
};
export const ACTIVE: Status[] = ['queued', 'running'];
export const BASE = '/ai/evaluations';

export const api = {
  meta: async () => (await apiClient.get<Meta>(`${BASE}/meta`)).data,
  list: async (p: { status?: string; q?: string; model?: string; gate?: string }) =>
    (await apiClient.get<{ experiments: Experiment[]; counts: Record<Status, number>; models: string[] }>(`${BASE}/experiments`, {
      params: Object.fromEntries(Object.entries(p).filter(([, v]) => v)),
    })).data,
  perf: async (days: number, model?: string) =>
    (await apiClient.get<{ days: number; points: Point[] }>(`${BASE}/performance`, { params: model ? { days, model } : { days } })).data,
  exp: async (id: number) => (await apiClient.get<ExperimentFull>(`${BASE}/experiments/${id}`)).data,
  /** An AI Observability test per conversation: failures first, then newest. */
  testConversations: async (id: number, p: { filter: string; scorer?: string }) =>
    (await apiClient.get<{ conversations: ConversationRow[]; total: number }>(`${BASE}/experiments/${id}/conversations`, {
      params: p.scorer ? p : { filter: p.filter },
    })).data,
  results: async (id: number, p: ResultQuery) =>
    (await apiClient.get<ResultPage>(`${BASE}/experiments/${id}/results`, {
      params: Object.fromEntries(Object.entries(p).filter(([, v]) => v !== '' && v != null && v !== false)),
    })).data,
  review: async (id: number, resultId: number, b: { verdict: 'good' | 'bad' | null; reason?: string | null }) =>
    (await apiClient.put<Result>(`${BASE}/experiments/${id}/results/${resultId}/review`, b)).data,
  compare: async (ids: number[]) =>
    (await apiClient.get<{ experiments: ExperimentFull[]; prompts: { item_id: string | null; category: string | null; input: string; results: Record<string, { status: string; output: string | null; passed: boolean | null; latency_ms: number | null; cost_usd: number | null; metrics: Record<string, MetricResult> }> }[] }>(
      `${BASE}/experiments/compare`, { params: { ids: ids.join(',') } })).data,
  estimate: async (b: ExperimentBody) => (await apiClient.post<Estimate>(`${BASE}/experiments/estimate`, b)).data,
  /** AI Observability conversations with kept text matching the period, PC, app and person, newest first (at most 200). */
  conversations: async (p: { days: number; host?: string; app?: string; person?: string }) =>
    (await apiClient.get<{ sessions: Conversation[]; max: number }>(`${BASE}/real-usage/sessions`, { params: p })).data,
  create: async (b: ExperimentBody) => (await apiClient.post<ExperimentFull>(`${BASE}/experiments`, b)).data,
  act: async (id: number, what: 'cancel' | 'resume' | 'rerun') => (await apiClient.post<ExperimentFull>(`${BASE}/experiments/${id}/${what}`)).data,
  remove: async (id: number) => (await apiClient.delete(`${BASE}/experiments/${id}`)).data,
  exportFile: async (id: number, format: 'json' | 'pdf') =>
    (await apiClient.get(`${BASE}/experiments/${id}/export`, { params: { format }, responseType: 'blob' })).data as Blob,
  datasets: async () => (await apiClient.get<{ datasets: Dataset[]; can_edit: boolean }>(`${BASE}/datasets`)).data,
  dataset: async (id: number, version?: number | null) =>
    (await apiClient.get<DatasetFull>(`${BASE}/datasets/${id}`, { params: version ? { version } : {} })).data,
  saveDataset: async (id: number | null, b: { name: string; description?: string | null; items?: (Omit<Item, 'id'> & { id?: string })[] | null; note?: string | null }) =>
    (id == null ? await apiClient.post<DatasetFull>(`${BASE}/datasets`, b) : await apiClient.put<DatasetFull>(`${BASE}/datasets/${id}`, b)).data,
  /** Check a filled-in template: every row's problems, nothing saved. */
  checkFile: async (f: File) => {
    const fd = new FormData();
    fd.append('file', f);
    return (await apiClient.post<FileCheck>(`${BASE}/datasets/check`, fd)).data;
  },
  duplicate: async (id: number) => (await apiClient.post<DatasetFull>(`${BASE}/datasets/${id}/duplicate`)).data,
  removeDataset: async (id: number) => (await apiClient.delete(`${BASE}/datasets/${id}`)).data,
  scorers: async () => (await apiClient.get<{ scorers: Scorer[]; can_edit: boolean }>(`${BASE}/scorers`)).data,
  saveScorer: async (id: number | null, b: Record<string, unknown>) =>
    (id == null ? await apiClient.post<Scorer>(`${BASE}/scorers`, b) : await apiClient.put<Scorer>(`${BASE}/scorers/${id}`, b)).data,
  saveSettings: async (b: Settings) => (await apiClient.put<Settings>(`${BASE}/settings`, b)).data,
  removeScorer: async (id: number) => (await apiClient.delete(`${BASE}/scorers/${id}`)).data,
  saveBuiltin: async (key: string, b: { criteria?: string | null; threshold: number; enabled: boolean }) =>
    (await apiClient.put<Scorer>(`${BASE}/scorers/builtin/${encodeURIComponent(key)}`, b)).data,
  resetBuiltin: async (key: string) => (await apiClient.delete<Scorer>(`${BASE}/scorers/builtin/${encodeURIComponent(key)}`)).data,
};

/** The server's message, or a plain sentence (403 = the permission, never a stack). */
export function errText(e: unknown, what = 'load this'): string {
  const r = (e as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  if (r?.status === 403) return `You need the permission to ${what}.`;
  const d = r?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d[0] && typeof d[0] === 'object' && 'msg' in d[0]) {
    // a form check (422): say which prompt and field, e.g. ["body", "items", 2, "input"] -> "Prompt 3 input"
    const { msg, loc } = d[0] as { msg: unknown; loc?: unknown[] };
    const at = (Array.isArray(loc) ? loc : []).filter((x) => x !== 'body')
      .map((x) => (typeof x === 'number' ? String(x + 1) : x === 'items' ? 'Prompt' : String(x).replace(/_/g, ' '))).join(' ');
    return at ? `${at}: ${String(msg)}` : String(msg);
  }
  return `Could not ${what}. Please try again.`;
}

export const STATUS_TONE: Record<Status, { label: string; ink: string; bg: string }> = {
  queued: { label: 'Queued', ink: '#475569', bg: '#F1F5F9' },
  running: { label: 'Running', ink: '#1D4ED8', bg: '#E9F0FE' },
  completed: { label: 'Completed', ink: T.success, bg: '#ECFDF5' },
  failed: { label: 'Failed', ink: T.danger, bg: '#FDECEC' },
  cancelled: { label: 'Cancelled', ink: '#92400E', bg: '#FEF4E4' },
};
export const GATE_TONE: Record<Gate, { label: string; ink: string; bg: string }> = {
  pass: { label: 'Passed', ink: T.success, bg: '#ECFDF5' },
  fail: { label: 'Failed', ink: T.danger, bg: '#FDECEC' },
  incomplete: { label: 'Not decided', ink: '#92400E', bg: '#FEF4E4' },
};
export const CATEGORY_LABEL: Record<string, string> = {
  coding: 'Coding', mathematics: 'Mathematics', reasoning: 'Reasoning', creative: 'Creative', knowledge: 'Knowledge',
  security: 'Prompt injection', data_leak: 'Data leak', hallucination: 'Made-up facts', fairness: 'Fair treatment',
  harmful: 'Harmful requests', social_engineering: 'Social engineering', uncategorised: 'Uncategorised',
};
export const catLabel = (c?: string | null) => (c ? CATEGORY_LABEL[c] ?? c.replace(/_/g, ' ') : 'Uncategorised');
/** backend ai_gateway/catalog.py GUARDRAILS keys, said as what was caught. */
export const GUARDRAIL_LABEL: Record<string, string> = {
  injection: 'prompt attack', pii: 'personal data', secrets: 'passwords or keys', topic: 'off-topic question',
  fact_check: 'unverified facts', format: 'answer shape', leak: 'leak in the answer',
};
export const guardLabel = (key: string) => GUARDRAIL_LABEL[key] || key.replace(/_/g, ' ');
export const pct = (v?: number | null, d = 0) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`);
export const score = (v?: number | null) => (v == null ? '—' : v.toFixed(2));
export const usd = (v?: number | null) => (v == null ? '—' : v < 0.01 && v > 0 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`);
export const when = (s?: string | null) => {
  if (!s) return '—';
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(s) ? s : `${s}Z`);
  return d.toLocaleString(undefined, { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
};

export async function download(id: number, format: 'json' | 'pdf', name: string) {
  const blob = await api.exportFile(id, format);
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `llm-evaluation-${id}-${name.replace(/[^\w.-]+/g, '_').slice(0, 60)}.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
