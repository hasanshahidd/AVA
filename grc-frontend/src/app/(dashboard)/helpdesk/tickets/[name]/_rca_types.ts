// Shapes the Help Desk RCA API returns (backend helpdesk_native/rca/router.py), ported from Avacom's
// avacom-ui features/incidents/{incident-analysis,incident-memory,incident-report,fault-map}/model/types.ts.

export type VerifiedCounts = { yes: number; no: number; unknown: number };
export type ConfidenceLevel = "high" | "medium" | "low";

export interface EvidenceSource {
  provider_id: string;
  provider_type: string;
  name: string | null;
  status: "ok" | "error" | "timeout";
  records: number;
  truncated: boolean;
  error: string | null;
}

export interface EvidenceAlert {
  id: string; name: string; severity: string; status: string; source: string[];
  service: string | null; host: string | null; user: string | null;
  started: string | null; last_received: string | null; count: number; fingerprint: string | null; description: string;
}

export interface EvidencePattern {
  id: string; template: string; count: number; first_seen: string; last_seen: string;
  sources: string[]; modules?: string[]; hosts: string[]; services: string[]; users: string[];
  severity: string | null; verified: VerifiedCounts; examples: string[];
}

export interface EvidenceSeries {
  id: string; source: string; module?: string; host: string | null; service: string | null;
  metric: string; unit: string | null; count: number;
  first: { at: string; value: number }; last: { at: string; value: number };
  min: { at: string; value: number }; max: { at: string; value: number };
  threshold: number | null; crossed_at: string | null; trend: number[]; severity: string | null; verified: VerifiedCounts;
}

export interface EvidenceRecord {
  id: string; pattern: string; timestamp: string; source: string; module?: string; provider_id: string | null;
  message: string; host: string | null; service: string | null; user: string | null; severity: string | null;
  category: string | null; action: string | null; outcome: string | null; attributes: Record<string, unknown>;
  tamper_evident: boolean; verified: boolean | null; verified_at: string | null;
}

interface OnsetBase {
  id: string; evidence: string; at: string; until: string; module: string;
  host: string | null; service: string | null; size: number; before_window: boolean;
}
export interface MetricOnset extends OnsetBase {
  kind: "threshold" | "change"; metric: string; unit: string | null; baseline: number | null;
  peak: number; peak_at: string | null; threshold: number | null; crossed_at: string | null;
}
export interface PatternOnset extends OnsetBase {
  kind: "new pattern" | "more frequent"; severity: string | null; count: number;
}
export type CorrelationOnset = MetricOnset | PatternOnset;

export interface CorrelationStep { onset: string; after: string | null; why: string | null; lag_s: number | null }
export interface CorrelationChain {
  id: string; score: number; parts: { earliest: number; alerts: number; upstream: number; size: number };
  root: string; steps: CorrelationStep[]; more_steps?: number; evidence: string[]; explains: string[]; alerts: number;
}
export interface Correlation {
  baseline: {
    day: { start: string; end: string; records: number };
    hour: { start: string; end: string; records: number };
    reference: "day" | "hour" | null;
  } | null;
  max_lead_minutes?: number;
  topology_services?: number;
  onsets: CorrelationOnset[];
  chains: CorrelationChain[];
}

export interface Lead { id: string; hint_id: string; kind: "hint" | "answer"; text: string; question?: string; at: string }

export interface LookedAt {
  id: string; round: number; tool: string; status: "ok" | "refused" | "failed" | "skipped" | "repeat"; records: number;
  arguments?: Record<string, unknown>; reason?: string; evidence?: string[]; note?: string;
}

export interface EvidenceBundle {
  version: number;
  collected_at: string;
  window: { start: string; end: string } | null;
  entities: { hosts: string[]; services: string[]; users: string[] };
  sources: EvidenceSource[];
  notes: string[];
  alerts: EvidenceAlert[];
  patterns: EvidencePattern[];
  records: EvidenceRecord[];
  metrics?: EvidenceSeries[];
  correlation?: Correlation;
  leads?: Lead[];
  drilldown?: { rounds: number; calls: LookedAt[]; stopped: string | null; notes: string[]; fetched_hidden?: boolean };
  stats: {
    records: number; records_kept: number; patterns: number; patterns_kept: number; alerts: number;
    verified: VerifiedCounts; masked?: Record<string, number>;
  };
}

export interface CitedClaim { citations: string[]; supported: boolean; verified: boolean | null }

export interface CorrelationReview extends CitedClaim {
  id: string; verdict: "confirmed" | "partly" | "rejected"; reason: string;
}
export interface CauseChainStep extends CitedClaim {
  onset: string | null; event: string; why: string; at: string | null; host: string | null; service: string | null;
}
export interface CauseChain extends CitedClaim {
  id: string; hypothesis: string | null; reason: string; steps: CauseChainStep[]; explains: string[];
}

export interface ConfidenceReason { code: string; limit: ConfidenceLevel | null; text: string; ids?: string[] }
export interface ConfidenceBasis {
  supports: ConfidenceLevel;
  kinds: ("alerts" | "metrics" | "logs")[];
  ruled_out: string[];
  leading: string | null;
  confirmed_by?: string[];
  other_confirmed?: string[];
  open?: string[];
  contradicted_by: string[];
  drilldown: string[];
  reasons: ConfidenceReason[];
}

export type HypothesisStatus = "confirmed" | "likely" | "ruled_out";
export interface Hypothesis {
  id: string; statement: string; status: HypothesisStatus; evidence_for: string[]; evidence_against: string[];
  leads?: string[]; rests_on_leads?: boolean; claimed_status?: HypothesisStatus;
}

export interface LeadReview extends CitedClaim {
  id: string; lead: string; kind: Lead["kind"]; verdict: "confirmed" | "contradicted" | "unchecked";
  claimed_verdict?: "confirmed" | "contradicted"; reason: string; hypothesis: string | null;
}
export interface OncallQuestion { id: string; question: string; why: string; hypothesis: string | null }

export const BLIND_SPOT_AREAS = ["logs", "metrics", "changes", "topology", "traces", "other"] as const;
export interface BlindSpot { area: (typeof BLIND_SPOT_AREAS)[number]; text: string; by: "code" | "ai" }

export interface FixStepSuggestion extends CitedClaim {
  action: string; kind: "command" | "configuration" | "hardware" | "escalation" | "verification";
  command: string; host?: string; risk: "low" | "medium" | "high";
}

export interface RcaReport {
  title: string;
  summary: string;
  category?: string;
  component?: string;
  probable_cause: CitedClaim & {
    statement: string; confidence: ConfidenceLevel; confidence_reason: string;
    claimed_confidence?: ConfidenceLevel; hypothesis?: string | null; confidence_basis?: ConfidenceBasis;
  };
  timeline: (CitedClaim & { time: string; event: string })[];
  findings: (CitedClaim & { claim: string })[];
  impact: string;
  fix_steps: FixStepSuggestion[];
  correlation_review?: CorrelationReview[];
  cause_chains?: CauseChain[];
  owner: { team: string; reason: string };
  related_incidents: { id: string; incident_id: string; name: string | null; reason: string }[];
  gaps: string[];
  hypotheses?: Hypothesis[];
  blind_spots?: BlindSpot[];
  looked_at?: LookedAt[];
  looked_at_reduced?: boolean;
  lead_review?: LeadReview[];
  oncall_questions?: OncallQuestion[];
}

export interface RcaReportMeta {
  model: string; generated_at: string; input_chars: number; left_out: string[];
  redactions: Record<string, number>; citations_dropped: string[];
  past_incidents: { id: string; incident_id: string; name: string | null }[];
  usage: { prompt_tokens: number | null; completion_tokens: number | null };
  record_filled?: Record<string, string>; // rd-rca-kb D4: what approving wrote into the Problem record
}

export type AnalysisTrigger = "incident_created" | "incident_changed" | "manual";
export interface ReanalysisChange { kind: "new_alert_type" | "escalated" | "reopened"; text: string; at: string }

export interface IncidentAnalysis {
  id: string; incident_id: string; status: "running" | "done" | "failed"; trigger: AnalysisTrigger;
  requested_by: string | null; created_at: string; finished_at: string | null; alerts_count: number;
  evidence: EvidenceBundle | null; error: string | null; report: RcaReport | null; report_meta: RcaReportMeta | null;
  report_error: string | null; reason?: { text: string; changes: ReanalysisChange[] } | null; same_as?: string | null;
  // an RCA is a draft until an agent approves it (POST /rca/{id}/approve)
  approved_by?: string | null; approved_at?: string | null; approved_root_cause?: string | null;
}

export interface RcaSwitches { rca_auto_major: boolean; rca_fixes: boolean; rca_drilldown: boolean; rca_ai_chains: boolean; rca_reanalyse_auto: boolean }

export interface RcaAnswer {
  analysis: IncidentAnalysis | null;
  incident_alerts_count: number;
  newer_evidence: string[]; // what the ticket gained since the latest finished analysis started
  ai_configured: boolean;
  switches: RcaSwitches;
}

export interface AnalysisRun {
  id: string; status: "running" | "done" | "failed"; trigger: AnalysisTrigger; requested_by: string | null;
  created_at: string; finished_at: string | null; alerts_count: number; reason: string | null; title: string | null;
  cause: string | null; confidence: ConfidenceLevel | null; same_as: string | null; sent_to: string[];
}
export interface AnalysisHistory {
  runs: AnalysisRun[];
  pending: { due_at: string; reason: string; changes: ReanalysisChange[] } | null;
}

export interface IncidentHint {
  id: string; text: string; question: string | null; question_id: string | null; analysis_id: string | null;
  created_by: string; created_at: string;
}
export const MAX_HINT_CHARS = 500;

// ── fix plan (avacom/rca/fix.py) ────────────────────────────────────────────
export interface FixStep {
  number: number; action: string; kind: string; risk: "low" | "medium" | "high"; citations: string[];
  command: string; host: string; original_command: string; original_host: string; edited: boolean;
  runner: { kind: "ssh" | "simulated"; label: string } | null; manual_reason: string | null;
  status: "pending" | "running" | "done" | "failed"; exit_code: number | null; output: string | null;
  started_at: string | null; finished_at: string | null; done_by: string | null;
}
export type FixStatus = "proposed" | "approved" | "running" | "waiting" | "done" | "failed" | "rejected" | "aborted";
export interface IncidentFix {
  id: string; incident_id: string; analysis_id: string | null; created_at: string; requested_by: string;
  status: FixStatus; steps: FixStep[]; revision: number; editors: string[] | null;
  decided_by: string | null; decided_at: string | null; decision_comment: string | null; change_ticket: string | null;
  finished_at: string | null; error: string | null; four_eyes: boolean; interrupted: boolean;
}

// ── memory: similar past incidents and the resolution (avacom/memory) ───────
export type RcaVerdict = "right" | "partly" | "wrong";
export type ResolvedBy = "fix" | "manual" | "self";
export interface Choice { key: string; label: string; description?: string }
export interface FixChoice { fix_id: string; status: string; prepared_at: string; steps: number; first_step: string | null }
export interface Resolution {
  episode_id: string; cause_category: string | null; note: string | null; rca_verdict: RcaVerdict | null;
  resolved_by: ResolvedBy | null; fix_id: string | null; problem_shape: string; recorded_by: string | null;
  recorded_at: string | null; forgotten: boolean;
}
export interface ResolutionAnswer {
  incident_id: string; status: string; resolution: Resolution | null;
  rca: { title: string | null; cause: string | null; confidence: string | null } | null;
  fixes: FixChoice[];
  options: { causes: Choice[]; verdicts: Choice[]; resolved_by: Choice[]; shapes: string[] };
}
export interface ResolutionIn {
  cause_category: string | null; note: string | null; rca_verdict: RcaVerdict | null;
  resolved_by: ResolvedBy | null; fix_id: string | null;
}
export interface EpisodeFix {
  fix_id: string; status: string; outcome: string; failed_step: number | null;
  steps: { number: number; action: string; command: string; host: string; status: string }[];
  change_ticket: string | null; finished_at: string | null;
}
export interface SimilarIncident {
  incident_id: string; name: string | null; resolved_at: string | null; services: string[]; episode_id: string | null;
  problem_shape: string | null; problem_summary: string | null; cause_category: string | null; cause_label: string | null;
  note: string | null; rca_cause: string | null; rca_verdict: RcaVerdict | null; resolved_by: ResolvedBy | null;
  fix_outcome: string | null; fixes: EpisodeFix[]; mttr_s: number | null;
  similarity: { score: number; relevance: number; text: number; structure: number; reasons: string[] };
}
export interface PlaybookItem { text: string; episodes: string[]; worked?: number; tried?: number }
export interface Playbook {
  id: string; kind: "shape" | "cause"; key: string; title: string;
  body: { summary: string; common_causes: PlaybookItem[]; steps: PlaybookItem[]; anti_patterns: PlaybookItem[] };
  episode_ids: string[]; written_by: "ai" | "code"; model: string | null; generated_at: string | null;
  error: string | null; edited: boolean; edited_by: string | null; edited_at: string | null; stale: boolean;
}
export interface SimilarAnswer { items: SimilarIncident[]; playbooks: Playbook[]; embeddings: boolean }

// ── fault map brief (avacom/rca/fault_map) ──────────────────────────────────
export type ComponentState = "root_cause" | "affected" | "ruled_out" | "uninvolved";
export interface MapComponent {
  id: string; name: string; kind: "host" | "service"; service: string | null; module: string; state: ComponentState;
  reason: string; fault: { name: string; label: string } | null; alerts: { id: string | null; name: string }[]; alerts_count: number;
}
export interface MapModule { name: string; state: ComponentState; components: MapComponent[] }
export interface FaultMap {
  analysis_id: string | null;
  outcome: "root_cause" | "no_fault" | "undetermined" | "unplaced" | "not_analyzed";
  system: { name: string; kind: string };
  modules: MapModule[];
  edges: { source: string; target: string; kind: "depends_on" | "named_in_evidence" }[];
  root: string | null;
  suspected: boolean;
  topology: boolean;
  hidden_components: number;
  brief: {
    component: string; what: string; why: string[]; cause: string; confidence: ConfidenceLevel; reason: string;
    fix: { action: string; kind: string; risk: string; host: string }[]; fix_steps: number;
    owner: { team: string; reason: string };
  } | null;
}
