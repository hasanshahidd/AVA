/** AI vendors API (/ai/vendors, backend modules/ai_vendors): types, labels and fetchers for the Vendors tab. Private file. */
import apiClient from '@/lib/api';

export type Trains = 'no' | 'opt_out' | 'yes' | 'unknown';
export type ContractStatus = 'none' | 'in_progress' | 'signed' | 'ended';
export type DpaStatus = 'none' | 'requested' | 'signed';
export type Rating = 'low' | 'medium' | 'high' | 'critical';
export type ReviewState = 'never' | 'overdue' | 'due_soon' | 'ok';
export type Answer = 'yes' | 'no' | 'partly' | 'unknown';

export type Vendor = {
  id: number; vendor_id: number; name: string; provider: string | null; website: string | null;
  description: string | null; notes: string | null; data_location: string[]; trains_on_data: Trains;
  contract: { status: ContractStatus; start: string | null; end: string | null };
  dpa: { status: DpaStatus; signed_on: string | null; expires_on: string | null; current: boolean };
  certifications: string[]; risk_rating: Rating | null; risk_score: number | null;
  review: { next: string | null; state: ReviewState; every_days: number; last: string | null };
  /** review not overdue and a signed DPA in date */
  ready: boolean;
  used_by: { tools: number; pcs: number; caiva_accounts: number; own_accounts: number };
};
export type Summary = { total: number; ready: number; review_overdue: number; never_reviewed: number; without_dpa: number; high_risk: number };
export type VendorList = { vendors: Vendor[]; summary: Summary; providers: string[]; can_manage: boolean };
export type Account = { id: number; name: string; service: string; kind: 'caiva' | 'own'; models: string[] };
export type VendorDetail = Vendor & {
  tools: { key: string; name: string; category: string; pcs: number }[];
  /** never mixed: CAIVA's own model (CAIVA's key and bill) and the organization's own accounts (its key, its bill) */
  accounts: { caiva: Account[]; own: Account[] };
  contracts: { id: number; reference: string; title: string; status: string }[];
  systems: { id: number; name: string; stage: string }[] | null; systems_available: boolean;
  assessments: { id: number; version: number; completed_at: string | null; score: number | null; rating: Rating | null; findings: number }[];
  answers: Record<string, { answer: Answer; note?: string }>;
};
export type Question = { id: string; area: string; text: string; good: 'yes' | 'no'; weight: number };

export const QK = { list: ['ai-vendors'] as const, one: (id: number) => ['ai-vendors', id] as const, questions: ['ai-vendors', 'questionnaire'] as const };

export const getVendors = async () => (await apiClient.get<VendorList>('/ai/vendors')).data;
export const getVendor = async (id: number) => (await apiClient.get<VendorDetail>(`/ai/vendors/${id}`)).data;
export const getQuestions = async () => (await apiClient.get<{ questions: Question[] }>('/ai/vendors/questionnaire')).data.questions;
export const saveVendor = async (id: number, body: Record<string, unknown>) => (await apiClient.patch<VendorDetail>(`/ai/vendors/${id}`, body)).data;
export const addVendor = async (body: { name: string; provider?: string | null; website?: string | null }) =>
  (await apiClient.post<VendorDetail>('/ai/vendors', body)).data;
export const removeVendor = async (id: number) => { await apiClient.delete(`/ai/vendors/${id}`); };
export const assessVendor = async (id: number, answers: VendorDetail['answers']) =>
  (await apiClient.post<VendorDetail>(`/ai/vendors/${id}/assessments`, { answers })).data;

export const TRAINS: Record<Trains, string> = { no: 'No', opt_out: 'Yes, unless we opt out', yes: 'Yes', unknown: 'Not checked yet' };
export const CONTRACT: Record<ContractStatus, string> = { none: 'No contract', in_progress: 'Being agreed', signed: 'Signed', ended: 'Ended' };
export const DPA: Record<DpaStatus, string> = { none: 'None', requested: 'Asked for', signed: 'Signed' };
export const RATING: Record<Rating, string> = { low: 'Low', medium: 'Medium', high: 'High', critical: 'Critical' };
export const ANSWER: Record<Answer, string> = { yes: 'Yes', no: 'No', partly: 'Partly', unknown: "Don't know" };
export const COMMON_CERTS = ['ISO/IEC 27001', 'ISO/IEC 27701', 'ISO/IEC 42001', 'SOC 2 Type II', 'CSA STAR', 'PCI DSS'];
