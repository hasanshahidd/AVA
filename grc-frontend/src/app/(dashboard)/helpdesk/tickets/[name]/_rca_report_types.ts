// The incident report's shapes (port of Avacom incident-report/model/types.ts): its templates, versions,
// stored fields and the facts read from the ticket.

export type ReportStatus = "draft" | "in_review" | "approved";
export type ReportStage = "initial" | "final";
export type FieldKind = "text" | "long" | "number" | "money" | "date" | "datetime" | "choice" | "multi" | "actions";
export type FactBlock =
  | "incident" | "times" | "services" | "technical_impact" | "cause" | "hypotheses" | "findings" | "related"
  | "blind_spots" | "timeline" | "fix" | "deliveries" | "signoff";

export interface TemplateField {
  key: string; label: string; kind: FieldKind; help: string; required: ReportStage[]; choices: string[];
  ai: boolean; mask_emails: boolean; unit: string;
}
export interface TemplateSection { key: string; title: string; intro: string; facts: FactBlock[]; fields: TemplateField[] }
export interface ReportTemplate {
  key: string; name: string; audience: string; stages: ReportStage[];
  guidance: Partial<Record<ReportStage, string>>;
  due: Partial<Record<ReportStage, { hours: number; basis: string }>>;
  disclaimer: string; sources: { title: string; url: string }[]; sections: TemplateSection[];
}

export interface PreventiveAction { action: string; owner: string; due: string; status: "open" | "in progress" | "done" }
export type FieldValue = string | number | string[] | PreventiveAction[];
export interface StoredField {
  value: FieldValue; origin: "person" | "ai" | "accepted"; by: string; at: string;
  model?: string | null; accepted_by?: string; accepted_at?: string;
}

export interface Facts {
  read_at: string;
  incident: {
    id: string; number: number | null; name: string; summary: string; severity: string | null; status: string;
    services: string[]; sources: string[]; hosts: string[]; alerts_count: number;
    started_at: string | null; opened_at: string | null; acknowledged_at: string | null; acknowledged_by: string | null;
    resolved_at: string | null; resolved_by: string | null;
    cancelled_at?: string | null;  // r10: ended Cancelled / Rejected, without a resolution
  };
  durations: { to_acknowledge_s: number | null; to_resolve_s: number | null; outage_s: number | null };
  rca: {
    title: string; finished_at: string | null; model: string | null; category: string | null; component: string | null;
    cause: string; confidence: "high" | "medium" | "low" | null; claimed_confidence: "high" | "medium" | "low" | null;
    confidence_basis: string[]; supported: boolean;
    hypotheses: { statement: string; status: "confirmed" | "likely" | "ruled_out" }[];
    findings: string[]; impact: string;
    related: { name: string; reason: string; incident_id: string | null }[];
    blind_spots: { area: string; text: string }[];
  } | null;
  fix: {
    status: string; prepared_by: string; prepared_at: string | null; edited_by: string[];
    decided_by: string | null; decided_at: string | null; comment: string | null; change_ticket: string | null;
    audit_trail: string;
    steps: { number: number; action: string; host: string; status: string; done_by: string | null; finished_at: string | null; simulated: boolean }[];
  } | null;
  deliveries: { route: string; channel: string; status: string; sent_by: string; sent_at: string | null; trigger: string; reference: string | null }[];
  timeline: { at: string; event: string; source: "incident" | "rca" | "fix" | "delivery" }[];
  masked: Record<string, number>;
}

export interface ReportVersionSummary {
  version: number; template: string; stage: ReportStage; status: ReportStatus; created_by: string; created_at: string;
  submitted_by: string | null; approved_by: string | null; approved_at: string | null;
}
export interface ReportVersion extends ReportVersionSummary {
  id: string; incident_id: string; facts: Facts; facts_at: string; fields: Record<string, StoredField>; revision: number;
  updated_by: string | null; updated_at: string; editors: string[]; submitted_at: string | null; review_comment: string | null;
  approved_digest: string | null; ai_meta: { model?: string; drafted_at?: string; requested_by?: string; fields?: string[] } | null;
  missing: string[]; unreviewed: string[]; authors: string[]; four_eyes: boolean;
}
export interface IncidentReportAnswer {
  latest: ReportVersion | null; versions: ReportVersionSummary[]; templates: ReportTemplate[]; ai_available: boolean;
}
