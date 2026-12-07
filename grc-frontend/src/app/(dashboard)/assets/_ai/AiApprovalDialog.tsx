'use client';

/**
 * Approve or reject an AI tool: POST /ai-inventory/approvals. The decision is per catalogue key across every host,
 * or (when chosen) for one host only. The backend audit-logs it and re-scores every matching item.
 */
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import { AI_STATUSES, APPROVAL_LABEL, setAiApproval, type AiApprovalStatus } from './aiApi';

export type AiApprovalTarget = { key: string; name: string; host_asset_id?: number | null; host_name?: string | null; status?: AiApprovalStatus; conditions?: string | null };

const BTN = 'inline-flex items-center gap-1.5 rounded-[8px] px-3 py-1.5 text-[12px] font-semibold disabled:opacity-60';
/** What each decision does (backend findings.py / repo_scan.py). */
const EFFECT: Record<AiApprovalStatus, string> = {
  approved: 'Allowed. No "unapproved" finding is raised for it.',
  approved_with_conditions: 'Allowed on the conditions you write. Counts as approved.',
  rejected: 'Not allowed. Raises a medium finding wherever it is found.',
  unreviewed: 'No decision. A tool on a host, or an SDK in code, raises a low finding.',
};

export function AiApprovalDialog({ target, initial, onClose }: { target: AiApprovalTarget; initial?: AiApprovalStatus; onClose: () => void }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState<AiApprovalStatus>(initial ?? (target.status && target.status !== 'unreviewed' ? target.status : 'approved'));
  const [conditions, setConditions] = useState(target.conditions ?? '');
  const [hostOnly, setHostOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await setAiApproval({
        catalogue_key: target.key, status,
        conditions: status === 'approved_with_conditions' ? conditions.trim() || null : null,
        asset_id: hostOnly && target.host_asset_id ? target.host_asset_id : null,
      });
      await Promise.all([qc.invalidateQueries({ queryKey: ['ai-inventory'] }), qc.invalidateQueries({ queryKey: ['asset-detail'] })]);
      onClose();
    } catch (e: any) { // eslint-disable-line @typescript-eslint/no-explicit-any
      setError(e?.response?.data?.detail ? String(e.response.data.detail) : 'The decision could not be saved. Try again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <AnimatedModal isOpen onClose={onClose} size="md" title={`Approval: ${target.name}`}
      subtitle="Applies to this tool on every host unless you limit it to one host."
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={`${BTN} border border-[#D5DBE3] bg-white text-[#334155] hover:bg-[#F6F7FB]`}>Cancel</button>
          <button type="button" onClick={save} disabled={busy || (status === 'approved_with_conditions' && !conditions.trim())}
            className={`${BTN} border border-[#005B96] bg-[#005B96] text-white hover:bg-[#014A81]`}>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Save decision
          </button>
        </div>
      )}>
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
        {status === 'approved_with_conditions' && (
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] font-semibold text-[#64748B]">Conditions</span>
            <textarea value={conditions} onChange={(e) => setConditions(e.target.value)} rows={3} maxLength={2000}
              placeholder="e.g. Loopback only; no customer data in prompts"
              className="rounded-[8px] border border-[#D5DBE3] px-2.5 py-1.5 text-[12.5px] outline-none focus:border-[#005B96]" />
          </label>
        )}
        {target.host_asset_id && (
          <label className="flex cursor-pointer items-center gap-2">
            <input type="checkbox" checked={hostOnly} onChange={(e) => setHostOnly(e.target.checked)} className="accent-[#005B96]" />
            Only on {target.host_name || `asset #${target.host_asset_id}`}
          </label>
        )}
        {error && <p className="m-0 text-[12px] text-[#B23A3A]" role="alert">{error}</p>}
      </div>
    </AnimatedModal>
  );
}
