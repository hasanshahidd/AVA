'use client';

/**
 * One AI item in full (the register's side panel and the host's AI tab): where it runs, who runs it, what it
 * listens on (and whether that is reachable from the network), its models, which collectors saw it, its approval,
 * and the existing "Track as asset" flow. Also the small shared pieces: the "AI" badge, approval chip, exposure cell.
 */
import { useState } from 'react';
import Link from 'next/link';
import { TrackSoftware } from '@/components/assets/TrackSoftware';
import { AiApprovalDialog } from './AiApprovalDialog';
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { aiItem, aiItemKey, aiTrackEntry, APPROVAL_LABEL, categoryLabel, hostSoftware, hostSoftwareKey, isLoopback, type AiApprovalStatus, type AiItem } from './aiApi';

const CHIP = 'inline-flex items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold';
const TONE: Record<AiApprovalStatus, string> = {
  approved: 'bg-[#E7F5EE] text-[#1F7A54]', approved_with_conditions: 'bg-[#E9F1FB] text-[#2E63A8]',
  rejected: 'bg-[#FBEAEA] text-[#B23A3A]', unreviewed: 'bg-[#FBF2DF] text-[#9A6410]',
};

/** The small "AI" mark on a software entry the AI catalogue recognises. */
export function AiBadge({ title }: { title?: string }) {
  return <span data-ai-badge className={`${CHIP} ml-1.5 bg-[#EEEBFA] text-[#6A54C9]`} title={title ?? 'Recognised as an AI tool: see the AI tab'}>AI</span>;
}

export function ApprovalChip({ status, conditions }: { status?: AiApprovalStatus | null; conditions?: string | null }) {
  const s = status ?? 'unreviewed';
  return <span data-ai-approval-status={s} className={`${CHIP} ${TONE[s]}`} title={conditions || undefined}>{APPROVAL_LABEL[s]}</span>;
}

/** Ports with their bind address; a non-loopback bind on an AI API is flagged as reachable from the network. */
export function ExposureCell({ r }: { r: Pick<AiItem, 'listen' | 'exposed'> }) {
  if (!r.listen?.length) return <span className="text-[#94A3B8]">not listening</span>;
  return (
    <span className="flex flex-wrap items-center gap-1">
      {r.listen.map((l) => (
        <span key={`${l.bind}:${l.port}`} className={`font-mono text-[11px] ${isLoopback(l.bind) ? 'text-[#64748B]' : 'font-semibold text-[#B23A3A]'}`}>{l.bind}:{l.port}</span>
      ))}
      {r.exposed && <span className={`${CHIP} bg-[#FBEAEA] text-[#B23A3A]`} title="Listens on a network interface, so other machines can reach it">Exposed</span>}
    </span>
  );
}

const fmtSize = (b: number | null) => (b == null ? '' : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`);
const fmtDate = (s?: string | null) => (s ? new Date(s).toLocaleString() : '—');

function KV({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-3 border-b border-[#F1F4F6] py-1.5 text-[12px]">
      <span className="shrink-0 text-[#64748B]">{k}</span><span className="min-w-0 text-right font-medium text-[#0F172A]" style={{ overflowWrap: 'anywhere' }}>{children}</span>
    </div>
  );
}

export function AiApprovalButtons({ r, canEdit }: { r: { key: string; name: string; host_asset_id?: number | null; host_name?: string | null; approval?: AiItem['approval'] | null }; canEdit: boolean }) {
  const [open, setOpen] = useState<AiApprovalStatus | null>(null);
  if (!canEdit) return null;
  const B = 'cursor-pointer whitespace-nowrap rounded-[7px] border bg-white px-2 py-[2px] text-[11px] font-semibold';
  return (
    <>
      <button type="button" onClick={(e) => { e.stopPropagation(); setOpen('approved'); }} data-ai-approve={r.key}
        className={`${B} border-[#9BD3B8] text-[#1F7A54] hover:bg-[#F1FAF5]`}>Approve</button>
      <button type="button" onClick={(e) => { e.stopPropagation(); setOpen('rejected'); }} data-ai-reject={r.key}
        className={`${B} border-[#E7A3A3] text-[#B23A3A] hover:bg-[#FDF3F3]`}>Reject</button>
      {open && (
        <AiApprovalDialog initial={open} onClose={() => setOpen(null)}
          target={{ key: r.key, name: r.name, host_asset_id: r.host_asset_id, host_name: r.host_name, status: r.approval?.status, conditions: r.approval?.conditions }} />
      )}
    </>
  );
}

/** "Track as asset" for an AI item: the existing TrackSoftware flow, sent the host's own software row (aiTrackEntry).
 * When the item doesn't name that row, the host's detected software is read (only for an untracked item the
 * user may track; cached per host). */
export function AiTrack({ r, canTrack, onTracked }: { r: AiItem; canTrack: boolean; onTracked?: () => void }) {
  const need = !r.tracked_asset_id && canTrack && r.software_key === undefined;
  const sw = useQuery({ queryKey: hostSoftwareKey(r.host_asset_id), queryFn: () => hostSoftware(r.host_asset_id), enabled: need, staleTime: 60_000 });
  if (need && sw.isLoading) return <Loader2 className="h-3.5 w-3.5 animate-spin text-[#94A3B8]" aria-label="Reading the host's software" />;
  const e = aiTrackEntry(r, sw.data?.inventory);
  return <TrackSoftware t={{ hostId: r.host_asset_id, hostName: r.host_name, ...e, trackedAssetId: r.tracked_asset_id }} canTrack={canTrack} onDone={onTracked} />;
}

const LEVEL_LABEL: Record<string, string> = { mission_critical: 'Mission critical', high: 'High', moderate: 'Moderate', low: 'Low' };

/** F16: who supplies the tool, how it handles data, and this tenant's Help Desk contracts with that supplier. */
function AiProvider({ id }: { id: string }) {
  const q = useQuery({ queryKey: aiItemKey(id), queryFn: () => aiItem(id), staleTime: 60_000 });
  if (q.isLoading) return <Loader2 className="h-3.5 w-3.5 animate-spin text-[#94A3B8]" aria-label="Loading the provider" />;
  if (q.isError || !q.data) return <p className="m-0 text-[12px] text-[#94A3B8]">Couldn&apos;t load the provider details.</p>;
  const d = q.data;
  return (
    <>
      <KV k="Provider">{d.provider && d.provider !== 'various' ? d.provider : 'Various vendors'}</KV>
      {d.data_handling && <p className="m-0 mt-1 text-[11.5px] text-[#475569]">{d.data_handling}</p>}
      <h4 className="m-0 mb-0.5 mt-2 text-[11.5px] font-semibold text-[#64748B]">Contracts with this supplier ({d.contracts.length})</h4>
      {d.contracts.length ? (
        <ul className="m-0 list-none p-0">
          {d.contracts.map((c) => (
            <li key={c.id} className="flex justify-between gap-3 border-b border-[#F1F4F6] py-1 text-[12px]">
              <Link href={`/helpdesk/contracts/${c.id}`} className="min-w-0 text-[#005B96] hover:underline" style={{ overflowWrap: 'anywhere' }}>
                {c.reference} · {c.title}
              </Link>
              <span className="shrink-0 capitalize text-[#64748B]" title={`Supplier: ${c.matched_name}`}>{c.status}</span>
            </li>
          ))}
        </ul>
      ) : <p className="m-0 text-[12px] text-[#94A3B8]">No Help Desk contract names this supplier.</p>}
    </>
  );
}

export function AiAssetPanel({ r, canEdit, canTrack, onTracked }: { r: AiItem; canEdit: boolean; canTrack: boolean; onTracked?: () => void }) {
  const sources = Object.entries(r.source_detail ?? {});
  return (
    <div className="flex flex-col gap-3" data-ai-item={r.id}>
      <div>
        <KV k="Host"><Link href={`/assets/${r.host_asset_id}`} className="text-[#005B96] hover:underline">{r.host_name}</Link></KV>
        <KV k="Category">{categoryLabel(r.category)}</KV>
        <KV k="Version"><span className="font-mono">{r.version || 'not recorded'}</span></KV>
        <KV k={r.users?.length > 1 ? `Users (${r.users.length})` : 'User'}>{r.users?.length ? r.users.join(', ') : 'All users'}</KV>
        <KV k="Running">{r.running ? 'Yes' : 'No'}</KV>
        <KV k="Listening on"><ExposureCell r={r} /></KV>
        <KV k="Status">{r.status === 'removed' ? 'No longer seen' : 'Present'}</KV>
        <KV k="First seen">{fmtDate(r.first_seen)}</KV>
        <KV k="Last seen">{fmtDate(r.last_seen)}</KV>
      </div>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Approval</h3>
        <div className="flex flex-wrap items-center gap-1.5">
          <ApprovalChip status={r.approval?.status} conditions={r.approval?.conditions} />
          <AiApprovalButtons r={r} canEdit={canEdit} />
        </div>
        {r.approval?.conditions && <p className="m-0 mt-1 text-[11.5px] text-[#475569]">Conditions: {r.approval.conditions}</p>}
      </section>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Criticality</h3>
        {r.assessment ? (
          <KV k={LEVEL_LABEL[r.assessment.level] || r.assessment.level}>
            <Link href="/assets/criticality-assessments?tab=ai-system" className="text-[#005B96] hover:underline">{r.assessment.total}/20, {fmtDate(r.assessment.assessed_at)}</Link>
          </KV>
        ) : <p className="m-0 text-[12px] text-[#94A3B8]">Not assessed. Assess it under Assets &gt; Criticality assessments &gt; AI systems.</p>}
      </section>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Use cases ({r.use_cases?.length ?? 0})</h3>
        {r.use_cases?.length ? r.use_cases.map((u) => (
          <div key={u.ticket} className="border-b border-[#F1F4F6] py-1 text-[12px]">
            <Link href={`/helpdesk/tickets/${u.ticket}`} className="text-[#005B96] hover:underline">Ticket {u.ticket}</Link>
            {u.owner && <span className="text-[#64748B]"> · {u.owner}</span>}
            {u.purpose && <p className="m-0 text-[11.5px] text-[#475569]">{u.purpose}</p>}
          </div>
        )) : <p className="m-0 text-[12px] text-[#94A3B8]">No approved use case names this tool.</p>}
      </section>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Provider</h3>
        <AiProvider id={r.id} />
      </section>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Models ({r.models?.length ?? 0})</h3>
        {r.models?.length ? (
          <ul className="m-0 list-none p-0">
            {r.models.map((m) => (
              <li key={`${m.root_label ?? ''}/${m.name}`} className="flex justify-between gap-3 border-b border-[#F1F4F6] py-1 text-[12px]">
                <span className="font-mono" style={{ overflowWrap: 'anywhere' }}>{m.name}{m.root_label && <span className="ml-1.5 font-sans text-[11px] text-[#94A3B8]">{m.root_label}</span>}</span>
                <span className="shrink-0 tabular-nums text-[#64748B]">{fmtSize(m.size_bytes)}</span>
              </li>
            ))}
          </ul>
        ) : <p className="m-0 text-[12px] text-[#94A3B8]">No models found.</p>}
      </section>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Seen by</h3>
        {sources.length ? sources.map(([s, v]) => (
          <KV key={s} k={s === 'agent' ? 'Agent' : s === 'agentless' ? 'Agentless scan' : 'Network probe'}>{fmtDate(v?.last_seen)}</KV>
        )) : <p className="m-0 text-[12px] text-[#94A3B8]">No collector record.</p>}
      </section>
      <section>
        <h3 className="m-0 mb-1 text-[12px] font-semibold text-[#0F172A]">Tracked as asset</h3>
        <AiTrack r={r} canTrack={canTrack} onTracked={onTracked} />
      </section>
    </div>
  );
}
