'use client';

/**
 * Approve or reject an AI tool: POST /ai-inventory/approvals. Opened from AI Observability > AI tools. One decision
 * covers the tool for the whole organization; "Only on one PC" records an exception for that PC. Approving with conditions
 * needs the conditions, rejecting needs the reason (both shown wherever the decision shows). The backend audit-logs
 * it and re-scores every matching item. A rejection can also block the tool on PCs ("Also block on PCs", when the
 * tenant switch "Block rejected AI tools on PCs" is on; backend pc_block.py), with each PC's block status below.
 * With assets:software_enforcement:enforce (Administrator or the "Software Enforcement" role) a rejection offers
 * instead: record only, stop now (one time, backend software_enforce/actions.py), or stop + keep stopped (the block plus "deny_run"); both are confirmed on
 * a list of the PCs, saying per PC whether it can act or why not. Approving again ("allow again") removes the block.
 */
import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import { usePermissions } from '@/hooks/usePermissions';
import {
  AI_STATUSES, aiPcActions, aiPcActionsKey, aiPcBlocks, aiPcBlocksKey, aiPcPlan, APPROVAL_LABEL, fmtWhen, PC_ACTION_LABEL,
  PC_BLOCK_LABEL, requestAiPcAction, setAiApproval, type AiApprovalStatus, type AiPcAction, type AiPcActionState,
  type AiPcBlock, type AiPcBlockState,
} from './aiApi';
import { ENFORCE_PERMISSION } from '../_enforce/enforceApi';

const PC_BLOCK_TONE: Record<AiPcBlockState, string> = {
  blocked: 'bg-[#FBEAEA] text-[#B23A3A]', failed: 'bg-[#FCEEE4] text-[#A4511F]', not_supported: 'bg-[#F1F4F6] text-[#64748B]',
  not_found: 'bg-[#F1F4F6] text-[#64748B]', pending: 'bg-[#FBF2DF] text-[#9A6410]', needs_admin: 'bg-[#FCEEE4] text-[#A4511F]',
};
const GREY = 'bg-[#F1F4F6] text-[#64748B]';
const PC_ACTION_TONE: Record<AiPcActionState, string> = {
  queued: 'bg-[#FBF2DF] text-[#9A6410]', sent: 'bg-[#FBF2DF] text-[#9A6410]', done: 'bg-[#E7F4EC] text-[#1F7A45]',
  partly: 'bg-[#FCEEE4] text-[#A4511F]', not_found: GREY, changed: 'bg-[#FCEEE4] text-[#A4511F]', refused: 'bg-[#FBEAEA] text-[#B23A3A]',
  needs_admin: 'bg-[#FCEEE4] text-[#A4511F]', not_supported: GREY, failed: 'bg-[#FBEAEA] text-[#B23A3A]', expired: GREY, cancelled: GREY,
};

/** One stop / preview on one PC: state chip, what it did, when. */
function PcActionStatus({ a }: { a: AiPcAction }) {
  const counts = a.result.stopped || a.result.still_running ? `Stopped ${a.result.stopped ?? 0}${a.result.still_running ? `, ${a.result.still_running} still running` : ''}. ` : '';
  return (
    <div className="flex flex-col gap-0.5 text-[12px]" data-ai-pc-action={a.id} data-state={a.state}>
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate font-medium text-[#0F172A]">
          {a.host_name || `asset #${a.host_asset_id}`} <span className="font-normal text-[#64748B]">({a.kind === 'stop' ? 'stop now' : 'check'})</span>
        </span>
        <span className={`inline-flex shrink-0 items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold ${PC_ACTION_TONE[a.state]}`}>
          {PC_ACTION_LABEL[a.state]}
        </span>
      </div>
      <span className="text-[11px] text-[#64748B]">
        {counts}{a.programs.length > 0 && <>Programs: <span className="font-mono">{a.programs.join(', ')}</span>. </>}
        {a.detail}{a.result.notice ? ' The person at the PC was told.' : ''}
        {(a.finished_at || a.requested_at) && <> ({fmtWhen((a.finished_at || a.requested_at)!)})</>}
      </span>
    </div>
  );
}

/** What a rejection does on the PCs (enforce permission only). */
type OnPc = 'record' | 'stop' | 'keep';
const ON_PC: { v: OnPc; label: string; help: string }[] = [
  { v: 'record', label: 'Record only', help: 'Nothing changes on the PCs. The finding, the risk and the Help Desk ticket still follow.' },
  { v: 'stop', label: 'Stop it now', help: "One time: the PC ends the programs that run from the tool's own folder and tells the person at the PC. It can be started again." },
  { v: 'keep', label: 'Stop it and keep it stopped', help: 'The PC ends it now and every 5 minutes, blocks it from the network, and stops its program files from starting (Windows: deny run; Linux and Mac: remove run permission). Approving the tool again undoes all of it exactly. Nothing is uninstalled.' },
];

/** A PC's block status for one tool: the state chip, its reason on hover and below, the programs it covers. */
export function PcBlockStatus({ b, showHost = false }: { b: AiPcBlock; showHost?: boolean }) {
  return (
    <div className="flex flex-col gap-0.5 text-[12px]" data-ai-pc-block={`${b.host_asset_id}:${b.key}`} data-state={b.state}>
      <div className="flex items-center justify-between gap-2">
        {showHost && <span className="min-w-0 truncate font-medium text-[#0F172A]">{b.host_name || `asset #${b.host_asset_id}`}</span>}
        <span title={b.detail ?? undefined}
          className={`inline-flex shrink-0 items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold ${PC_BLOCK_TONE[b.state]}`}>
          {PC_BLOCK_LABEL[b.state]}
        </span>
      </div>
      {(b.detail || b.programs.length > 0) && (
        <span className="text-[11px] text-[#64748B]">
          {b.programs.length > 0 && <>Programs: <span className="font-mono">{b.programs.join(', ')}</span>{b.detail ? '. ' : ''}</>}
          {b.detail}{b.updated_at && <> ({fmtWhen(b.updated_at)})</>}
        </span>
      )}
    </div>
  );
}

export type AiApprovalTarget = {
  key: string; name: string; status?: AiApprovalStatus; conditions?: string | null;
  /** the PCs it was found on, for a one-PC exception */
  hosts?: { host_asset_id: number; host_name: string | null }[];
  /** text offered for "approved with conditions" when none was written yet (the suggestion's conditions) */
  suggestedConditions?: string | null;
};

const BTN = 'inline-flex items-center gap-1.5 rounded-[8px] px-3 py-1.5 text-[12px] font-semibold disabled:opacity-60';
/** What each decision does (backend findings.py / tickets.py / risk_posture telemetry). */
const EFFECT: Record<AiApprovalStatus, string> = {
  approved: 'Allowed. No finding, and it adds nothing to the PC\'s risk.',
  approved_with_conditions: 'Allowed on the conditions you write. Adds nothing to the risk; the conditions show on the tool.',
  rejected: 'Not allowed. A medium finding on every PC that has it, full weight in the PC\'s Risk Posture, and a Help Desk ticket (Security) to remove it.',
  unreviewed: 'No decision. A low finding and a partial risk score.',
};
const TEXT_LABEL: Partial<Record<AiApprovalStatus, [string, string]>> = {
  approved_with_conditions: ['Conditions', 'e.g. Loopback only; no customer data in prompts'],
  rejected: ['Reason (shown on the finding, the ticket and Risk Posture)', 'e.g. Sends code to an unvetted cloud'],
};

export function AiApprovalDialog({ target, initial, onClose }: { target: AiApprovalTarget; initial?: AiApprovalStatus; onClose: () => void }) {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const enforce = hasPermission(ENFORCE_PERMISSION);
  const [status, setStatus] = useState<AiApprovalStatus>(initial ?? (target.status && target.status !== 'unreviewed' ? target.status : 'approved'));
  const [texts, setTexts] = useState<Partial<Record<AiApprovalStatus, string>>>(() => ({
    approved_with_conditions: (target.status === 'approved_with_conditions' ? target.conditions : null) ?? target.suggestedConditions ?? '',
    rejected: target.status === 'rejected' ? target.conditions ?? '' : '',
  }));
  const hosts = target.hosts ?? [];
  const [hostId, setHostId] = useState<number | ''>('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const blocks = useQuery({ queryKey: aiPcBlocksKey({ key: target.key }), queryFn: () => aiPcBlocks({ key: target.key }) });
  const actions = useQuery({ queryKey: aiPcActionsKey({ key: target.key }), queryFn: () => aiPcActions({ key: target.key }),
    enabled: hasPermission('assets:asset_inventory:view'), refetchInterval: 15_000 });
  const [block, setBlock] = useState(true);
  const [onPc, setOnPc] = useState<OnPc>('record');
  const [confirming, setConfirming] = useState(false);
  const savedBlock = blocks.data?.block_on_pcs;
  useEffect(() => { if (savedBlock != null) { setBlock(savedBlock); setOnPc(savedBlock ? 'keep' : 'record'); } }, [savedBlock]);
  const canBlock = !!blocks.data?.enabled && blocks.data.blockable !== false;
  const acting = enforce && status === 'rejected' && canBlock && onPc !== 'record';
  const planKind = onPc === 'keep' ? 'keep' : 'stop';
  const plan = useQuery({ queryKey: ['ai-inventory', 'pc-plan', target.key, planKind], queryFn: () => aiPcPlan(target.key, planKind), enabled: confirming });
  const planPcs = (plan.data?.pcs ?? []).filter((p) => !hostId || p.host_asset_id === hostId);
  const label = TEXT_LABEL[status];
  const text = (texts[status] ?? '').trim();
  const missing = !!label && !text;

  const save = async () => {
    if (acting && !confirming) { setConfirming(true); return; }
    setBusy(true);
    setError(null);
    try {
      const pcs = status !== 'rejected' || !canBlock ? {}
        : enforce ? { block_on_pcs: onPc === 'keep', block_mode: onPc === 'keep' ? 'deny_run' as const : '' as const }
        : { block_on_pcs: block };
      await setAiApproval({ catalogue_key: target.key, status, conditions: label ? text : null, asset_id: hostId || null, ...pcs });
      if (acting && onPc === 'stop') await requestAiPcAction({ key: target.key, kind: 'stop', ...(hostId ? { asset_ids: [hostId] } : {}) });
      await Promise.all([qc.invalidateQueries({ queryKey: ['ai-inventory'] }), qc.invalidateQueries({ queryKey: ['asset-detail'] })]);
      onClose();
    } catch (e: any) { // eslint-disable-line @typescript-eslint/no-explicit-any
      setError(e?.response?.data?.detail ? String(e.response.data.detail) : 'The decision could not be saved. Try again.');
    } finally {
      setBusy(false);
    }
  };

  const check = async () => {
    setError(null);
    try {
      await requestAiPcAction({ key: target.key, kind: 'preview', ...(hostId ? { asset_ids: [hostId] } : {}) });
      await qc.invalidateQueries({ queryKey: aiPcActionsKey({ key: target.key }) });
    } catch (e: any) { // eslint-disable-line @typescript-eslint/no-explicit-any
      setError(e?.response?.data?.detail ? String(e.response.data.detail) : 'The check could not be sent. Try again.');
    }
  };
  const canAct = planPcs.filter((p) => p.can).length;
  const saveLabel = !confirming ? 'Save decision'
    : onPc === 'stop' ? `Confirm: stop ${target.name} on ${canAct} PC${canAct === 1 ? '' : 's'}`
    : `Confirm: keep ${target.name} stopped`;

  return (
    <AnimatedModal isOpen onClose={onClose} size="md" title={`Decision: ${target.name}`}
      subtitle="For the whole organization, unless you limit it to one PC."
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" onClick={confirming ? () => setConfirming(false) : onClose}
            className={`${BTN} border border-[#D5DBE3] bg-white text-[#334155] hover:bg-[#F6F7FB]`}>{confirming ? 'Back' : 'Cancel'}</button>
          <button type="button" onClick={save} disabled={busy || missing || (confirming && plan.isLoading)}
            title={missing ? `Write the ${label![0].split(' (')[0].toLowerCase()} first` : undefined}
            className={`${BTN} border ${confirming ? 'border-[#B23A3A] bg-[#B23A3A] hover:bg-[#962F2F]' : 'border-[#005B96] bg-[#005B96] hover:bg-[#014A81]'} text-white`}
            data-ai-approval-save>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{saveLabel}
          </button>
        </div>
      )}>
      {confirming ? (
        <div className="flex flex-col gap-2 text-[12.5px] text-[#334155]" data-ai-pc-confirm={onPc}>
          <p className="m-0">
            {onPc === 'stop'
              ? <>CAIVA will stop <b>{target.name}</b> on the PCs below that can act. The person at each PC sees a short notice. Unsaved work in the app may be lost.</>
              : <>CAIVA will stop <b>{target.name}</b> and keep it stopped on the PCs below that can act, until you approve it again. The person at each PC sees a short notice.</>}
          </p>
          {plan.isLoading ? <span className="flex items-center gap-1.5 text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" />Checking the PCs…</span>
            : plan.isError ? <span role="alert" className="text-[#B23A3A]">The PCs could not be checked. Go back and try again.</span>
            : (
              <>
                {!plan.data?.signing && onPc === 'stop' && <span role="alert" className="text-[#B23A3A]">The server cannot sign actions yet (no signing key), so nothing would be sent.</span>}
                <span className="text-[11.5px] font-semibold text-[#64748B]">{canAct} of {planPcs.length} PCs can act</span>
                <div className="flex max-h-[240px] flex-col gap-1 overflow-y-auto rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5" data-ai-pc-plan>
                  {planPcs.map((p) => (
                    <div key={p.host_asset_id} className="flex flex-col text-[12px]" data-can={p.can}>
                      <div className="flex items-center justify-between gap-2">
                        <span className="min-w-0 truncate font-medium text-[#0F172A]">{p.host_name || `asset #${p.host_asset_id}`}</span>
                        <span className={`shrink-0 rounded-full px-2 py-[1px] text-[10.5px] font-semibold ${p.can ? 'bg-[#E7F4EC] text-[#1F7A45]' : GREY}`}>{p.can ? 'Will act' : 'Not possible'}</span>
                      </div>
                      <span className="text-[11px] text-[#64748B]">
                        {p.via ? `Agent ${p.agent_version ?? ''}${p.os_family ? ` on ${p.os_family}` : ''}, ${p.online ? 'online' : 'offline now (acts when it comes back, within 24 hours)'}${p.privileged === false ? ', no admin rights' : ''}.` : 'No agent.'}
                        {p.reason ? ` ${p.reason}` : ''}{p.note ? ` ${p.note}` : ''}
                      </span>
                    </div>
                  ))}
                  {planPcs.length === 0 && <span className="text-[#64748B]">No PC has this tool now. The decision is still saved.</span>}
                </div>
                {onPc === 'stop' && canAct > 0 && (
                  <button type="button" onClick={check} className="self-start cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold text-[#005B96] hover:underline" data-ai-pc-check>
                    Check on the PCs first (changes nothing)
                  </button>
                )}
              </>
            )}
          {!!actions.data?.actions.length && (
            <div className="flex max-h-[160px] flex-col gap-1.5 overflow-y-auto rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5">
              {actions.data.actions.map((a) => <PcActionStatus key={a.id} a={a} />)}
            </div>
          )}
          {error && <p className="m-0 text-[12px] text-[#B23A3A]" role="alert">{error}</p>}
        </div>
      ) : (
      <div className="flex flex-col gap-3 text-[12.5px] text-[#334155]" data-ai-approval={target.key}>
        <fieldset className="m-0 flex flex-col gap-1 border-0 p-0">
          <legend className="mb-1 text-[11.5px] font-semibold text-[#64748B]">
            Decision{target.status && target.status !== 'unreviewed' ? <span className="font-normal"> (now: {APPROVAL_LABEL[target.status]})</span> : null}
          </legend>
          {AI_STATUSES.map((s) => (
            <label key={s} className={`flex cursor-pointer items-start gap-2 rounded-[8px] border px-2.5 py-1.5 ${status === s ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-[#E2E5EC] hover:bg-[#F8FAFC]'}`}>
              <input type="radio" name="ai-approval" value={s} checked={status === s} onChange={() => setStatus(s)} className="mt-[3px] accent-[#005B96]" />
              <span><b className="font-semibold text-[#0F172A]">{APPROVAL_LABEL[s]}</b>
                <span className="block text-[11.5px] text-[#64748B]">{EFFECT[s]}</span></span>
            </label>
          ))}
        </fieldset>
        {label && (
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] font-semibold text-[#64748B]">{label[0]} <span className="text-[#B23A3A]" aria-hidden>*</span></span>
            <textarea value={texts[status] ?? ''} onChange={(e) => setTexts((t) => ({ ...t, [status]: e.target.value }))} rows={3} maxLength={2000}
              required aria-required placeholder={label[1]} data-ai-approval-text={status}
              className="rounded-[8px] border border-[#D5DBE3] px-2.5 py-1.5 text-[12.5px] outline-none focus:border-[#005B96]" />
          </label>
        )}
        {hosts.length > 0 && (
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] font-semibold text-[#64748B]">Applies to</span>
            <select value={hostId} onChange={(e) => setHostId(e.target.value ? Number(e.target.value) : '')} data-ai-approval-scope
              className="rounded-[8px] border border-[#D5DBE3] bg-white px-2.5 py-1.5 text-[12.5px] outline-none focus:border-[#005B96]">
              <option value="">The whole organization (every PC)</option>
              {hosts.map((h) => <option key={h.host_asset_id} value={h.host_asset_id}>Only on {h.host_name || `asset #${h.host_asset_id}`} (an exception)</option>)}
            </select>
          </label>
        )}
        {status === 'rejected' && enforce && (
          <fieldset className="m-0 flex flex-col gap-1 border-0 p-0" data-ai-approval-onpc>
            <legend className="mb-1 text-[11.5px] font-semibold text-[#64748B]">What should CAIVA do on the PCs?</legend>
            {ON_PC.map((o) => {
              const off = o.v !== 'record' && !canBlock;
              return (
                <label key={o.v} className={`flex items-start gap-2 rounded-[8px] border px-2.5 py-1.5 ${off ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'} ${onPc === o.v ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-[#E2E5EC]'}`}>
                  <input type="radio" name="ai-onpc" value={o.v} checked={onPc === o.v} disabled={off} onChange={() => setOnPc(o.v)} className="mt-[3px] accent-[#005B96]" />
                  <span><b className="font-semibold text-[#0F172A]">{o.label}</b><span className="block text-[11.5px] text-[#64748B]">{o.help}</span></span>
                </label>
              );
            })}
            {!canBlock && (
              <span className="text-[11.5px] text-[#64748B]">
                {blocks.isLoading ? 'Checking the setting…'
                  : blocks.data?.blockable === false ? 'This item has no program to stop (a library or a file). It is only recorded.'
                  : 'Stopping is off for your organization. An administrator turns on "Block rejected AI tools on PCs" in Discovery settings.'}
              </span>
            )}
          </fieldset>
        )}
        {status === 'rejected' && !enforce && (
          <label className={`flex items-start gap-2 ${canBlock ? 'cursor-pointer' : 'cursor-not-allowed'}`}>
            <input type="checkbox" checked={canBlock && block} disabled={!canBlock} onChange={(e) => setBlock(e.target.checked)}
              className="mt-[3px] accent-[#005B96]" data-ai-approval-block aria-describedby="ai-approval-block-help" />
            <span>
              <b className="font-semibold text-[#0F172A]">Also block on PCs</b>
              <span id="ai-approval-block-help" className="block text-[11.5px] text-[#64748B]">
                {blocks.isLoading ? 'Checking the setting…'
                  : blocks.isError ? 'Whether PCs can block it could not be checked.'
                  : blocks.data?.blockable === false ? 'This item has no program to stop (a library or a file), so it cannot be blocked on PCs.'
                  : !blocks.data?.enabled ? 'Off for your organization. An administrator turns on "Block rejected AI tools on PCs" in Discovery settings.'
                  : blocks.data?.unix_enabled ? 'PCs with the CAIVA agent stop its programs: Windows also blocks them from the network, Linux and Mac remove their permission to run. Nothing is uninstalled. Agentless scans only report it.'
                  : 'Windows PCs with the CAIVA agent stop its programs and block them from the network. Nothing is uninstalled. Linux and Mac computers only report it until "Also block on Linux and Mac" is on.'}
              </span>
            </span>
          </label>
        )}
        {!!blocks.data?.pcs.length && (
          <div className="flex flex-col gap-1" data-ai-approval-pcs>
            <span className="text-[11.5px] font-semibold text-[#64748B]">Blocking on PCs</span>
            <div className="flex max-h-[180px] flex-col gap-1.5 overflow-y-auto rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5">
              {blocks.data.pcs.map((b) => <PcBlockStatus key={`${b.host_asset_id}:${b.key}`} b={b} showHost />)}
            </div>
          </div>
        )}
        {!!actions.data?.actions.length && (
          <div className="flex flex-col gap-1" data-ai-approval-actions>
            <span className="text-[11.5px] font-semibold text-[#64748B]">Actions on PCs</span>
            <div className="flex max-h-[180px] flex-col gap-1.5 overflow-y-auto rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5">
              {actions.data.actions.map((a) => <PcActionStatus key={a.id} a={a} />)}
            </div>
          </div>
        )}
        {error && <p className="m-0 text-[12px] text-[#B23A3A]" role="alert">{error}</p>}
      </div>
      )}
    </AnimatedModal>
  );
}
