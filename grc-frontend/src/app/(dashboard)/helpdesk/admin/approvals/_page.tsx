"use client";

// Approval chains admin: multi-step approvals per process (+ optional change type
// / request category). Stages run in order; approvers within a stage vote in
// parallel until the stage quorum is met; any rejection rejects the request.
// When no chain matches, the classic single-stage approval runs unchanged.
// Backend: /helpdesk/admin/approval-chains (approval_chains.py).
import { useEffect, useState } from "react";
import { useOpenRecord } from "@/lib/useQueryParam";
import { ShieldCheck, Pencil, Trash2, Plus, X } from "lucide-react";
import { Chip, Empty, ErrorBanner, Loading, PageHeader, RefreshBtn, Table, useHd } from "../../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Select, Toggle, hdCall, useConfirmDelete } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { AiSuggest } from "../../_ai_assist";
import { MultiSelectDropdown } from "@/components/ui/MultiSelectDropdown";

const BASE = "/helpdesk/admin/approval-chains";
const PROCESS_LABEL: Record<string, string> = { change: "Change", service_request: "Service request" };

type Stage = { role_codes: string[]; users: string[]; quorum: number };
type Options = { roles: { code: string; name: string; holders: number }[]; users: { email: string; name: string }[] };
type Draft = { id?: number; name: string; process: string; change_type: string; request_category: string; enabled: boolean; stages: Stage[] };

const EMPTY_STAGE: Stage = { role_codes: [], users: [], quorum: 1 };
// approver slots in a stage: each named user, plus each role's mapped users (an unmapped role = 1 slot)
const slotsOf = (s: Stage, o?: Options) => s.users.length
  + s.role_codes.reduce((n, c) => n + Math.max(1, o?.roles.find((r) => r.code === c)?.holders ?? 1), 0);
const stageError = (s: Stage, i: number, o?: Options) => {
  if (!s.role_codes.length && !s.users.length) return `Stage ${i + 1} needs at least one approver role or user.`;
  const n = slotsOf(s, o);
  if (!Number.isInteger(s.quorum) || s.quorum < 1) return `Stage ${i + 1}: the quorum must be at least 1.`;
  if (s.quorum > n) return `Stage ${i + 1} needs ${s.quorum} approvals but has only ${n} approver${n === 1 ? "" : "s"}.`;
  return null;
};
const toDraft = (c?: any): Draft => c ? {
  id: c.id, name: c.name, process: c.process, change_type: c.change_type || "", request_category: c.request_category || "",
  enabled: c.enabled !== false,
  stages: (c.stages || []).map((s: any) => ({ role_codes: s.role_codes || [], users: s.users || [], quorum: s.quorum || 1 })),
} : { name: "", process: "change", change_type: "", request_category: "", enabled: true, stages: [{ ...EMPTY_STAGE }] };

export default function ApprovalChainsAdmin() {
  const { data, loading, error, reload } = useHd<{ chains: any[] }>(BASE);
  const chains: any[] = data?.chains || [];
  const opts = useHd<Options>(`${BASE}/options`);
  const o = opts.data || undefined;
  const roleName = (code: string) => o?.roles.find((r) => r.code === code)?.name || code;
  const userName = (email: string) => o?.users.find((u) => u.email === email)?.name || email;
  const [draft, setDraft] = useState<Draft | null>(null);
  // the chain being edited is in the URL (?open=<id> / ?open=new), so Back closes the dialog and stays here
  const openP = useOpenRecord(data ? chains : undefined);
  useEffect(() => {
    setErr(null);
    setDraft(openP.isNew ? toDraft() : openP.row ? toDraft(openP.row) : null);
  }, [openP.id, !!openP.row]); // eslint-disable-line react-hooks/exhaustive-deps
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const { pending, run } = useConfirmDelete();

  const setStage = (i: number, patch: Partial<Stage>) =>
    setDraft((d) => d && { ...d, stages: d.stages.map((s, j) => (j === i ? { ...s, ...patch } : s)) });

  const save = async () => {
    if (!draft) return;
    if (!draft.name.trim()) return setErr("Give the chain a name.");
    const bad = draft.stages.map((s, i) => stageError(s, i, o)).find(Boolean);
    if (bad) return setErr(bad);
    setBusy(true); setErr(null);
    const body = {
      name: draft.name, process: draft.process, enabled: draft.enabled,
      change_type: draft.process === "change" ? draft.change_type || null : null,
      request_category: draft.process === "service_request" ? draft.request_category || null : null,
      stages: draft.stages.map((s) => ({ role_codes: s.role_codes, users: s.users, quorum: s.quorum })),
    };
    const r = draft.id ? await hdCall("put", `${BASE}/${draft.id}`, body) : await hdCall("post", BASE, body);
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't save the chain.");
    openP.close(); reload();
  };

  return (
    <div className="flex flex-col gap-4 p-6">
      <PageHeader icon={ShieldCheck} title="Approval chains"
        subtitle="Multi-step approvals: stages in order, approvers in a stage in parallel. No match = single-stage approval."
        actions={<><RefreshBtn onClick={reload} loading={loading} /><NewBtn label="New chain" onClick={() => openP.open("new")} /></>} />
      <HowThisWorks>
        When a change or service request asks for approval, the most specific enabled chain for it is used (one pinned to
        a change type or request category beats a process-wide one). Stages run in order; everyone in a stage is asked at
        once and the stage passes when its quorum of approvals is reached. Any rejection rejects the request. If no chain
        matches, the single-stage approval runs as before. Editing a chain does not change approvals already open. A chain
        can only be enabled when every stage has enough different people to reach its quorum (a person signs one stage
        only); save it disabled while you map roles in Governance → Roles. Start with <b>New chain</b>.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {opts.error && <ErrorBanner msg="Couldn't load the roles and users for the approver pickers. Refresh to try again." />}
      {loading ? <Loading what="approval chains" /> : chains.length === 0 ? (
        <Empty icon={ShieldCheck} title="No approval chains yet" hint="Approvals use the single-stage default until you add one. Create your first with New chain." />
      ) : (
        <Table head={["Name", "Applies to", "Stages", "Status", ""]}>
          {chains.map((c) => (
            <tr key={c.id} className="hover:bg-[#F9FAFC]">
              <td className="px-4 py-2.5 font-medium">{c.name}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-slate-600">
                {PROCESS_LABEL[c.process] || c.process}
                {c.change_type ? ` · ${c.change_type}` : ""}{c.request_category ? ` · ${c.request_category}` : ""}
              </td>
              <td className="px-4 py-2.5 text-[12px] text-slate-600">
                {(c.stages || []).map((s: any, i: number) => (
                  <div key={i}>{i + 1}. {[...(s.role_codes || []).map(roleName), ...(s.users || []).map(userName)].join(", ")} <span className="text-slate-400">(needs {s.quorum})</span></div>
                ))}
                {c.problem && <div className="mt-1 text-[11.5px] text-rose-700">{c.problem}</div>}
              </td>
              <td className="px-4 py-2.5"><Chip value={c.enabled ? "Active" : "Disabled"} /></td>
              <td className="px-4 py-2.5 text-right">
                <div className="inline-flex gap-1">
                  <Btn variant="subtle" icon={<Pencil size={13} />} onClick={() => openP.open(c.id)}>Edit</Btn>
                  <Btn variant="danger" icon={<Trash2 size={13} />} busy={pending === String(c.id)}
                    onClick={() => run(String(c.id), c.name, () => hdCall("delete", `${BASE}/${c.id}`), reload)}>Delete</Btn>
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}

      <Modal open={!!draft} onClose={openP.close} wide title={draft?.id ? `Approval chain — ${draft.name || "untitled"}` : "New approval chain"}
        subtitle="Open approvals keep the stages they started with."
        footer={<><Btn onClick={openP.close}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} onClick={save}>Save</Btn></>}>
        {draft && (
          <div className="flex flex-col gap-3">
            <FormError msg={err} />
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Name" required><Input value={draft.name} maxLength={120} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></Field>
              <Field label="Process" required>
                <Select value={draft.process} onChange={(e) => setDraft({ ...draft, process: e.target.value })}>
                  <option value="change">Change</option>
                  <option value="service_request">Service request</option>
                </Select>
              </Field>
              {draft.process === "change" ? (
                <Field label="Change type" hint="Blank = every change type">
                  <Select value={draft.change_type} onChange={(e) => setDraft({ ...draft, change_type: e.target.value })}>
                    <option value="">Any</option><option value="standard">Standard</option>
                    <option value="normal">Normal</option><option value="emergency">Emergency</option>
                  </Select>
                </Field>
              ) : (
                <Field label="Request category" hint="Blank = every request; matches the request's category or its catalogue category">
                  <Input value={draft.request_category} maxLength={100} onChange={(e) => setDraft({ ...draft, request_category: e.target.value })} />
                </Field>
              )}
              <div className="flex items-end"><Toggle checked={draft.enabled} onChange={(v) => setDraft({ ...draft, enabled: v })} label="Enabled" /></div>
            </div>
            <AiSuggest form="approval_chain" text={{ name: draft.name }} deps={[draft.process]} obj={draft} keys={["process", "change_type", "request_category"]} patch={(p) => setDraft((d) => d && { ...d, ...p })} />
            {draft.stages.map((s, i) => (
              <div key={i} className="rounded-lg border border-slate-200 p-3">
                <div className="mb-2 flex items-center justify-between text-[12px] font-semibold text-slate-600">
                  Stage {i + 1}
                  {draft.stages.length > 1 && (
                    <button aria-label={`Remove stage ${i + 1}`} onClick={() => setDraft({ ...draft, stages: draft.stages.filter((_, j) => j !== i) })}
                      className="text-slate-400 hover:text-rose-600"><X size={14} /></button>
                  )}
                </div>
                <div className="grid gap-3 sm:grid-cols-[1fr_1fr_110px]">
                  <Field label="Approver roles" hint="Roles from Governance → Roles; everyone mapped to the role is asked">
                    <MultiSelectDropdown title="Approver roles" triggerVariant="input" placeholder="Pick roles" forceSearch
                      items={(o?.roles || []).map((r) => ({ value: r.code, label: r.name, subLabel: r.holders ? `${r.holders} mapped user${r.holders === 1 ? "" : "s"}` : "No users mapped yet" }))}
                      selectedValues={s.role_codes} onApply={(v) => setStage(i, { role_codes: v })} />
                  </Field>
                  <Field label="Approver users" hint="Active users who must be asked">
                    <MultiSelectDropdown title="Approver users" triggerVariant="input" placeholder="Pick people" forceSearch
                      items={(o?.users || []).map((u) => ({ value: u.email, label: u.name, subLabel: u.email }))}
                      selectedValues={s.users} onApply={(v) => setStage(i, { users: v })} />
                  </Field>
                  <Field label="Quorum" hint={`Approvals needed (1–${Math.max(1, slotsOf(s, o))})`}>
                    <Input type="number" min={1} max={Math.max(1, slotsOf(s, o))} value={s.quorum} onChange={(e) => setStage(i, { quorum: Math.trunc(Number(e.target.value)) })} />
                  </Field>
                </div>
                {stageError(s, i, o) && (s.role_codes.length > 0 || s.users.length > 0) && (
                  <p className="m-0 mt-1 text-[11.5px] text-rose-700">{stageError(s, i, o)}</p>
                )}
              </div>
            ))}
            {draft.stages.length < 10 && (
              <Btn icon={<Plus size={14} />} onClick={() => setDraft({ ...draft, stages: [...draft.stages, { ...EMPTY_STAGE }] })}>Add stage</Btn>
            )}
          </div>
        )}
      </Modal>
    </div>
  );
}
