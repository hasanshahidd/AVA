/** AI Observability API (/ai-observability, plan §8.27): types and fetchers. Private file. */
import apiClient from '@/lib/api';

export { errText } from '../gateway/_api';

export type Range = '15m' | '1h' | '24h' | '2d' | '3d' | '7d' | '14d' | '30d' | '60d' | '90d';
export const RANGES = [{ value: '15m', label: '15 min' }, { value: '1h', label: '1 h' }, { value: '24h', label: '24 h' }, { value: '2d', label: '2 days' },
  { value: '3d', label: '3 days' }, { value: '7d', label: '7 days' }, { value: '14d', label: '14 days' }, { value: '30d', label: '30 days' },
  { value: '60d', label: '2 months' }, { value: '90d', label: '3 months' }] as const;
export const RANGE_KEYS: Range[] = RANGES.map((r) => r.value);
/** The PC / App / Model / Source / Stream / Sub-agent filters of the monitoring tabs (unset = all). host_id = the PC's
 *  asset id; app = the app's catalogue key (else its name) on any PC; model = the apps that called that model. */
export type Filters = { host_id?: number; source_id?: number; stream?: string; agent?: string; app?: string; model?: string };
/** A PC the PC filter found (GET /filter-options/pcs): apps = its AI sources. */
export type PcHit = { host_id: number; name: string; ip: string | null; apps: number };
/** The App and Model filters (one PC's, or the estate's), how many PCs there are, and the picked PC. */
export type FilterOptions = { apps: { key: string; label: string; sources: number; pcs: number }[]; models: { model: string; sources: number }[];
  pcs_total: number; pc: PcHit | null };
/** How far a program's history on its PC has been read (bytes); percent null = size not known yet. */
export type SyncProgress = { origin: 'agent' | 'agentless' | null; at: string | null; files: number | null; done: number; total: number; percent: number | null;
  /** bytes of new / last-24-hour history not read yet (null: an agent older than 1.4.4) */
  ahead?: number | null;
  /** older days a user asked for: their size and what is left to read (null until the PC measured them); asked_at / asked_by:
   *  who confirmed it and when; sent_at: when the PC got the request (null: not picked up yet) */
  range?: { since: string; total: number | null; left: number | null; asked_at?: string | null; asked_by?: string | null; sent_at?: string | null } | null;
  /** agent PCs: online, offline (no check-in for 15 min, at = last check-in) or removed (its agent revoked, at = when) */
  pc?: { state: 'online' | 'offline' | 'removed'; at: string | null } };
/** A source sent without a stream-name header is on this stream. */
export const DEFAULT_STREAM = 'default';

export type Source = {
  id: number; label: string; service_name: string; service_version: string | null; agent_name: string | null;
  host_name: string | null; host_ip: string | null; stream: string | null; catalogue_key: string | null;
  host_asset_id: number | null; host_asset_name: string | null; ai_item_ref: string | null; registered: boolean;
  approval: 'approved' | 'rejected' | 'unreviewed' | null; approval_by: string | null; approval_at: string | null;
  budget_usd: number | null; models: string[]; has_traces: boolean; first_seen: string | null; last_seen: string | null;
  month_cost_usd?: number; month_tokens?: number;
  /** auto = the key's allowed hosts; confirmed = an administrator confirmed it. Unlinked: a suggestion, if any. */
  host_link: 'auto' | 'confirmed' | null; host_link_by: string | null; suggested_host_id: number | null;
  suggested_host_name: string | null; key_id: number | null;
  texts_unscanned: number; unscanned_at: string | null;
  /** Sub-agent names (span gen_ai.agent.name) its turns ran in the last 30 days (the /sources list only). */
  agents?: string[];
  sync?: SyncProgress;
};

export type Totals = {
  traces: number; errors: number; error_rate: number; p50_ms: number | null; p95_ms: number | null; cost_usd: number;
  tokens: number; tokens_in: number; tokens_out: number; cache_read?: number; sessions?: number;
  /** Claude Code's active time (seconds) and CLI sessions: null when no source sent those metrics. */
  active_time_s?: number | null; cli_sessions?: number | null;
};
export type Point = {
  t: string; traces: number; errors: number; cost_usd: number; tokens_in: number; tokens_out: number;
  invoke_agent: number; chat: number; execute_tool: number; other: number;
};
export type Insights = {
  range: Range; bucket: 'minute' | 'hour' | 'day'; from: string; to: string; totals: Totals; previous: Totals;
  timeline: { points: Point[]; services: string[]; requests_by_service: Record<string, number | string>[]; errors_by_service: Record<string, number | string>[];
    /** Up to 6 models, then "Other": the keys of cost_by_model / tokens_by_model. */
    models: string[]; cost_by_model: Record<string, number | string>[]; tokens_by_model: Record<string, number | string>[] };
  latency_by_model: { model: string; calls: number; p50_ms: number | null; p90_ms: number | null; p95_ms: number | null; p99_ms: number | null }[];
  by_model: { model: string; spans: number; tokens_in: number; tokens_out: number; cost_usd: number; errors: number }[];
  by_source: { source_id: number | null; label: string; host_name: string | null; ai_item_ref: string | null; host_asset_id: number | null; traces: number; errors: number; cost_usd: number; tokens: number }[];
  health: { key: string; label: string; pct: number | null; hint: string }[];
  sources: Source[]; gateway_included: boolean;
};

/** GET /summary (the AI Overview): usage from turns and the rule hits in the range; counts of distinct sessions,
 *  people (the PC account, else the app's hashed user), PCs and apps. Gateway traffic is not in it. */
export type UsageCounts = { sessions: number; people: number; pcs: number; apps: number; turns: number; tokens: number;
  cost_usd: number; unpriced_turns: number; rule_hits: number; last_day: string | null };
export type UsageSummary = {
  range: Range; from: string; to: string; totals: UsageCounts; previous: UsageCounts;
  apps: (UsageCounts & { key: string; name: string })[];
  people: (UsageCounts & { person: string })[]; people_total: number; sessions_without_person: number;
  pcs: (UsageCounts & { host_asset_id: number; host_name: string | null })[]; pcs_total: number;
  rules: { rule: RuleKey; severity: string; count: number }[];
  days: { day: string; turns: number; tokens: number; cost_usd: number; rule_hits: number;
    by_app: Record<string, { turns: number; tokens: number; cost_usd: number }> }[];
  models: { model: string | null; turns: number; tokens: number; cost_usd: number; unpriced_turns: number }[];
  open_findings: { total: number; by_rule: Partial<Record<RuleKey, number>> };
};

export type SessionRow = {
  id: string; kind: 'telemetry' | 'gateway'; source_id: number | null; source: string | null; host_name: string | null;
  host_asset_id: number | null; ai_item_ref: string | null; user: string | null; session_key: string | null; turns: number;
  errors: number; duration_ms: number | null; tokens_in: number | null; tokens_out: number | null; cost_usd: number | null;
  from_metrics: boolean; status: 'ok' | 'error'; rule_hits: number; started_at: string | null; last_activity: string | null;
  first_message: string | null; content_deleted: boolean; app_tag?: string | null;
  /** The chat's name as the app shows it (or its first prompt); only with text capture on. */
  title?: string | null;
  /** The program's key (its logo). */
  catalogue_key?: string | null;
  /** Characters of the first prompt (sent even when prompt text is not). */
  prompt_length?: number | null;
  /** Read off an AI program's own session files on a host (agent / agentless). */
  host_user?: string | null; file_path?: string | null; project?: string | null; app_version?: string | null;
  origin?: 'agent' | 'agentless' | null; git_branch?: string | null; activity?: SessionActivity | null;
};
/** What the session's tool calls touched, with counts: tools, MCP servers, files, programs run, websites. */
/** reported = the app's own totals (Claude Code: cost_usd, lines_added, lines_removed, api_ms); prs = pull requests it opened. */
export type SessionActivity = Partial<Record<'tools' | 'mcp' | 'files' | 'commands' | 'web' | 'subagents' | 'reported' | 'prs', Record<string, number>>>;

/** One host's AI programs read off their own session files, over a time range (GET /local-usage). */
export type LocalUsageTotals = { sessions: number; turns: number; tokens_in: number; tokens_out: number; cache_read: number; cache_write: number;
  cost_usd: number | null; last_activity: string | null; live: number; rule_hits: number; errors: number; active_ms: number;
  median_turn_ms: number | null; median_first_token_ms: number | null };
export type LocalUsageSession = { id: string; session_key: string; app: string; app_name: string; user: string | null; project: string | null;
  file_path: string | null; app_version: string | null; origin: 'agent' | 'agentless' | null; git_branch: string | null; title?: string | null; files_touched: number;
  commands_run: number; started_at: string | null; last_activity: string | null; live: boolean; turns: number; active_ms: number | null;
  tokens_in: number; tokens_out: number; cache_read: number; cost_usd: number | null; errors: number; rule_hits: number };
export type LocalUsage = {
  host_id: number; live_window_minutes: number; range: { since: string; until: string };
  programs: {
    key: string; name: string; source_id: number; models: string[];
    /** The AI item (catalogue key) this program belongs to. */
    catalogue?: string | null;
    sync: SyncProgress;
    totals: LocalUsageTotals;
  }[];
  /** For the chosen app (or all apps): null when the host has none of them. */
  totals: LocalUsageTotals | null; users: string[]; models: string[]; folders: string[];
  sessions: LocalUsageSession[]; total_sessions: number; offset: number; limit: number;
};
/** key omitted = every app on the host; since / until are ISO (UTC). */
export type LocalUsageParams = { key?: string; since?: string; until?: string; host_user?: string; offset?: number; limit?: number };

/** A page of a session as a chat (GET /sessions/{id}/conversation). */
/** role 'event' = a message no person typed (a background task finished, another AI session, a system notice). */
/** One line of a chat, in the order it happened (at: when; null on lines stored before times were kept, then by storage order).
 * agent: on a sub-agent's own lines, that sub-agent's id; on the parent's Agent/Task tool_output, the id it started (look it up in ChatPage.agents).
 * A 'prompt' after the AI already worked in the same turn was typed by the person while the AI was working.
 * 'event': not typed by a person (a background task's notice, another session's or a sub-agent's message, a system notice). */
export type ChatItem = { id: number; role: 'prompt' | 'thinking' | 'reply' | 'tool_input' | 'tool_output' | 'event'; text: string; truncated: boolean;
  secrets_masked: number; pii_masked: boolean; span_id: string | null; tool: string | null; tool_status: 'ok' | 'error' | null; tool_ms: number | null;
  at?: string | null; agent?: string | null };
/** A sub-agent's own timeline: the task it was given (first 'prompt'), its steps and its final report (last 'reply'). */
export type SubAgent = { id: string; items: ChatItem[] };
/** idx is the prompt's number in the whole session (whatever the filter); duration_ms is its active time. */
export type ChatTurn = { id: number; idx: number; /** the person's prompt number; null: begun by a background task or another session */
  prompt_no?: number | null; by_person?: boolean; started_at: string | null; ended_at: string | null; duration_ms: number; first_token_ms: number | null;
  model: string | null; tokens_in: number; tokens_out: number; cache_read: number; cache_write: number; cost_usd: number | null; status: 'ok' | 'error';
  errors: number; rule_hits: number; tool_calls: number; tools_used: { name: string; count: number }[]; items: ChatItem[];
  /** time the AI spent thinking before it answered (when the app's file shows it) */
  thinking_ms?: number | null };
export type ChatPage = { total: number; turns_in_session: number; offset: number; can_read_content: boolean; content_deleted: boolean; turns: ChatTurn[];
  /** the sub-agents the shown turns started, by id */
  agents?: Record<string, SubAgent> };
/** since / until ISO (UTC); q = text search (administrators only). */
export type ChatParams = { offset: number; limit?: number; since?: string; until?: string; only?: 'errors' | 'rule_hits'; q?: string;
  /** the last page (the most recent turns); the answer's offset says where it starts */
  tail?: boolean };
/** One tool call of a session (GET /sessions/{id}/calls/{call_id}, administrators): its input and result, the sub-agent
 *  it started, and the turn it is in (turn_idx: the turn's number in the whole session). 404: not read yet. */
export type ChatCall = { call_id: string; tool: string | null; status: 'ok' | 'error' | null; duration_ms: number | null; started_at: string | null;
  turn_idx: number | null; items: ChatItem[]; agent: SubAgent | null };
export type SessionPage = {
  rows: SessionRow[]; total: number; page: number; page_size: number; sources: Source[]; capture_text: boolean; can_read_content: boolean;
};

export type Step = {
  span_id: string; parent_span_id: string | null; kind: 'invoke_agent' | 'chat' | 'execute_tool' | 'other'; name: string;
  offset_ms: number; duration_ms: number; model: string | null; provider: string | null; agent_name: string | null;
  tool_name: string | null; tokens_in: number | null; tokens_out: number | null; cache_read: number | null; cache_write: number | null;
  cost_usd: number | null; cost_source: string | null; status: 'ok' | 'error'; error_type: string | null;
};
export type Evaluation = { job_id: number; at: string; judge_model: string; passed: boolean | null;
  metrics: Record<string, { status: string; score: number | null; passed: boolean | null; reason: string | null; error: string | null; label?: string | null }> };
export type Turn = {
  id: number | string; idx: number; trace_id: string | null; started_at: string | null; duration_ms: number; model: string | null;
  spans: number; tool_calls: number; tokens_in: number | null; tokens_out: number | null; cache_read: number | null;
  cache_write: number | null; cost_usd: number | null; status: 'ok' | 'error'; errors: number; rule_hits: number;
  has_content: boolean; prompt_length?: number | null; /** false: begun by a background task or another session */ by_person?: boolean; review_status: 'queued' | 'reviewed' | null;
  review: { label?: string | null; score?: number | null; scores?: Record<string, ScoreValue> | null; note?: string | null; by?: string; at?: string } | null;
  evaluation: Evaluation | null; steps?: Step[]; gateway_request_id?: number;
};
export type RuleKey = 'model_allowlist' | 'risky_tool' | 'data_leak' | 'budget' | 'unscanned' | 'ai_service';
export type RuleHit = {
  id: number; rule: RuleKey; severity: string; source_id: number | null; session_id: number | null; turn_id: number | null;
  span_id: string | null; host_asset_id: number | null; ai_item_ref: string | null; subject: string; detail: string;
  vuln_id: string | null; created_at: string; finding_id?: number | null; finding_status?: string | null;
  source?: string | null; host_name?: string | null;
};
/** Rule hits summed per rule and severity: on which prompts (session numbers) and the findings (vuln ids) raised. */
/** A job the AI started in the background (a command or a sub-agent): when it began and ended, and the turns where it
 *  began and where its finish notice arrived. title is null for people who don't read the text. */
export type BackgroundTask = { id: string; kind: 'command' | 'agent'; name: string; title: string | null; started_at: string | null;
  ended_at: string | null; duration_ms: number | null; status: 'running' | 'done' | 'failed' | 'stopped' | 'unknown';
  started_turn_idx: number | null; finished_turn_idx: number | null; agent_id: string | null;
  /** what the finish notice said about the result (administrators) */
  summary?: string | null;
  /** the tool call that launched it (its span id; older servers: the task id is that span id) and the chat line of its
   *  finish notice */
  started_span_id?: string | null; finished_item_id?: number | null };
export type RuleHitGroup = { rule: RuleKey; severity: string; count: number; turns: number[]; findings: string[]; first_at: string | null; detail: string };
export type SessionDetail = {
  session: SessionRow; source: Source | null; can_read_content: boolean; turns: Turn[]; rule_hits: RuleHit[]; rule_hit_groups?: RuleHitGroup[];
  cards: { turns: number; errors: number; error_rate: number; duration_avg_ms: number | null; duration_max_ms: number | null;
    duration_total_ms: number; cost_usd: number | null; tokens_in: number | null; tokens_out: number | null; cache_read: number;
    cache_write: number; cache_share: number | null };
  ribbon: { turn_id: number | string; idx: number; cost_usd: number | null; duration_ms: number; tokens: number; status: 'ok' | 'error' }[];
  hotspots: { tools: { tool: string; calls: number; total_ms: number; errors: number }[]; cost: Turn[]; slowest: Turn[] };
};
export type TurnContent = {
  status: 'available' | 'restricted' | 'deleted' | 'not_captured'; deleted_by?: string | null; deleted_at?: string | null;
  items: { span_id: string; role: 'prompt' | 'reply' | 'tool_input' | 'tool_output'; text: string; truncated: boolean; secrets_masked: number; pii_masked: boolean }[];
};

export type GraphNode = { id: string; kind: 'agent' | 'subagent' | 'model' | 'tool'; label: string; calls: number; errors: number;
  source_id?: number; ai_item_ref?: string | null; host_asset_id?: number | null; host_name?: string | null; gateway?: boolean };
export type GraphEdge = { source: string; target: string; count: number; errors: number; total_ms: number; tokens: number };
export type Graph = { range: Range; nodes: GraphNode[]; edges: GraphEdge[] };
export type AgentBehaviour = {
  id: string; label: string; kind: 'agent' | 'subagent'; source_id: number; turns: number; tool_calls: number; tool_errors: number; model_calls: number;
  loops: number; loop_turns: number[]; max_tools_in_turn: number; avg_tools_per_turn: number; tool_error_rate: number;
  tool_preferences: { tool: string; calls: number; share: number }[]; failure_patterns: { pattern: string; count: number }[];
};

export type Rules = {
  model_allowlist: { enabled: boolean; models: string[] }; risky_tools: { enabled: boolean; tools: string[] };
  data_leak: { enabled: boolean }; budget: { enabled: boolean; usd_per_month: number | null };
  ai_service: { enabled: boolean; approved: string[] };
};
export type SettingsBody = { capture_text: boolean; pii_mask: boolean; retention_days: number; payload_retention_days: number; rules: Rules };
export type Settings = SettingsBody & { can_edit: boolean; fixed: {
  retention_min_days: number; retention_max_days: number; payload_retention_min_days: number; payload_retention_max_days: number;
  text_cap_kb: number; secrets_always_masked: boolean; default_rpm: number; max_body_mb: number; risky_tools_default: string[];
  ai_services: { key: string; name: string }[] } };

export type IngestKey = { id: number; name: string; prefix: string; last4: string; rpm_limit: number; allowed_hosts: string[]; state: 'active' | 'revoked';
  revoked_at: string | null; last_used_at: string | null; created_at: string | null };
export type Guide = { key: string; name: string; env: Record<string, string>; note: string; gen_ai: boolean; kind: 'env' | 'settings' };
export type Onboarding = { endpoint: string; paths: Record<'traces' | 'logs' | 'metrics', string>; placeholder: string;
  active_keys: number; guides: Guide[]; auth: string[]; stream_header: string };

export type FeedKind = 'error' | 'slow' | 'expensive' | 'rule' | 'evaluation';
export const FEED_LABEL: Record<FeedKind, string> = { error: 'Errors', slow: 'Slow', expensive: 'Expensive', rule: 'Rule hits', evaluation: 'Failed evaluation' };
export type Discovery = { range: Range; kind: FeedKind | null; thresholds: { slow_ms: number; expensive_usd: number | null }; total: number;
  rows: (Turn & { session_id: number; source: string | null; source_id: number; reasons: { kind: string; label: string }[] })[] };
export type ReviewRow = Turn & { session_id: number; source_id: number; source: string | null };
export type ScoreValue = number | boolean | string;
/** What a reviewer fills in: the review label and 0-10 score, or an LLM Evaluations scorer (numeric 0-1, pass / fail, a label). */
export type ScoreConfig = { key: string; name: string; score_type: 'numeric' | 'boolean' | 'category'; categories?: string[]; healthy?: string[];
  min?: number; max?: number; threshold?: number; direction?: 'higher' | 'lower' };
export type ReviewQueue = { id: number; name: string; general: boolean; score_configs: string[]; dataset_id: number | null;
  auto_feed: FeedKind[]; queued: number; reviewed: number };
export type ReviewQueues = { queues: ReviewQueue[]; configs: ScoreConfig[]; feed_kinds: FeedKind[]; can_edit: boolean };
export type ReviewPage = { rows: ReviewRow[]; queue: ReviewQueue; configs: ScoreConfig[]; can_edit: boolean };
export type Quality = { range: Range; bucket: 'minute' | 'hour' | 'day'; job_id: number | null;
  points: ({ t: string; scored: number; passed: number; failed: number } & Record<string, number | string>)[];
  scorers: { key: string; name: string; scored: number }[]; jobs: { id: number; name: string }[];
  totals: { scored: number; passed: number; failed: number; pass_rate: number | null } };
export type EvalJob = { id: number; name: string; enabled: boolean; source_id: number | null; judge_connection_id: number;
  judge_model: string; scorers: string[]; sample_pct: number; max_turns_per_run: number; max_usd_per_day: number;
  spent_today_usd: number; last_run_at: string | null;
  last_result: { scored: number; passed: number; failed: number; skipped: number; errors: number; cost_usd: number; stopped: string | null } | null };
export type EvalJobs = { jobs: EvalJob[]; can_edit: boolean; scorers: { key: string; name: string; kind: string }[];
  connections: { id: number; name: string; provider: string; models: string[] }[]; limits: { max_turns_per_run: number; max_usd_per_day: number } };

const B = '/ai-observability';
export const QK = {
  insights: (r: Range, f: Filters) => ['ai-obs', 'insights', r, f] as const,
  sessions: (p: Record<string, unknown>) => ['ai-obs', 'sessions', p] as const,
  session: (id: string) => ['ai-obs', 'session', id] as const,
  content: (id: number | string) => ['ai-obs', 'content', id] as const,
  localUsage: (hostId: number, p: LocalUsageParams) => ['ai-obs', 'local-usage', hostId, p] as const,
  chat: (id: string, p: ChatParams) => ['ai-obs', 'chat', id, p] as const,
  chatFeed: (id: string, p: Omit<ChatParams, 'offset'> & { start: number | null }) => ['ai-obs', 'chat-feed', id, p] as const,
  call: (id: string, callId: string) => ['ai-obs', 'call', id, callId] as const,
  background: (id: string) => ['ai-obs', 'background', id] as const,
  graph: (r: Range, f: Filters) => ['ai-obs', 'graph', r, f] as const,
  behaviour: (r: Range, f: Filters) => ['ai-obs', 'behaviour', r, f] as const,
  sources: ['ai-obs', 'sources'] as const,
  waitingPcs: ['ai-obs', 'waiting-pcs'] as const,
  filterOptions: (hostId: number | null, stream: string) => ['ai-obs', 'filter-options', hostId, stream] as const,
  pcs: (text: string, stream: string) => ['ai-obs', 'filter-pcs', text, stream] as const,
  settings: ['ai-obs', 'settings'] as const,
  evidence: (r: string, rule: string) => ['ai-obs', 'evidence', r, rule] as const,
  keys: ['ai-obs', 'keys'] as const,
  onboarding: ['ai-obs', 'onboarding'] as const,
  discovery: (r: Range, kind?: string, f: Filters = {}) => ['ai-obs', 'discovery', r, kind ?? '', f] as const,
  review: (s: string, queueId?: number | null) => ['ai-obs', 'review', s, queueId ?? null] as const,
  queues: ['ai-obs', 'review-queues'] as const,
  quality: (r: Range, job: number | null) => ['ai-obs', 'quality', r, job] as const,
  jobs: ['ai-obs', 'eval-jobs'] as const,
};

const get = async <T>(path: string, params?: Record<string, unknown>) => (await apiClient.get<T>(`${B}${path}`, { params })).data;
export const getInsights = (range: Range, f: Filters) => get<Insights>('/insights', { range, ...f });
export const getSummary = (range: Range) => get<UsageSummary>('/summary', { range });
export const summaryKey = (r: Range) => ['ai-obs', 'summary', r] as const;
export const getSessions = (p: Record<string, unknown>) => get<SessionPage>('/sessions', p);
export const getSession = (id: string) => get<SessionDetail>(`/sessions/${encodeURIComponent(id)}`);
export const getContent = (turnId: number | string) => get<TurnContent>(`/turns/${turnId}/content`);
export const getLocalUsage = (hostId: number, p: LocalUsageParams) => get<LocalUsage>('/local-usage', { host_id: hostId, ...p });
export const CHAT_PAGE = 20;
export const getChat = (sessionId: string, p: ChatParams) =>
  get<ChatPage>(`/sessions/${encodeURIComponent(sessionId)}/conversation`, { limit: CHAT_PAGE, ...p });
/** A task title some readers stored as the launch call's raw input ('{"description": "Audit…", …}'): its description. */
export const plainTitle = (title: string | null): string | null => {
  if (!title?.trimStart().startsWith('{')) return title;
  try {
    const o = JSON.parse(title) as Record<string, unknown>;
    const d = o.description ?? o.title ?? o.name;
    return typeof d === 'string' && d.trim() ? d : null;
  } catch {
    // a cut-off JSON title: its description by pattern, else none (shown as "title hidden")
    return /"description"\s*:\s*"([^"]+)"/.exec(title)?.[1] ?? null;
  }
};
export const getBackground = async (sessionId: string) => {
  const r = await get<{ tasks: BackgroundTask[] }>(`/sessions/${encodeURIComponent(sessionId)}/background`);
  return { ...r, tasks: r.tasks.map((t) => ({ ...t, title: plainTitle(t.title) })) };
};
export const getCall = (sessionId: string, callId: string) =>
  get<ChatCall>(`/sessions/${encodeURIComponent(sessionId)}/calls/${encodeURIComponent(callId)}`);
/** Deletes one chat line's captured text for good (a re-read never brings it back); 404: already gone. Administrators. */
export const deleteChatItem = async (sessionId: string, itemId: number) =>
  (await apiClient.delete<{ deleted: number }>(`${B}/sessions/${encodeURIComponent(sessionId)}/items/${itemId}`)).data;
/** What POST /read-older asked of each PC: the apps asked, the apps already all read, and a note. */
export type ReadOlderPc = { host_id: number; host_name: string | null; origin: 'agent' | 'agentless' | null; apps: string[]; all_read: string[]; note: string | null };
/** After the user confirms: the PCs (all, one host, or one source) read their AI history back to since. Administrators. */
export const readOlder = async (body: { since: string; host_id?: number; source_id?: number }) =>
  (await apiClient.post<{ since: string; pcs: ReadOlderPc[] }>(`${B}/read-older`, body)).data;
export const stopReadOlder = async (body: { host_id?: number; source_id?: number }) =>
  (await apiClient.post<{ stopped: number }>(`${B}/read-older/stop`, body)).data;
export const getGraph = (range: Range, f: Filters) => get<Graph>('/graph', { range, ...f });
export const getBehaviour = (range: Range, f: Filters) =>
  get<{ range: Range; agents: AgentBehaviour[] }>('/behaviour', { range, ...f });
export const getSources = () => get<{ sources: Source[]; can_edit: boolean }>('/sources');
/** PCs whose new agent checks in but has sent no AI history yet. */
export type WaitingPc = { host_id: number; name: string; installed_at: string | null; agent_version: string | null };
export const getWaitingPcs = () => get<{ pcs: WaitingPc[] }>('/waiting-pcs');
export const getFilterOptions = (hostId: number | null, stream: string) =>
  get<FilterOptions>('/filter-options', { host_id: hostId ?? undefined, stream: stream || undefined });
export const searchPcs = (text: string, stream: string) =>
  get<{ total: number; rows: PcHit[] }>('/filter-options/pcs', { q: text || undefined, stream: stream || undefined });
export const getSettings = () => get<Settings>('/settings');
export const getEvidence = (range: string, rule: string) =>
  get<{ rows: RuleHit[]; total: number; by_rule: Record<string, number>; can_edit: boolean }>('/evidence', { range: range || undefined, rule: rule || undefined });
export const getKeys = () => get<{ keys: IngestKey[]; can_edit: boolean }>('/keys');
export const getOnboarding = () => get<Onboarding>('/onboarding');
export const getDiscovery = (range: Range, kind?: FeedKind | null, f: Filters = {}) =>
  get<Discovery>('/discovery', { range, kind: kind || undefined, host_id: f.host_id, source_id: f.source_id });
export const getReview = (status: 'queued' | 'reviewed', queueId?: number | null) => get<ReviewPage>('/review', { status, queue_id: queueId ?? undefined });
export const getQueues = () => get<ReviewQueues>('/review-queues');
export const getQuality = (range: Range, jobId: number | null) => get<Quality>('/quality', { range, job_id: jobId ?? undefined });
export const getJobs = () => get<EvalJobs>('/eval-jobs');

export const putSettings = async (body: SettingsBody) => (await apiClient.put<Settings>(`${B}/settings`, body)).data;
export const putSource = async (id: number, body: { approval?: string; budget_usd?: number }) =>
  (await apiClient.put<Source>(`${B}/sources/${id}`, body)).data;
export const createKey = async (name: string, rpm_limit: number | null, allowed_hosts: string[]) =>
  (await apiClient.post<IngestKey & { key: string }>(`${B}/keys`, { name, rpm_limit, allowed_hosts })).data;
export const confirmHost = async (id: number, host_asset_id?: number) =>
  (await apiClient.post<Source & { findings_written: number }>(`${B}/sources/${id}/confirm-host`, { host_asset_id })).data;
export const revokeKey = async (id: number) => (await apiClient.post<IngestKey>(`${B}/keys/${id}/revoke`)).data;
export const deleteSession = async (id: string, level: 'content' | 'session') =>
  (await apiClient.delete<{ deleted: number }>(`${B}/sessions/${id}`, { params: { level } })).data;
export const reviewTurn = async (id: number, body: { action: 'queue' | 'done' | 'clear'; queue_id?: number | null; label?: string | null; score?: number | null;
  scores?: Record<string, ScoreValue>; note?: string | null }) =>
  (await apiClient.post<Turn & { dataset: { dataset_name: string; version: number } | null; dataset_note: string | null }>(`${B}/turns/${id}/review`, body)).data;
export const saveQueue = async (id: number | null, body: { name: string; score_configs: string[]; dataset_id: number | null; auto_feed: FeedKind[] }) =>
  (id ? await apiClient.put<ReviewQueue>(`${B}/review-queues/${id}`, body) : await apiClient.post<ReviewQueue>(`${B}/review-queues`, body)).data;
export const deleteQueue = async (id: number) => (await apiClient.delete<{ deleted: number; moved: number }>(`${B}/review-queues/${id}`)).data;
export const sessionToReview = async (id: string, queue_id: number) =>
  (await apiClient.post<{ queued: number; skipped: number; queue: string }>(`${B}/sessions/${id}/review`, { queue_id })).data;
export const evaluateSession = async (id: string, job_id: number, scorer: string | null) =>
  (await apiClient.post<{ queued: boolean; turns: number }>(`${B}/sessions/${id}/evaluate`, { job_id, scorer })).data;
export const turnToDataset = async (id: number, body: { dataset_id?: number; new_name?: string }) =>
  (await apiClient.post<{ dataset_id: number; dataset_name: string; version: number; items: number }>(`${B}/turns/${id}/dataset`, body)).data;
export const saveJob = async (id: number | null, body: Record<string, unknown>) =>
  (id ? await apiClient.put<EvalJob>(`${B}/eval-jobs/${id}`, body) : await apiClient.post<EvalJob>(`${B}/eval-jobs`, body)).data;
export const deleteJob = async (id: number) => (await apiClient.delete(`${B}/eval-jobs/${id}`)).data;
export const runJob = async (id: number) => (await apiClient.post(`${B}/eval-jobs/${id}/run`)).data;
/** A finding raised by a rule becomes a Help Desk ticket the same way as every other finding (Vulnerabilities > Create ticket). */
export const ticketFor = async (findingId: number) =>
  (await apiClient.post<{ created?: boolean; ticket?: string; external_ticket_id?: string }>(`/vuln-management/vulnerabilities/${findingId}/push-to-itsm`)).data;

export const RULE_LABEL: Record<RuleKey, string> = {
  model_allowlist: 'Model outside the allow-list', risky_tool: 'Risky tool on a sensitive host',
  data_leak: 'Secret or personal data', budget: 'Over the monthly budget', unscanned: 'Content not scanned (budget)',
  ai_service: 'AI service not approved (network)',
};
export const aiItemHref = (ref: string | null | undefined) => (ref ? `/assets?tab=ai&ai.pick=${encodeURIComponent(ref)}` : null);
export const hostHref = (id: number | null | undefined) => (id ? `/assets/${id}` : null);
