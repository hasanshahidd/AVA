'use client';

/*
 * Software enforcement on PCs (backend software_enforce/, enforceApi.ts), for any software found on PCs:
 *   - SoftwareEnforceDialog: reject (record only / stop now / stop and keep stopped) or allow again; for every PC
 *     where it is found, or one PC. Before acting it lists each PC with the exact folders it would act in and whether
 *     it can act or why not; "Check on the PCs first" asks each PC to list exactly the files and processes it would
 *     touch, changing nothing. Opened from an asset's Software tab and from Inventory > Software.
 *   - EnforcementHistory: every decision and action, newest first (Inventory > Software > "Enforcement history").
 *   - ProtectedSoftwareCard: the protected list and the uninstall switch, on the Software page ("Software control
 *     settings"); ProtectedSoftwareSummary: the read-only view of it with a link, in AI discovery settings.
 * AI tools keep their own dialog (AiApprovalDialog), which calls the same actions with target_type "ai".
 */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import {
  ACTION_LABEL, ACTION_TONE, blockLabel, enforceAction, enforceActions, enforceDecide, enforceDecisions, enforceKeys,
  enforcePlan, normalKey, protectedSettings, saveProtectedSettings, softwareKey, type Decision, type PcAction, type ProtectedSettings, type TargetType,
} from './enforceApi';

const BTN = 'inline-flex items-center gap-1.5 rounded-[8px] px-3 py-1.5 text-[12px] font-semibold disabled:opacity-60';
const GREY = 'bg-[#F1F4F6] text-[#64748B]';
const HISTORY_HREF = '/assets?tab=software&sw.enf=1';
const when = (s: string | null) => (s ? new Date(s).toLocaleString() : '');
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const errText = (e: any, fallback: string) => (e?.response?.data?.detail ? String(e.response.data.detail) : fallback);

export const KIND_LABEL: Record<PcAction['kind'], string> = { stop: 'stop now', preview: 'check', keep: 'keep stopped', unkeep: 'allow again', uninstall: 'uninstall' };

/** One stop / check on one PC: state, what it did, and for a check the exact files and processes. */
export function PcActionLine({ a }: { a: PcAction }) {
  const r = a.result;
  const counts = r.stopped || r.still_running ? `Stopped ${r.stopped ?? 0}${r.still_running ? `, ${r.still_running} still running` : ''}. ` : '';
  return (
    <div className="flex flex-col gap-0.5 text-[12px]" data-sw-action={a.id} data-state={a.state}>
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate font-medium text-[#0F172A]">
          {a.host_name || `asset #${a.host_asset_id}`} <span className="font-normal text-[#64748B]">({a.name ?? a.key}, {KIND_LABEL[a.kind]}{a.via === 'agentless' ? ', agentless login' : ''})</span>
        </span>
        <span className={`inline-flex shrink-0 items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold ${ACTION_TONE[a.state]}`}>{ACTION_LABEL[a.state]}</span>
      </div>
      <span className="text-[11px] text-[#64748B]">
        {counts}{a.programs.length > 0 && <>Programs: <span className="font-mono">{a.programs.join(', ')}</span>. </>}
        {a.detail}{r.notice ? ' The person at the PC was told.' : ''}{(a.finished_at || a.requested_at) && <> ({when(a.finished_at || a.requested_at)})</>}
      </span>
      {(a.kind === 'preview' || a.kind === 'uninstall') && (r.uninstall || r.uninstall_why) ? (
        <span className="text-[11px] text-[#475569]" style={{ overflowWrap: 'anywhere' }} data-sw-uninstall>
          {r.uninstall ? <>{a.kind === 'preview' ? 'Uninstall would run: ' : 'Ran: '}<span className="font-mono">{r.uninstall}</span></> : <>Uninstall: {r.uninstall_why}</>}
        </span>
      ) : null}
      {a.kind === 'preview' && (r.files?.length || r.processes?.length) ? (
        <details className="text-[11px] text-[#475569]">
          <summary className="cursor-pointer font-semibold text-[#005B96]">What it would touch: {r.files?.length ?? 0} files, {r.processes?.length ?? 0} running processes</summary>
          <ul className="m-0 mt-1 max-h-[140px] list-none overflow-y-auto p-0 font-mono" data-sw-preview>
            {(r.processes ?? []).map((p) => <li key={`p${p.pid}`}>stop pid {p.pid}: {p.path}</li>)}
            {(r.files ?? []).map((f) => <li key={f}>{f}</li>)}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

type OnPc = 'record' | 'stop' | 'keep' | 'uninstall' | 'allow';
const CHOICES: { v: OnPc; label: string; help: string }[] = [
  { v: 'record', label: 'Reject, record only', help: 'Nothing changes on the PCs. The decision shows on the software.' },
  { v: 'stop', label: 'Reject and stop it now', help: 'One time: each PC ends the programs that run from this software\'s own install folder and tells the person at the PC. It can be started again.' },
  { v: 'keep', label: 'Reject, stop it and keep it stopped', help: 'Each PC ends it now and keeps it stopped (agent PCs every 5 minutes, agentless PCs at each agentless read), blocks it from the network and stops its program files from starting (Windows: deny run; Linux and Mac: remove run permission). Allowing it again undoes all of it exactly. Nothing is uninstalled.' },
  { v: 'allow', label: 'Allow again', help: 'Removes the rejection. Anything kept stopped is put back exactly as it was.' },
];
const UNINSTALL_CHOICE = { v: 'uninstall' as const, label: 'Reject and uninstall it',
  help: 'Each PC ends it and runs its own silent uninstaller (Windows Installer, the quiet uninstall entry, Inno Setup or NSIS; Linux: its package), only the exact command a check showed you, then checks it is really gone. This cannot be undone.' };

const BROWSER_CHOICES: { v: OnPc; label: string; help: string }[] = [
  { v: 'record', label: 'Reject, record only', help: 'Nothing changes on the PCs. The decision is saved and shown.' },
  { v: 'keep', label: 'Reject and block it in the browsers', help: 'Chrome and Edge (and Firefox for websites) on each PC get it in their block list by browser policy: the site does not open, the extension cannot be installed or run. The organization\'s own browser policy is never changed. Allowing it again removes exactly what CAIVA added.' },
  { v: 'allow', label: 'Allow again', help: 'Removes the rejection and takes it out of the browsers\' block list.' },
];

export type EnforceTarget = { name: string; publisher?: string | null;
  /** limit to one PC (an exception for that PC); omit = every PC where it is found */
  asset?: { id: number; name: string | null } };

export type SoftwareEnforceDialogProps = {
  target: EnforceTarget;
  onClose: () => void;
  /** default 'software'. 'web_domain' / 'browser_extension': the exact host (chatgpt.com) / extension id, given as
   * targetKey; the server checks and lower-cases it. Choices are then record / block in the browsers / allow. */
  targetType?: Extract<TargetType, 'software' | 'browser_extension' | 'web_domain'>;
  /** the target key; default for software: name|publisher */
  targetKey?: string;
  /** a website / extension of this known AI tool (catalogue key, e.g. 'chatgpt'): rejecting or allowing it also saves
   * the AI tool's approval (rejected / approved, same PC scope and reason), so every AI page shows one status */
  aiToolKey?: string;
};

export function SoftwareEnforceDialog({ target, onClose, targetType = 'software', targetKey, aiToolKey }: SoftwareEnforceDialogProps) {
  const qc = useQueryClient();
  const isBrowser = targetType !== 'software';
  const key = targetKey ?? softwareKey(target.name, target.publisher);
  const ids = target.asset ? [target.asset.id] : undefined;
  const [choice, setChoice] = useState<OnPc>(isBrowser ? 'keep' : 'stop');
  const [reason, setReason] = useState('');
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [typed, setTyped] = useState('');
  const acting = choice === 'stop' || choice === 'keep' || choice === 'uninstall';
  const uninstall = choice === 'uninstall';
  const settings = useQuery({ queryKey: enforceKeys.settings, queryFn: protectedSettings, enabled: !isBrowser });
  const choices = isBrowser ? BROWSER_CHOICES : settings.data?.uninstall ? [...CHOICES.slice(0, 3), UNINSTALL_CHOICE, CHOICES[3]] : CHOICES;
  const plan = useQuery({ queryKey: ['software-enforcement', 'plan', key, choice, target.asset?.id ?? null],
    queryFn: () => enforcePlan({ target_type: targetType, target_key: key, kind: choice === 'keep' ? 'keep' : uninstall ? 'uninstall' : 'stop', asset_ids: ids,
      decide_for: target.asset?.id }),
    enabled: confirming && acting, refetchInterval: confirming && uninstall ? 15_000 : false });   // a check's result arrives later
  const actions = useQuery({ queryKey: enforceKeys.actions({ target_type: 'software', target_key: key }),
    queryFn: () => enforceActions({ target_type: 'software', target_key: key }), refetchInterval: 15_000, enabled: !isBrowser });
  const shown = (actions.data ?? []).filter((a) => !target.asset || a.host_asset_id === target.asset.id).sort((a, b) => b.id - a.id);   // newest first
  // what is decided now: this scope's own decision (one PC: else the organization's), and each PC's result
  const decided = useQuery({ queryKey: enforceKeys.decisions, queryFn: enforceDecisions });
  const nk = normalKey(targetType, key);
  const mine = (decided.data ?? []).filter((d) => d.target_key === nk);
  const current = mine.find((d) => d.asset_id === (target.asset?.id ?? null)) ?? (target.asset ? mine.find((d) => d.asset_id === null) : undefined);
  const pcStates = (current?.blocks ?? []).filter((b) => !target.asset || b.asset_id === target.asset.id);
  const [prefilled, setPrefilled] = useState(false);
  useEffect(() => {   // reopened: start from the current decision, not a blank choice
    if (prefilled || !decided.isSuccess) return;
    setPrefilled(true);
    if (!current) return;
    setChoice(current.status === 'allowed' ? 'allow' : current.keep_stopped ? 'keep' : 'record');
    setReason(current.reason ?? '');
  }, [prefilled, decided.isSuccess, current]);
  const canAct = (plan.data?.pcs ?? []).filter((p) => p.can).length;
  const missing = choice !== 'allow' && !reason.trim();
  const typedOk = !uninstall || typed.trim() === (plan.data?.name ?? '').trim();   // the server checks the same

  const refresh = () => qc.invalidateQueries({ queryKey: enforceKeys.all });
  const save = async () => {
    if (acting && !confirming) { setConfirming(true); return; }
    setBusy(true);
    setError(null);
    try {
      await enforceDecide({ target_type: targetType, target_key: key, status: choice === 'allow' ? 'allowed' : 'rejected',
        keep_stopped: choice === 'keep', reason: choice === 'allow' ? undefined : reason.trim(), asset_id: target.asset?.id,
        ai_tool_key: isBrowser ? aiToolKey : undefined });
      if (choice === 'stop') await enforceAction({ target_type: 'software', target_key: key, kind: 'stop', asset_ids: ids });
      if (uninstall) await enforceAction({ target_type: 'software', target_key: key, kind: 'uninstall', asset_ids: ids,
        confirm: typed.trim() });
      await refresh();
      onClose();
    } catch (e) {
      setError(errText(e, 'The decision could not be saved. Try again.'));
    } finally {
      setBusy(false);
    }
  };
  const check = async () => {
    setError(null);
    try {
      await enforceAction({ target_type: 'software', target_key: key, kind: 'preview', asset_ids: ids });
      await refresh();
    } catch (e) {
      setError(errText(e, 'The check could not be sent. Try again.'));
    }
  };
  const where = target.asset ? `on ${target.asset.name || `asset #${target.asset.id}`}` : isBrowser ? 'on every PC' : 'on every PC where it is found';
  const saveLabel = !confirming ? 'Save decision' : uninstall ? `Confirm: uninstall ${target.name} on ${canAct} PC${canAct === 1 ? '' : 's'}` : isBrowser ? `Confirm: block ${target.name} on ${canAct} PC${canAct === 1 ? '' : 's'}` : choice === 'stop' ? `Confirm: stop ${target.name} on ${canAct} PC${canAct === 1 ? '' : 's'}`
    : `Confirm: keep ${target.name} stopped on ${canAct} PC${canAct === 1 ? '' : 's'}`;

  return (
    <AnimatedModal isOpen onClose={onClose} size="md" title={`${target.name}: reject or allow`} subtitle={`${target.publisher ? `${target.publisher}. ` : ''}Applies ${where}.`}
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" onClick={confirming ? () => setConfirming(false) : onClose}
            className={`${BTN} border border-[#D5DBE3] bg-white text-[#334155] hover:bg-[#F6F7FB]`}>{confirming ? 'Back' : 'Cancel'}</button>
          <button type="button" onClick={save} disabled={busy || missing || (confirming && (plan.isLoading || plan.isError || (uninstall && (!canAct || !typedOk))))} title={missing ? 'Write the reason first' : undefined}
            className={`${BTN} border text-white ${confirming ? 'border-[#B23A3A] bg-[#B23A3A] hover:bg-[#962F2F]' : 'border-[#005B96] bg-[#005B96] hover:bg-[#014A81]'}`} data-sw-save>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{saveLabel}
          </button>
        </div>
      )}>
      <div className="flex flex-col gap-3 px-5 py-4 text-[12.5px] text-[#334155]" data-sw-enforce={key}>
        {confirming ? (
          <>
            <p className="m-0">
              {uninstall ? <>CAIVA will stop <b>{target.name}</b> and uninstall it from the PCs below that can act, each with the exact command shown. <b className="text-[#B23A3A]">This cannot be undone.</b> PCs without a recent check show "Check on the PCs first".</>
                : isBrowser ? <>CAIVA will block <b>{target.name}</b> in the browsers of the PCs below that can act, until you allow it again. It also stops the next visit or install, not only where it was seen.</>
                : choice === 'stop' ? <>CAIVA will stop <b>{target.name}</b> on the PCs below that can act. The person at each PC sees a short notice. Unsaved work in it may be lost.</>
                : <>CAIVA will stop <b>{target.name}</b> and keep it stopped on the PCs below that can act, until you allow it again. The person at each PC sees a short notice.</>}
            </p>
            {plan.isLoading ? <span className="flex items-center gap-1.5 text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" />Checking the PCs…</span>
              : plan.isError ? <span role="alert" className="text-[#B23A3A]">{errText(plan.error, 'The PCs could not be checked. Go back and try again.')}</span>
              : (
                <>
                  {!plan.data?.signing && <span role="alert" className="text-[#B23A3A]">The server cannot sign actions yet (no signing key), so nothing would be sent.</span>}
                  <span className="text-[11.5px] font-semibold text-[#64748B]">{canAct} of {plan.data?.pcs.length ?? 0} PCs can act</span>
                  <div className="flex max-h-[240px] flex-col gap-1 overflow-y-auto rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5" data-sw-plan>
                    {(plan.data?.pcs ?? []).map((p) => (
                      <div key={p.host_asset_id} className="flex flex-col text-[12px]" data-can={p.can}>
                        <div className="flex items-center justify-between gap-2">
                          <span className="min-w-0 truncate font-medium text-[#0F172A]">{p.host_name || `asset #${p.host_asset_id}`}</span>
                          <span className={`shrink-0 rounded-full px-2 py-[1px] text-[10.5px] font-semibold ${p.can ? 'bg-[#E7F4EC] text-[#1F7A45]' : GREY}`}>{p.can ? 'Will act' : 'Not possible'}</span>
                        </div>
                        {p.where.length > 0 && <span className="font-mono text-[11px] text-[#475569]" style={{ overflowWrap: 'anywhere' }}>Only inside: {p.where.join(', ')}</span>}
                        {uninstall && p.command && <span className="font-mono text-[11px] text-[#0F172A]" style={{ overflowWrap: 'anywhere' }} data-sw-command>Will run: {p.command}</span>}
                        <span className="text-[11px] text-[#64748B]">
                          {p.via === 'agent' ? `Agent ${p.agent_version ?? ''}${p.os_family ? ` on ${p.os_family}` : ''}, ${p.online ? 'online' : 'offline now (acts when it comes back, within 24 hours)'}${p.privileged === false ? ', no admin rights' : ''}.`
                            : p.via === 'agentless' ? `No agent: CAIVA logs in with this PC's agentless login${p.os_family ? ` (${p.os_family})` : ''} and acts at once.` : 'No agent.'}
                          {p.reason ? ` ${p.reason}` : ''}{p.note ? ` ${p.note}` : ''}
                        </span>
                      </div>
                    ))}
                    {!plan.data?.pcs.length && <span className="text-[#64748B]">No PC has it now. The decision is still saved.</span>}
                  </div>
                  {canAct > 0 && !isBrowser && (
                    <button type="button" onClick={check} className="self-start cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold text-[#005B96] hover:underline" data-sw-check>
                      Check on the PCs first: list exactly what would be touched (changes nothing)
                    </button>
                  )}
                  {uninstall && !isBrowser && (plan.data?.pcs ?? []).length > 0 && canAct === 0 && (
                    <button type="button" onClick={check} className="self-start cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold text-[#005B96] hover:underline" data-sw-check>
                      Check on the PCs: find each PC's exact uninstall command (changes nothing)
                    </button>
                  )}
                  {uninstall && canAct > 0 && (
                    <label className="flex flex-col gap-1">
                      <span className="text-[11.5px] font-semibold text-[#B23A3A]">This uninstalls it from {canAct} PC{canAct === 1 ? '' : 's'} and cannot be undone. Type <b>{plan.data?.name}</b> to confirm.</span>
                      <input value={typed} onChange={(e) => setTyped(e.target.value)} aria-label="Type the software name to confirm" data-sw-typed
                        className="rounded-[8px] border border-[#D5DBE3] px-2.5 py-1.5 text-[12.5px] outline-none focus:border-[#B23A3A]" />
                    </label>
                  )}
                </>
              )}
          </>
        ) : (
          <>
            {current && (
              <div className="flex flex-col gap-0.5 rounded-[8px] border border-[#E2E5EC] bg-[#F8FAFC] px-2.5 py-1.5 text-[12px]" data-sw-current={current.status}>
                <span><b className="text-[#0F172A]">Now: {current.status === 'allowed' ? 'Allowed' : current.keep_stopped ? (isBrowser ? 'Rejected and blocked in the browsers' : 'Rejected and kept stopped') : 'Rejected (record only)'}</b>
                  {current.asset_id === null && target.asset ? ' (for all PCs)' : ''}{current.reason ? `: ${current.reason}` : ''}{current.decided_at ? ` (${when(current.decided_at)})` : ''}</span>
                {pcStates.map((b) => (
                  <span key={b.asset_id} className="text-[11px] text-[#475569]" data-sw-pc-state={b.state}>
                    {target.asset ? 'This PC' : `asset #${b.asset_id}`}: <b>{blockLabel(b.state, nk)}</b>{b.detail ? `. ${b.detail}` : ''}
                  </span>
                ))}
              </div>
            )}
            <fieldset className="m-0 flex flex-col gap-1 border-0 p-0">
              <legend className="mb-1 text-[11.5px] font-semibold text-[#64748B]">What should CAIVA do?</legend>
              {choices.map((o) => (
                <label key={o.v} className={`flex cursor-pointer items-start gap-2 rounded-[8px] border px-2.5 py-1.5 ${choice === o.v ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-[#E2E5EC] hover:bg-[#F8FAFC]'}`}>
                  <input type="radio" name="sw-choice" value={o.v} checked={choice === o.v} onChange={() => setChoice(o.v)} className="mt-[3px] accent-[#005B96]" />
                  <span><b className="font-semibold text-[#0F172A]">{o.label}</b><span className="block text-[11.5px] text-[#64748B]">{o.help}</span></span>
                </label>
              ))}
            </fieldset>
            {choice !== 'allow' && (
              <label className="flex flex-col gap-1">
                <span className="text-[11.5px] font-semibold text-[#64748B]">Reason (shown with the decision) <span className="text-[#B23A3A]" aria-hidden>*</span></span>
                <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={2000} required aria-required placeholder="e.g. Not approved for use at the bank"
                  className="rounded-[8px] border border-[#D5DBE3] px-2.5 py-1.5 text-[12.5px] outline-none focus:border-[#005B96]" data-sw-reason />
              </label>
            )}
            <span className="text-[11.5px] text-[#64748B]">{isBrowser ? 'CAIVA adds only this exact site (and its subdomains) or this exact extension id to the browsers\' block list.' : <>CAIVA acts only inside the install folder (or on the package) each PC recorded for it, never on a name alone. System software, drivers, the CAIVA agent, security tools and your protected list are never touched.</>}</span>
          </>
        )}
        {shown.length > 0 && (
          <div className="flex flex-col gap-1" data-sw-actions>
            <span className="text-[11.5px] font-semibold text-[#64748B]">Actions on PCs (<Link href={HISTORY_HREF} className="text-[#005B96] hover:underline">all enforcement history</Link>)</span>
            <div className="flex max-h-[200px] flex-col gap-1.5 overflow-y-auto rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5">
              {shown.map((a) => <PcActionLine key={a.id} a={a} />)}
            </div>
          </div>
        )}
        {error && <p className="m-0 text-[12px] text-[#B23A3A]" role="alert">{error}</p>}
      </div>
    </AnimatedModal>
  );
}

/** Every decision with its kept-stopped PCs, and every action, newest first. */
export function EnforcementHistory() {
  const decisions = useQuery({ queryKey: enforceKeys.decisions, queryFn: enforceDecisions });
  const actions = useQuery({ queryKey: enforceKeys.actions({ history: true }), queryFn: () => enforceActions({ history: true }), refetchInterval: 30_000 });
  if (decisions.isLoading || actions.isLoading) return <span className="flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Loading…</span>;
  if (decisions.isError || actions.isError) return <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">The history could not be loaded. Close and open it again.</p>;
  return (
    <div className="flex flex-col gap-3 text-[12.5px]" data-sw-history>
      <section className="flex flex-col gap-1.5">
        <h3 className="m-0 text-[12px] font-semibold text-[#64748B]">Decisions</h3>
        {(decisions.data ?? []).map((d: Decision) => (
          <div key={d.id} className="rounded-[8px] border border-[#E2E5EC] px-2.5 py-1.5">
            <div className="flex items-center justify-between gap-2">
              <b className="min-w-0 truncate text-[#0F172A]">{d.name}{d.asset_id ? <span className="font-normal text-[#64748B]"> (one PC: <Link href={`/assets/${d.asset_id}`} className="text-[#005B96] hover:underline">asset #{d.asset_id}</Link>)</span> : null}</b>
              <span className={`shrink-0 rounded-full px-2 py-[1px] text-[10.5px] font-semibold ${d.status === 'rejected' ? 'bg-[#FBEAEA] text-[#B23A3A]' : 'bg-[#E7F4EC] text-[#1F7A45]'}`}>
                {d.status === 'rejected' ? (d.keep_stopped ? 'Rejected, kept stopped' : 'Rejected') : 'Allowed'}
              </span>
            </div>
            <span className="block text-[11px] text-[#64748B]">{d.reason}{d.decided_at ? ` (${when(d.decided_at)})` : ''}</span>
            {(d.blocks ?? []).map((b) => (
              <span key={b.asset_id} className="block text-[11px] text-[#475569]">
                <Link href={`/assets/${b.asset_id}?tab=software`} className="text-[#005B96] hover:underline">asset #{b.asset_id}</Link>: {blockLabel(b.state, d.target_key)}{b.detail ? `. ${b.detail}` : ''}
              </span>
            ))}
          </div>
        ))}
        {!decisions.data?.length && <span className="text-[#64748B]">No software has been rejected yet. AI tools' decisions are on the AI pages.</span>}
      </section>
      <section className="flex flex-col gap-1.5">
        <h3 className="m-0 text-[12px] font-semibold text-[#64748B]">Actions on PCs (software and AI tools)</h3>
        {(actions.data ?? []).map((a) => <PcActionLine key={a.id} a={a} />)}
        {!actions.data?.length && <span className="text-[#64748B]">No action has been sent to a PC yet.</span>}
      </section>
    </div>
  );
}

/** The protected list (Discovery settings, next to the AI blocking switches): built-in part read-only, the rest editable. */
/** Read-only: what is protected and whether uninstall is on, with a link to the one place to change them (the
 * Software page's "Software control settings"). Shown in AI discovery settings. */
export function ProtectedSoftwareSummary() {
  const q = useQuery({ queryKey: enforceKeys.settings, queryFn: protectedSettings });
  if (q.isLoading) return <span className="flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Loading…</span>;
  if (q.isError || !q.data) return <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">The protected list could not be loaded.</p>;
  const d = q.data;
  const cats = d.category_choices.filter((c) => d.categories.includes(c.key)).map((c) => c.label);
  return (
    <div className="flex flex-col gap-1 text-[12.5px] text-[#334155]" data-sw-protected-summary>
      <span className="text-[11.5px] text-[#64748B]">CAIVA never stops, blocks or removes protected software (AI tools included). Always protected: {d.builtin.join('; ')}.</span>
      <span>Also protected: {[...cats.map((c) => `all ${c} software`), ...d.items.map((it) => it.name)].join(', ') || 'nothing else'}.</span>
      <span data-sw-uninstall-state={d.uninstall ? 'on' : 'off'}>Uninstall on PCs: <b className={d.uninstall ? 'text-[#B23A3A]' : 'text-[#0F172A]'}>{d.uninstall ? 'On' : 'Off'}</b></span>
      <Link href="/assets?tab=software&sw.set=1" className="text-[12px] font-semibold text-[#005B96] hover:underline">Change on the Software page →</Link>
    </div>
  );
}

export function ProtectedSoftwareCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: enforceKeys.settings, queryFn: protectedSettings });
  const save = useMutation({ mutationFn: saveProtectedSettings, onSuccess: (d: ProtectedSettings) => { qc.setQueryData(enforceKeys.settings, d); qc.invalidateQueries({ queryKey: enforceKeys.all }); } });
  const [name, setName] = useState('');
  const [publisher, setPublisher] = useState('');
  if (q.isLoading) return <span className="flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Loading…</span>;
  if (q.isError || !q.data) return <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">The protected list could not be loaded.</p>;
  const d = q.data;
  const put = (categories: string[], items: { name: string; publisher: string }[], uninstall = d.uninstall) => save.mutate({ categories, items, uninstall });
  return (
    <div className="flex flex-col gap-2 text-[12.5px] text-[#334155]" data-sw-protected>
      <p className="m-0 text-[11.5px] text-[#64748B]">CAIVA never stops, blocks or removes protected software, whoever asks. Always protected: {d.builtin.join('; ')}.</p>
      {d.category_choices.map((c) => (
        <label key={c.key} className="flex cursor-pointer items-center gap-2">
          <input type="checkbox" checked={d.categories.includes(c.key)} disabled={save.isPending} className="accent-[#005B96]"
            onChange={(e) => put(e.target.checked ? [...d.categories, c.key] : d.categories.filter((k) => k !== c.key), d.items)} />
          Protect all {c.label} software
        </label>
      ))}
      <label className="flex cursor-pointer items-start gap-2 rounded-[8px] border border-[#F3D3D3] bg-[#FFF8F8] px-2.5 py-1.5" data-sw-uninstall-switch>
        <input type="checkbox" checked={d.uninstall} disabled={save.isPending} className="mt-[3px] accent-[#B23A3A]"
          onChange={(e) => put(d.categories, d.items, e.target.checked)} />
        <span><b className="font-semibold text-[#0F172A]">Allow uninstall on PCs</b>
          <span className="block text-[11.5px] text-[#64748B]">Adds &quot;Reject and uninstall it&quot; for rejected software. Each uninstall is confirmed by name, runs only the exact command a check on the PC showed, and <b className="text-[#B23A3A]">cannot be undone</b>. Off by default.</span></span>
      </label>
      <span className="text-[11.5px] font-semibold text-[#64748B]">Also protect (exact name, publisher optional)</span>
      {d.items.map((it, i) => (
        <span key={`${it.name}|${it.publisher}`} className="flex items-center justify-between gap-2 rounded-[7px] border border-[#E2E5EC] px-2 py-1">
          <span>{it.name}{it.publisher ? <span className="text-[#64748B]"> ({it.publisher})</span> : null}</span>
          <button type="button" disabled={save.isPending} onClick={() => put(d.categories, d.items.filter((_, j) => j !== i))}
            className="cursor-pointer border-0 bg-transparent p-0 text-[11.5px] font-semibold text-[#B23A3A] hover:underline">Remove</button>
        </span>
      ))}
      <form className="flex flex-wrap items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); if (name.trim()) { put(d.categories, [...d.items, { name: name.trim(), publisher: publisher.trim() }]); setName(''); setPublisher(''); } }}>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Software name" maxLength={300} aria-label="Software name"
          className="min-w-0 flex-1 rounded-[7px] border border-[#D5DBE3] px-2 py-1 text-[12px] outline-none focus:border-[#005B96]" />
        <input value={publisher} onChange={(e) => setPublisher(e.target.value)} placeholder="Publisher" maxLength={300} aria-label="Publisher"
          className="min-w-0 flex-1 rounded-[7px] border border-[#D5DBE3] px-2 py-1 text-[12px] outline-none focus:border-[#005B96]" />
        <button type="submit" disabled={!name.trim() || save.isPending} className={`${BTN} border border-[#005B96] bg-white text-[#005B96] hover:bg-[#EFF5FA]`}>Add</button>
      </form>
      {save.isError && <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">{errText(save.error, 'The change was not saved. Try again.')}</p>}
    </div>
  );
}
