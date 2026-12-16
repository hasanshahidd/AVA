'use client';

/**
 * One AI item (the register's side panel and the host's AI tab), as a story a reviewer reads top-down:
 *   1. header: logo, vendor · category · version, the PC, how it was found, who uses it; risk, status chips and the
 *      decision with its reason or conditions ("Review in AI Observability": decisions are made there); actions
 *   2. why it matters: only what was seen (open port, MCP shell, data to a cloud, rule hits), and the open findings
 *   3. usage: key figures, the 3 latest sessions, all of them in AI Observability (AiUsage.tsx)
 *   4. technical details, folded: risk factors, data handling, network, models, MCP servers, cloud resources, model
 *      connections + evaluations + gateway traffic (AiActivity.tsx), governance and the collectors that saw it.
 * A part with no data is left out rather than shown empty.
 * Also the small shared pieces: the "AI" badge, approval chip, exposure cell, risk chip.
 */
import { useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, ChevronRight, Info, Loader2, PlugZap } from 'lucide-react';
import { TrackSoftware } from '@/components/assets/TrackSoftware';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { FindingsTotal } from '@/components/interactive/FindingsNum';
import { usePermissions } from '@/hooks/usePermissions';
import { assetsApi } from '@/lib/api';
import { AiActivitySections } from './AiActivity';
import { PcBlockStatus } from './AiApprovalDialog';
import { AiUsageSection, useAiUsage } from './AiUsage';
import {
  AI_FINDING_FAMILY, aiItem, aiItemKey, aiPcBlocks, aiPcBlocksKey, aiTrackEntry, APPROVAL_LABEL, approvalApplies, catLabel, FACTORS, fmtWhen,
  hostSoftware, hostSoftwareKey, isGatewayRow, isLoopback, reviewHref, riskBand, SOURCE_HELP, SOURCE_LABEL, testApplies,
  type AiApprovalStatus, type AiCloudResource, type AiItem, type AiModelEvaluation, type AiServiceSection, type AiSource,
} from './aiApi';

const CHIP = 'inline-flex items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold';
const MUTED = 'text-[#94A3B8]';
const TONE: Record<AiApprovalStatus, string> = {
  approved: 'bg-[#E7F5EE] text-[#1F7A54]', approved_with_conditions: 'bg-[#E9F1FB] text-[#2E63A8]',
  rejected: 'bg-[#FBEAEA] text-[#B23A3A]', unreviewed: 'bg-[#FBF2DF] text-[#9A6410]',
};
const EXPOSED_HELP = 'Exposed: its API listens on a network interface, not only on this machine (loopback), so other machines can reach it. Most local model servers have no login.';

/** The small "AI" mark on a software entry the AI catalogue recognises. */
export function AiBadge({ title }: { title?: string }) {
  return <span data-ai-badge className={`${CHIP} ml-1.5 bg-[#EEEBFA] text-[#6A54C9]`} title={title ?? 'Recognised as an AI tool: see the AI tab'}>AI</span>;
}

export function ApprovalChip({ status, conditions }: { status?: AiApprovalStatus | null; conditions?: string | null }) {
  const s = status ?? 'unreviewed';
  return <span data-ai-approval-status={s} className={`${CHIP} ${TONE[s]}`} title={conditions ? `${s === 'rejected' ? 'Reason' : 'Conditions'}: ${conditions}` : undefined}>{APPROVAL_LABEL[s]}</span>;
}

/** The approval state of a row: the chip, or "Not needed" where a decision changes nothing (a library, model file,
 *  MCP config or GPU on a host). A real decision on such a row (e.g. an approved gateway route) is still shown. */
export function AiApprovalState({ r }: { r: Pick<AiItem, 'approval' | 'needs_approval' | 'sources' | 'category'> }) {
  const s = r.approval?.status ?? 'unreviewed';
  if (!approvalApplies(r) && s === 'unreviewed') {
    return <span className={`${CHIP} bg-[#F1F4F6] text-[#64748B]`} data-ai-approval-status="not_needed"
      title="No approval needed: libraries, model files, MCP configs and GPUs are facts about a host, not tools someone chose to use. An AI library used in a code repository is approved on that repository's row.">Not needed</span>;
  }
  return <ApprovalChip status={s} conditions={r.approval?.conditions} />;
}

/** Risk 0-100 in Risk Posture's bands. */
export function RiskChip({ score, big = false }: { score?: number | null; big?: boolean }) {
  if (score == null) return <span className={MUTED}>—</span>;
  const b = riskBand(score);
  return (
    <span data-ai-risk={b.key} title={`AI risk ${Math.round(score)} of 100: ${b.label}. Open the item for the factors behind it.`}
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full font-semibold tabular-nums ${big ? 'px-2.5 py-[2px] text-[12px]' : 'px-2 py-[1px] text-[10.5px]'}`}
      style={{ background: b.bg, color: b.ink }}>
      {Math.round(score)}<span className="font-medium opacity-80">{b.label}</span>
    </span>
  );
}

/** Ports with their bind address; a non-loopback bind on an AI API is flagged as reachable from the network. */
export function ExposureCell({ r }: { r: Pick<AiItem, 'listen' | 'exposed'> }) {
  if (!r.listen?.length) return <span className={MUTED}>not listening</span>;
  return (
    <span className="flex flex-wrap items-center gap-1">
      {r.listen.map((l) => (
        <span key={`${l.bind}:${l.port}`} className={`font-mono text-[11px] ${isLoopback(l.bind) ? 'text-[#64748B]' : 'font-semibold text-[#B23A3A]'}`}
          title={isLoopback(l.bind) ? 'Loopback: only this machine can reach it' : 'Bound to a network interface: other machines can reach it'}>{l.bind}:{l.port}</span>
      ))}
      {r.exposed && <span className={`${CHIP} bg-[#FBEAEA] text-[#B23A3A]`} title={EXPOSED_HELP}>Exposed</span>}
    </span>
  );
}

/** Where to decide on a tool: approving and rejecting live in AI Observability > AI tools (one decision per tool for
 *  the whole organization, with per-PC exceptions). Here: a link to that tool's row ("Review" in a dense table). */
export function AiApprovalButtons({ r, compact = false }: {
  r: { key: string; name: string; approval?: AiItem['approval'] | null; host_asset_id?: number | null; host_name?: string | null };
  canEdit?: boolean; compact?: boolean;
}) {
  const decided = !!r.approval?.status && r.approval.status !== 'unreviewed';
  return (
    <Link href={reviewHref(r.key)} onClick={(e) => e.stopPropagation()} data-ai-review={r.key}
      title={`${decided ? 'Change the decision on' : 'Approve or reject'} ${r.name} in AI Observability > AI tools`}
      className={`inline-flex items-center gap-1 whitespace-nowrap font-semibold text-[#005B96] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] ${compact ? 'text-[10.5px]' : 'text-[12px]'}`}>
      {compact ? (decided ? 'Change' : 'Review') : 'Review in AI Observability'}<ArrowRight className={compact ? 'h-3 w-3' : 'h-3.5 w-3.5'} aria-hidden />
    </Link>
  );
}

/** "Track as asset" for an AI item: the existing TrackSoftware flow, sent the host's own software row (aiTrackEntry).
 * When the item doesn't name that row, the host's detected software is read (only for an untracked item the
 * user may track; cached per host). A gateway route has no host, so nothing to track. */
export function AiTrack({ r, canTrack, onTracked }: { r: AiItem; canTrack: boolean; onTracked?: () => void }) {
  const gw = isGatewayRow(r);
  const need = !gw && !r.tracked_asset_id && canTrack && r.software_key === undefined;
  const sw = useQuery({ queryKey: hostSoftwareKey(r.host_asset_id), queryFn: () => hostSoftware(r.host_asset_id), enabled: need, staleTime: 60_000 });
  if (gw) return <span className={`text-[11.5px] ${MUTED}`} title="A gateway route has no host to track it on">Not applicable</span>;
  if (need && sw.isLoading) return <Loader2 className="h-3.5 w-3.5 animate-spin text-[#94A3B8]" aria-label="Reading the host's software" />;
  const e = aiTrackEntry(r, sw.data?.inventory);
  return <TrackSoftware t={{ hostId: r.host_asset_id, hostName: r.host_name, ...e, trackedAssetId: r.tracked_asset_id }} canTrack={canTrack} onDone={onTracked} />;
}

/* ─── layout pieces ───────────────────────────────────────────────────────── */

export function Tip({ text }: { text: string }) {
  return (
    <span tabIndex={0} role="img" aria-label={text} title={text} className="inline-grid cursor-help place-items-center rounded-full text-[#94A3B8] outline-none hover:text-[#005B96] focus-visible:text-[#005B96]">
      <Info className="h-3 w-3" aria-hidden />
    </span>
  );
}

function Section({ title, tip, children, k }: { title: ReactNode; tip?: string; children: ReactNode; k: string }) {
  return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block={k} aria-label={typeof title === 'string' ? title : k}>
      <h3 className="m-0 mb-1 flex items-center gap-1 text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B]">{title}{tip && <Tip text={tip} />}</h3>
      {children}
    </section>
  );
}

function KV({ k, children, tip }: { k: string; children: ReactNode; tip?: string }) {
  return (
    <div className="flex justify-between gap-3 border-b border-[#F4F6F8] py-[5px] text-[12px] last:border-b-0">
      <span className="flex shrink-0 items-center gap-1 text-[#64748B]">{k}{tip && <Tip text={tip} />}</span>
      <span className="min-w-0 text-right font-medium text-[#0F172A]" style={{ overflowWrap: 'anywhere' }}>{children}</span>
    </div>
  );
}

const Empty = ({ children }: { children: ReactNode }) => <p className={`m-0 text-[12px] ${MUTED}`}>{children}</p>;

const fmtSize = (b: number | null | undefined) => (b == null ? '' : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`);
const LEVEL_LABEL: Record<string, string> = { mission_critical: 'Mission critical', high: 'High', moderate: 'Moderate', low: 'Low' };
const DEPLOYMENT: Record<string, string> = { local: 'On the host', cloud: 'Cloud service (data leaves the estate)', hybrid: 'On the host and in the cloud' };
const MCP_HELP = 'MCP (Model Context Protocol) servers are tools an AI assistant can call: read files, run commands, query systems. Only the server name and its command are kept; environment values and arguments are never stored.';

/* ─── cloud AI (§8.13) ─────────────────────────────────────────────────────── */

const PROVIDER: Record<string, string> = { azure: 'Azure', aws: 'AWS', gcp: 'Google Cloud' };
const NOT_MEASURED = <span className={MUTED} title="Not measured: no permission to read it, or the API does not say">not measured</span>;
const TH = 'ix-thead px-2.5 py-1.5';
const TDC = 'px-2.5 py-1.5 align-top text-[11.5px] text-[#334155]';

/** A cloud setting: `bad` is the risky value (shown red), null = not measured. */
function Setting({ v, on, off, bad }: { v?: boolean | null; on: string; off: string; bad: boolean }) {
  if (v == null) return NOT_MEASURED;
  return <span className={`font-semibold ${v === bad ? 'text-[#B23A3A]' : 'text-[#1F7A54]'}`}>{v ? on : off}</span>;
}

/** The account's resources behind one cloud AI item: where, what model, and the security settings read for it. */
export function CloudResourcesTable({ rows }: { rows: AiCloudResource[] }) {
  if (!rows.length) return <Empty>No resources recorded.</Empty>;
  return (
    <div className="overflow-x-auto rounded-[9px] border border-[#E2E5EC]">
      <table className="w-full min-w-[640px] border-collapse" data-ai-cloud-resources>
        <thead>
          <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
            <th className={TH}>Provider</th><th className={TH}>Region</th><th className={TH}>Resource</th><th className={TH}>Model / version</th>
            <th className={TH}>Public access</th><th className={TH}>Guardrail</th><th className={TH}>Key auth</th><th className={TH}>Logging</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c, i) => (
            <tr key={c.resource_id || `${c.region}/${c.name}/${i}`} className="border-t border-[#EEF1F4]" data-ai-cloud-resource={c.resource_id || c.name || i}>
              <td className={TDC}>{PROVIDER[c.provider || ''] ?? (c.provider || '—')}</td>
              <td className={`${TDC} font-mono`}>{c.region || '—'}</td>
              <td className={TDC} style={{ overflowWrap: 'anywhere' }}>
                <span className="font-medium text-[#0F172A]">{c.name || '—'}</span>
                {c.scope_name && <span className={`ml-1 ${MUTED}`}>{c.scope_name}</span>}
                {c.access && <span className={`ml-1 ${MUTED}`}>({c.access})</span>}
                {c.resource_id && <div className={`font-mono text-[10.5px] ${MUTED}`} title={c.resource_id}>{c.resource_id}</div>}
              </td>
              <td className={`${TDC} font-mono`} style={{ overflowWrap: 'anywhere' }}>
                {c.model || <span className={`font-sans ${MUTED}`}>—</span>}{c.model_version && <span className="text-[#64748B]"> · {c.model_version}</span>}
              </td>
              <td className={TDC}>
                {c.public_network_access == null && c.private_endpoint ? <span className="font-semibold text-[#1F7A54]">Private endpoint</span>
                  : <Setting v={c.public_network_access} on="Public" off={c.private_endpoint ? 'Private endpoint' : 'Private'} bad />}
              </td>
              <td className={TDC}><Setting v={c.guardrail_attached} on="Attached" off="None" bad={false} /></td>
              <td className={TDC}><Setting v={c.key_auth_enabled} on="Keys allowed" off="Keys disabled" bad /></td>
              <td className={TDC}><Setting v={c.logging_enabled} on="On" off="Off" bad={false} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const SECTION_LABEL: Record<string, string> = {
  azure_openai_deployments: 'Azure OpenAI deployments', azure_assistants: 'Azure OpenAI assistants',
  bedrock_models: 'Bedrock models', bedrock_guardrails: 'Bedrock guardrails', bedrock_agents: 'Bedrock agents',
  sagemaker_endpoints: 'SageMaker endpoints', vertex_endpoints: 'Vertex AI endpoints', vertex_models: 'Vertex AI models',
};
const STATUS_CHIP: Record<string, [string, string]> = {
  discovered: ['Read', 'bg-[#E7F5EE] text-[#1F7A54]'], permission_denied: ['Permission denied', 'bg-[#FBEAEA] text-[#B23A3A]'],
  error: ['Error', 'bg-[#FBEAEA] text-[#B23A3A]'], unavailable: ['Unavailable', 'bg-[#FBF2DF] text-[#9A6410]'],
  not_supported: ['Not supported', 'bg-[#F1F4F6] text-[#64748B]'], not_applicable: ['Not applicable', 'bg-[#F1F4F6] text-[#64748B]'],
};

type AiServicesBlock = { status?: string; note?: string; data?: { sections?: Record<string, AiServiceSection> } } | null | undefined;

/** What the cloud account's AI read could and could not see (platform_properties.ai_services): one line per
 * sub-section, so a "permission denied" is never mistaken for "nothing there". */
export function AiServiceStatus({ block }: { block: AiServicesBlock }) {
  if (!block) return null;
  const sections = Object.entries(block.data?.sections ?? {});
  const top = STATUS_CHIP[block.status || ''] ?? [block.status || 'Unknown', 'bg-[#F1F4F6] text-[#64748B]'];
  return (
    <div className="flex flex-col" data-ai-services-status={block.status}>
      {!sections.length && (
        <div className="flex items-start justify-between gap-3 py-1 text-[12px]">
          <span className="text-[#64748B]">{block.note || 'No AI services were read.'}</span><span className={`${CHIP} ${top[1]}`}>{top[0]}</span>
        </div>
      )}
      {sections.map(([name, s]) => {
        const [label, tone] = STATUS_CHIP[s.status] ?? [s.status, 'bg-[#F1F4F6] text-[#64748B]'];
        const failed = s.failed ?? [];
        return (
          <div key={name} className="border-b border-[#F4F6F8] py-1.5 text-[12px]" data-ai-section={name} data-ai-section-status={s.status}>
            <div className="flex items-center justify-between gap-3">
              <span className="text-[#334155]">{SECTION_LABEL[name] ?? name}</span>
              <span className="flex items-center gap-1.5">
                {s.status === 'discovered' && <span className="tabular-nums text-[#64748B]">{s.count ?? 0}{s.truncated ? '+' : ''}</span>}
                <span className={`${CHIP} ${tone}`}>{label}</span>
              </span>
            </div>
            {failed.length > 0 && (
              <p className="m-0 mt-0.5 text-[11px] text-[#B23A3A]" title={failed.map((f) => `${f.region ?? f.account}: ${f.status}${f.note ? ` (${f.note})` : ''}`).join('\n')}>
                Not read in {failed.map((f) => f.region ?? f.account).join(', ')} ({Array.from(new Set(failed.map((f) => f.status.replace(/_/g, ' ')))).join(', ')})
              </p>
            )}
            {s.note && <p className="m-0 mt-0.5 text-[11px] text-[#64748B]" style={{ overflowWrap: 'anywhere' }}>{s.note}</p>}
          </div>
        );
      })}
    </div>
  );
}

/** The host asset's AI read status, from the asset-detail query the asset page already caches. */
export function HostAiServiceStatus({ hostId }: { hostId: number }) {
  const q = useQuery({ queryKey: ['asset-detail', hostId], queryFn: async () => (await assetsApi.getDetail(hostId)).data, staleTime: 60_000 });
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const block = (q.data as any)?.platform_properties?.ai_services as AiServicesBlock;
  if (!block) return null;
  return (
    <section data-ai-services-for={hostId}>
      <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">What the cloud account let us read</h3>
      <AiServiceStatus block={block} />
    </section>
  );
}

/* ─── the item ────────────────────────────────────────────────────────────── */

/** The factors behind the risk score: each measured factor's share of its weight. Unmeasured factors are named,
 *  never shown as 0 ("not measured" is not "safe"). */
function RiskFactors({ r }: { r: AiItem }) {
  const fs = r.factor_scores ?? {};
  const testable = testApplies(r);
  // a staff tool is never tested, so "LLM evaluation" is not a gap for it
  const applies = FACTORS.filter((f) => f.key !== 'evaluation' || testable);
  const measured = applies.filter((f) => fs[f.key] != null);
  const missing = applies.filter((f) => fs[f.key] == null);
  if (!measured.length) {
    return (
      <Empty>
        Not scored yet: nothing about it could be measured.
        {r.category.endsWith('_library') && <> It means a program on this host calls AI models. If that program is your company&apos;s app, test it in <Link href="/ai/evaluations" className="font-semibold text-[#005B96] hover:underline">LLM evaluations</Link>.</>}
      </Empty>
    );
  }
  const tested = fs.evaluation != null;
  return (
    <div className="flex flex-col gap-1.5" data-ai-factors>
      <div className="flex items-center gap-2 text-[12px] text-[#475569]">
        <RiskChip score={r.risk} big />
        <span>of 100{r.scored_at ? `, scored ${fmtWhen(r.scored_at)}` : ''}</span>
      </div>
      <ul className="m-0 flex list-none flex-col gap-1 p-0">
        {measured.map((f) => {
          const v = fs[f.key] ?? 0;
          const pts = Math.round(v * f.weight);
          return (
            <li key={f.key} className="grid grid-cols-[minmax(120px,38%)_1fr_auto] items-center gap-2 text-[11.5px]" data-ai-factor={f.key}>
              <span className="flex items-center gap-1 text-[#334155]">{f.label}<Tip text={f.help} /></span>
              <span className="h-[6px] overflow-hidden rounded-full bg-[#EEF1F5]" role="meter" aria-label={f.label} aria-valuemin={0} aria-valuemax={f.weight} aria-valuenow={pts}>
                <span className="block h-full rounded-full" style={{ width: `${Math.max(v * 100, v > 0 ? 4 : 0)}%`, background: riskBand(v * 100).bar }} />
              </span>
              <span className="tabular-nums text-[#64748B]"><b className="font-semibold text-[#0F172A]">{pts}</b> / {f.weight}</span>
            </li>
          );
        })}
      </ul>
      <p className="m-0 text-[11.5px] leading-snug text-[#475569]" data-ai-score-basis={tested ? 'tested' : testable ? 'untested' : 'not-testable'}>
        Based on the {measured.length} factor{measured.length === 1 ? '' : 's'} above, scaled to 100.{' '}
        {tested
          ? 'Includes the latest LLM evaluation: a passed test lowers the score, a failed one raises it.'
          : testable
            ? <>Not tested yet. When an LLM evaluation of its model runs, the result joins the score: a pass lowers it, a fail raises it. <Link href="/ai/evaluations" className="font-semibold text-[#005B96] hover:underline">LLM evaluations</Link></>
            : 'Tests don’t apply: this is a tool people use, not AI your company runs. Control it with Approve or Reject.'}
      </p>
      {missing.length > 0 && <p className={`m-0 text-[11px] ${MUTED}`}>Not measured for this item: {missing.map((f) => f.label.toLowerCase()).join(', ')}.</p>}
    </div>
  );
}

/** A model's latest LLM evaluation: pass / fail, linking to the experiment. */
function EvalChip({ e }: { e: AiModelEvaluation }) {
  const fail = e.gate === 'fail';
  const tip = `Latest LLM evaluation "${e.name}"${e.evaluated_at ? `, ${fmtWhen(e.evaluated_at)}` : ''}: ${fail ? `failed on ${(e.failed_names ?? []).join(', ') || 'its thresholds'}` : 'passed every threshold'}. Open the experiment.`;
  return (
    <Link href={`/ai/evaluations/${e.experiment_id}`} title={tip} aria-label={tip} data-ai-model-eval={e.gate}
      className={`${CHIP} ${fail ? 'bg-[#FBEAEA] text-[#B23A3A]' : 'bg-[#E7F5EE] text-[#1F7A54]'} hover:underline`}>
      {fail ? 'Evaluation failed' : 'Evaluation passed'}
    </Link>
  );
}

/** "Rejected · reason: …" / "Approved with conditions · …" under the status chip. */
/** Whether this PC blocks the rejected tool (backend pc_block.py); nothing when it is not blocked here. */
function PcBlockLine({ r }: { r: AiItem }) {
  const q = useQuery({ queryKey: aiPcBlocksKey({ asset_id: r.host_asset_id }), queryFn: () => aiPcBlocks({ asset_id: r.host_asset_id }), staleTime: 15_000 });
  const b = q.data?.pcs.find((p) => p.key === r.key);
  if (!b) return null;
  return (
    <div className="rounded-[8px] border border-[#EEF1F4] bg-[#FAFBFC] px-2.5 py-1.5" data-ai-pc-block-line>
      <span className="text-[11px] font-semibold text-[#64748B]">Blocking on this PC</span>
      <PcBlockStatus b={b} />
    </div>
  );
}

function DecisionText({ r, scope, decidedAt }: { r: AiItem; scope?: 'asset' | 'estate' | null; decidedAt?: string | null }) {
  const a = r.approval;
  const s = a?.status ?? 'unreviewed';
  const where = scope === 'asset' ? `${r.host_name} only` : scope === 'estate' ? 'the whole organization' : null;
  return (
    <p className="m-0 mt-1 text-[12px] leading-snug text-[#334155]" data-ai-decision-text={s}>
      {s === 'rejected' && <><b className="font-semibold text-[#B23A3A]">Reason:</b> {a?.conditions || <span className={MUTED}>not given</span>}</>}
      {s === 'approved_with_conditions' && <><b className="font-semibold text-[#2E63A8]">Conditions:</b> {a?.conditions}</>}
      {s === 'unreviewed' && <span className="text-[#64748B]">Nobody has approved or rejected it yet.</span>}
      {s === 'approved' && <span className="text-[#64748B]">Allowed.</span>}
      {(where || decidedAt) && <span className="text-[#64748B]"> {[where && `For ${where}`, decidedAt && `decided ${fmtWhen(decidedAt)}`].filter(Boolean).join(', ')}.</span>}
    </p>
  );
}

/** Why it matters, in a few lines: only what was actually seen (exposure, MCP shell, data to a cloud, rule hits,
 *  a failed evaluation), then the open findings. Nothing seen = says so. */
function RiskGlance({ r, ruleHits, findingAssets }: { r: AiItem; ruleHits: number; findingAssets: string }) {
  const gw = isGatewayRow(r);
  const fs = r.factor_scores ?? {};
  const open = (r.listen ?? []).filter((l) => !isLoopback(l.bind)).map((l) => `${l.bind}:${l.port}`);
  const lines: ReactNode[] = [];
  if (r.exposed) lines.push(<>{r.resources ? 'A cloud resource of it allows public network access' : 'Its AI API is open to the network'}{open.length ? <> on <span className="font-mono text-[11.5px]">{open.join(', ')}</span></> : ''}: other machines can use it, usually with no login.</>);
  if ((fs.mcp_capability ?? 0) >= 1) lines.push(<>It has MCP tools with shell or file access: the AI can run commands and read files on this PC.</>);
  if (r.deployment === 'cloud') lines.push(<>Prompts and anything pasted go to {r.provider && r.provider !== 'various' ? `${r.provider}'s` : 'the vendor\'s'} cloud.</>);
  if (r.deployment === 'hybrid') lines.push(<>Can send prompts to {r.provider && r.provider !== 'various' ? `${r.provider}'s` : 'the vendor\'s'} cloud as well as run here.</>);
  if (ruleHits > 0) lines.push(<><b className="font-semibold text-[#B23A3A]">{ruleHits.toLocaleString()} sensitive-data rule hit{ruleHits === 1 ? '' : 's'}</b> in its chats (last 90 days).</>);
  if ((fs.evaluation ?? 0) > 0) lines.push(<>A model it serves failed its LLM evaluation.</>);
  return (
    <Section title="Why it matters" k="glance" tip="What CAIVA saw that makes this item risky. The full score and its factors are under Technical details.">
      {lines.length ? (
        <ul className="m-0 flex list-disc flex-col gap-0.5 pl-4 text-[12px] leading-snug text-[#334155]" data-ai-glance>
          {lines.map((l, i) => <li key={i}>{l}</li>)}
        </ul>
      ) : <p className="m-0 text-[12px] text-[#475569]" data-ai-glance="none">Nothing risky seen: {r.deployment === 'local' ? 'it runs on the PC, ' : ''}no open port, no shell tools{gw ? '' : ', no rule hits'}.</p>}
      {!gw && (
        <p className="m-0 mt-1.5 text-[12px] text-[#334155]">
          <b className="tabular-nums"><FindingsTotal filters={{ asset: findingAssets, family: AI_FINDING_FAMILY, q: r.name, match: 'title' }}
            label={`Open AI Discovery findings about ${r.name} on ${r.host_name}`} /></b>{' '}
          open finding(s) about {r.name} on this {r.sources?.includes('repo') ? 'repository' : 'PC'} (Vulnerabilities, family AI Discovery).
        </p>
      )}
    </Section>
  );
}

/** Everything else CAIVA collected about the item, folded: rendered only once opened (its queries too). */
function TechnicalDetails({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="technical">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} data-ai-technical-toggle
        className="flex w-full cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-left text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B] hover:text-[#005B96] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]">
        <ChevronRight className={`h-3.5 w-3.5 transition-transform ${open ? 'rotate-90' : ''}`} aria-hidden />
        Technical details
        <span className="ml-1 font-normal normal-case tracking-normal text-[#94A3B8]">risk factors, network, models, MCP, cloud, connections, governance, collectors</span>
      </button>
      {open && <div className="mt-1 pl-1" data-ai-technical>{children}</div>}
    </section>
  );
}

export function AiAssetPanel({ r, canEdit, canTrack, onTracked }: { r: AiItem; canEdit: boolean; canTrack: boolean; onTracked?: () => void }) {
  void canEdit;   // decisions are made in AI Observability > AI tools; the drawer shows them
  const { hasPermission } = usePermissions();
  const canConnect = hasPermission('admin:settings:edit');
  const d = useQuery({ queryKey: aiItemKey(r.id), queryFn: () => aiItem(r.id), staleTime: 60_000 });
  const usage = useAiUsage(r, hasPermission('assets:ai_governance:view') && !!r.host_asset_id && !isGatewayRow(r));
  const detail = d.data;
  const gw = isGatewayRow(r);
  const removed = r.status === 'removed';
  const sources = Object.entries(r.source_detail ?? {}) as [AiSource, { first_seen?: string | null; last_seen?: string | null }][];
  const mcp = r.mcp_servers ?? [];
  const appr = detail?.approval_detail;
  const decides = approvalApplies(r) || (r.approval?.status ?? 'unreviewed') !== 'unreviewed';
  const findingAssets = [r.host_asset_id, r.tracked_asset_id].filter(Boolean).join(',');
  const users = r.users ?? [];
  const facts = [r.provider && r.provider !== 'various' ? r.provider : 'Various vendors', catLabel(r), r.version && `v${r.version}`].filter(Boolean).join(' · ');
  const foundBy = (r.sources ?? []).map((s) => SOURCE_LABEL[s] ?? s).join(', ');

  return (
    <div className="flex flex-col" data-ai-item={r.id}>
      {/* 1. what it is, where, who, and the decision on it */}
      <header className="flex flex-col gap-1.5 pb-2.5" data-ai-header>
        <div className="flex items-start gap-2.5">
          <BrandLogo kind="ai" id={r.key} name={r.name} category={r.category} size={36} decorative />
          <div className="min-w-0 flex-1">
            <p className="m-0 text-[12.5px] font-semibold text-[#0F172A]">{facts}</p>
            <p className="m-0 text-[12px] text-[#475569]">
              {gw ? SOURCE_HELP.gateway : <>
                On <Link href={`/assets/${r.host_asset_id}`} className="font-semibold text-[#005B96] hover:underline">{r.host_name}</Link>
                {r.host_ip && <span className="ml-1 font-mono text-[11px] text-[#64748B]">{r.host_ip}</span>}
                {foundBy && <> · found by {foundBy}</>}
              </>}
            </p>
            {!gw && <p className="m-0 text-[12px] text-[#475569]" title={users.join(', ') || undefined}>
              {users.length ? <>Used by {users.slice(0, 3).join(', ')}{users.length > 3 ? ` and ${users.length - 3} more` : ''}</> : 'Installed for every user of the PC'}
              {r.last_seen && <> · last seen {fmtWhen(r.last_seen)}</>}
            </p>}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5" data-ai-status-strip>
          <RiskChip score={r.risk} big />
          <AiApprovalState r={r} />
          {r.running != null && !gw && (
            <span className={`${CHIP} ${r.running ? 'bg-[#E7F5EE] text-[#1F7A54]' : 'bg-[#F1F4F6] text-[#64748B]'}`}>{r.running ? 'Running' : 'Not running'}</span>
          )}
          {r.exposed && <span className={`${CHIP} bg-[#FBEAEA] text-[#B23A3A]`} title={EXPOSED_HELP}>Exposed to the network</span>}
          {gw && <span className={`${CHIP} bg-[#E9F1FB] text-[#2E63A8]`} title={SOURCE_HELP.gateway}>Gateway route</span>}
          {removed && <span className={`${CHIP} bg-[#F1F4F6] text-[#64748B]`}>No longer seen{r.removed_at ? ` since ${fmtWhen(r.removed_at)}` : ''}</span>}
          {decides && !gw && <span className="ml-auto"><AiApprovalButtons r={r} /></span>}
        </div>
        {decides && !gw && <DecisionText r={r} scope={appr?.scope} decidedAt={appr?.decided_at} />}
        {decides && !gw && <PcBlockLine r={r} />}
        {!gw && (!r.tracked_asset_id || (r.model_connection && canConnect)) && (
          <div className="flex flex-wrap items-center gap-2 pt-1" data-ai-actions>
            <AiTrack r={r} canTrack={canTrack} onTracked={onTracked} />
            {r.model_connection && canConnect && (
              <Link href={`/ai/gateway?tab=providers&from_item=${encodeURIComponent(r.id)}`} data-ai-create-connection={r.id}
                title="Opens AI gateway → Providers filled in from this server, for LLM evaluations and the AI gateway"
                className="inline-flex items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#9cc0dd] bg-white px-2.5 py-[4px] text-[12px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]">
                <PlugZap className="h-3.5 w-3.5" aria-hidden />Create model connection
              </Link>
            )}
          </div>
        )}
      </header>

      {/* 2. why it matters */}
      <RiskGlance r={r} ruleHits={usage.totals?.rule_hits ?? 0} findingAssets={findingAssets} />

      {/* 3. what it was used for: key figures, the latest sessions, the full list in AI Observability */}
      {!gw && <AiUsageSection r={r} />}

      {/* 4. everything else, folded */}
      <TechnicalDetails>
        <Section title="Risk score" k="risk" tip="The same factors and weights as the AI dimension of Risk Posture. Only measured factors count.">
          <RiskFactors r={r} />
        </Section>

        {(r.deployment || detail?.data_handling) && (
          <Section title="Where its data goes" k="what">
            {r.deployment && <KV k="Runs">{DEPLOYMENT[r.deployment] ?? r.deployment}</KV>}
            {detail?.data_handling && <p className="m-0 mt-1.5 text-[11.5px] leading-relaxed text-[#475569]">{detail.data_handling}</p>}
          </Section>
        )}

        {!gw && (
          <Section title="On the PC" k="where">
            {r.repo_path && <KV k="Path in repository"><span className="font-mono text-[11.5px]">{r.repo_path}</span></KV>}
            {!!r.listen?.length && <KV k="Listening on" tip={EXPOSED_HELP}><ExposureCell r={r} /></KV>}
            {!!r.gpus?.length && <KV k="GPUs">{r.gpus.map((g) => [g.model, fmtSize(g.vram_bytes)].filter(Boolean).join(' ')).join(', ')}</KV>}
            <KV k="Tracked as asset">{r.tracked_asset_id
              ? <Link href={`/assets/${r.tracked_asset_id}`} className="text-[#005B96] hover:underline">Asset #{r.tracked_asset_id}</Link>
              : <span className={MUTED}>Not tracked: it lives on the PC</span>}</KV>
            {users.length > 3 && <KV k={`Users (${users.length})`}><span className="font-mono text-[11px]">{users.join(', ')}</span></KV>}
            {r.first_seen && <KV k="First seen">{fmtWhen(r.first_seen)}</KV>}
          </Section>
        )}

        {!!r.models?.length && <Section title={`Models (${r.models.length})`} k="models">
          <ul className="m-0 list-none p-0">
            {/* one row per model; its latest LLM evaluation gate (F17, plan §8.22) on the right of the row */}
            {r.models.map((m) => (
              <li key={`${m.root_label ?? ''}/${m.name}`} className="flex items-baseline justify-between gap-3 border-b border-[#F4F6F8] py-1 text-[12px] last:border-b-0">
                <span className="min-w-0 font-mono" style={{ overflowWrap: 'anywhere' }}>{m.name}{m.root_label && <span className={`ml-1.5 font-sans text-[11px] ${MUTED}`}>{m.root_label}</span>}</span>
                <span className="flex shrink-0 items-baseline gap-2">
                  {m.latest_evaluation && <EvalChip e={m.latest_evaluation} />}
                  <span className="tabular-nums text-[#64748B]">{fmtSize(m.size_bytes)}</span>
                </span>
              </li>
            ))}
          </ul>
        </Section>}

        {mcp.length > 0 && (
          <Section title={`MCP servers (${mcp.length})`} k="mcp" tip={MCP_HELP}>
            <ul className="m-0 list-none p-0">
              {mcp.map((m, i) => (
                <li key={`${m.name ?? ''}/${m.command ?? ''}/${i}`} className="flex items-baseline justify-between gap-3 border-b border-[#F4F6F8] py-1 text-[12px] last:border-b-0">
                  <span className="font-medium text-[#0F172A]">{m.name || <span className={MUTED}>unnamed</span>}</span>
                  <code className="min-w-0 text-right font-mono text-[11px] text-[#475569]" style={{ overflowWrap: 'anywhere' }}>{m.command || '—'}</code>
                </li>
              ))}
            </ul>
          </Section>
        )}

        {r.resources && (
          <Section title={`Cloud resources (${r.resources.length})`} k="cloud">
            <CloudResourcesTable rows={r.resources} />
          </Section>
        )}
        {r.sources?.includes('cloud') && <div className="border-t border-[#EEF1F4] py-2.5"><HostAiServiceStatus hostId={r.host_asset_id} /></div>}

        {/* model connections, latest evaluation per model, gateway traffic + health (plan §8.26) */}
        <AiActivitySections r={r} />

        <Section title="Governance" k="governance">
          <KV k="Criticality">{r.assessment ? (
            <Link href="/assets/criticality-assessments?tab=ai-system" className="text-[#005B96] hover:underline">
              {LEVEL_LABEL[r.assessment.level] || r.assessment.level}, {r.assessment.total}/20 ({fmtWhen(r.assessment.assessed_at)})
            </Link>
          ) : <Link href="/assets/criticality-assessments?tab=ai-system" className="font-normal text-[#005B96] hover:underline">Not assessed: assess it</Link>}</KV>
          <div className="py-[5px] text-[12px]">
            <span className="text-[#64748B]">Approved use cases ({r.use_cases?.length ?? 0})</span>
            {r.use_cases?.length ? r.use_cases.map((u) => (
              <div key={u.ticket} className="mt-0.5">
                <Link href={`/helpdesk/tickets/${u.ticket}`} className="font-medium text-[#005B96] hover:underline">Ticket {u.ticket}</Link>
                {u.owner && <span className="text-[#64748B]"> · {u.owner}</span>}
                {u.purpose && <span className="block text-[11.5px] text-[#475569]">{u.purpose}</span>}
              </div>
            )) : <span className={`block text-[11.5px] ${MUTED}`}>None names this tool. Request one through Help Desk: Register an AI use case.</span>}
          </div>
          <div className="py-[5px] text-[12px]">
            <span className="text-[#64748B]">Contracts with this supplier{detail ? ` (${detail.contracts.length})` : ''}</span>
            {d.isLoading ? <Loader2 className="mt-1 h-3.5 w-3.5 animate-spin text-[#94A3B8]" aria-label="Loading the contracts" />
              : d.isError || !detail ? <span className="block text-[11.5px] text-[#B23A3A]">The supplier details could not be loaded.</span>
              : detail.contracts.length ? detail.contracts.map((c) => (
                <div key={c.id} className="mt-0.5 flex justify-between gap-3">
                  <Link href={`/helpdesk/contracts/${c.id}`} className="min-w-0 text-[#005B96] hover:underline" style={{ overflowWrap: 'anywhere' }}>{c.reference} · {c.title}</Link>
                  <span className="shrink-0 capitalize text-[#64748B]" title={`Supplier name matched: ${c.matched_name}`}>{c.status}</span>
                </div>
              )) : <span className={`block text-[11.5px] ${MUTED}`}>No Help Desk contract names this supplier.</span>}
          </div>
        </Section>

        <Section title="Seen by" k="sources" tip="Each collector that found it, with when it last saw it. An item no source has seen three times in a row is marked no longer seen.">
          {sources.length ? sources.map(([s, v]) => (
            <KV key={s} k={SOURCE_LABEL[s] ?? s} tip={SOURCE_HELP[s]}>{fmtWhen(v?.last_seen) || <span className={MUTED}>not recorded</span>}</KV>
          )) : <Empty>No collector record.</Empty>}
        </Section>
      </TechnicalDetails>
    </div>
  );
}
