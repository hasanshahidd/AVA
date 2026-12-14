'use client';

/**
 * Approve or reject an AI tool: POST /ai-inventory/approvals. Opened from AI Observability > AI tools. One decision
 * covers the tool for the whole organization; "Only on one PC" records an exception for that PC. Approving with conditions
 * needs the conditions, rejecting needs the reason (both shown wherever the decision shows). The backend audit-logs
 * it and re-scores every matching item.
 */
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import { AI_STATUSES, APPROVAL_LABEL, setAiApproval, type AiApprovalStatus } from './aiApi';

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
  const [status, setStatus] = useState<AiApprovalStatus>(initial ?? (target.status && target.status !== 'unreviewed' ? target.status : 'approved'));
  const [texts, setTexts] = useState<Partial<Record<AiApprovalStatus, string>>>(() => ({
    approved_with_conditions: (target.status === 'approved_with_conditions' ? target.conditions : null) ?? target.suggestedConditions ?? '',
    rejected: target.status === 'rejected' ? target.conditions ?? '' : '',
  }));
  const hosts = target.hosts ?? [];
  const [hostId, setHostId] = useState<number | ''>('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = TEXT_LABEL[status];
  const text = (texts[status] ?? '').trim();
  const missing = !!label && !text;

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await setAiApproval({ catalogue_key: target.key, status, conditions: label ? text : null, asset_id: hostId || null });
      await Promise.all([qc.invalidateQueries({ queryKey: ['ai-inventory'] }), qc.invalidateQueries({ queryKey: ['asset-detail'] })]);
      onClose();
    } catch (e: any) { // eslint-disable-line @typescript-eslint/no-explicit-any
      setError(e?.response?.data?.detail ? String(e.response.data.detail) : 'The decision could not be saved. Try again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <AnimatedModal isOpen onClose={onClose} size="md" title={`Decision: ${target.name}`}
      subtitle="For the whole organization, unless you limit it to one PC."
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={`${BTN} border border-[#D5DBE3] bg-white text-[#334155] hover:bg-[#F6F7FB]`}>Cancel</button>
          <button type="button" onClick={save} disabled={busy || missing} title={missing ? `Write the ${label![0].split(' (')[0].toLowerCase()} first` : undefined}
            className={`${BTN} border border-[#005B96] bg-[#005B96] text-white hover:bg-[#014A81]`} data-ai-approval-save>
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
        {error && <p className="m-0 text-[12px] text-[#B23A3A]" role="alert">{error}</p>}
      </div>
    </AnimatedModal>
  );
}
