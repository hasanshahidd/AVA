"use client";

/**
 * Create / edit a saved reply and its macro actions. Same store as canned
 * responses (POST/PUT /helpdesk/saved-replies {title, message, actions}); the
 * server re-validates every action against this tenant's statuses, priorities,
 * teams and agents. Private file: not a route.
 */
import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, Select, Textarea, hdCall } from "../_admin";
import { AiSuggest } from "../_ai_assist";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import { toEditorHtml } from "@/components/editor/content";
import { RichEditor } from "@/components/editor/RichEditor";

export type MacroAction = { action_type: string; value: string };

export const ACTION_TYPES = [
  "Set Status", "Set Priority", "Set Team", "Set Ticket Type", "Assign Agent", "Assign to Me",
  "Add Tag", "Remove Tag", "Add Comment",
] as const;

const opts = (xs: string[]) => xs.map((x) => ({ value: x, label: x }));

function useChoices() {
  const meta = useHd<any>("/helpdesk/meta");
  const teams = useHd<any>("/helpdesk/teams");
  const agents = useHd<any>("/helpdesk/agents");
  const tags = useHd<any>("/helpdesk/tags");
  return (type: string) => {
    switch (type) {
      case "Set Status": return opts((meta.data?.statuses || []).map((s: any) => s.name));
      case "Set Priority": return opts(meta.data?.priorities || []);
      case "Set Ticket Type": return opts(meta.data?.ticket_types || []);
      case "Set Team": return opts((teams.data?.teams || []).filter((t: any) => !t.disabled).map((t: any) => t.name));
      case "Assign Agent": return (agents.data?.agents || []).filter((a: any) => a.is_active && a.can_work !== false)
        .map((a: any) => ({ value: a.email, label: a.agent_name || a.email }));
      case "Add Tag": case "Remove Tag": return opts((tags.data?.tags || []).map((t: any) => t.name));
      default: return [];
    }
  };
}

function ValueInput({ a, choices, onChange }: { a: MacroAction; choices: { value: string; label: string }[]; onChange: (v: string) => void }) {
  if (a.action_type === "Assign to Me") return <span className="self-center text-[12px] text-slate-400">The agent applying the macro</span>;
  if (a.action_type === "Add Comment") {
    return <div className="min-w-0 flex-1"><RichEditor value={a.value} onChange={onChange} compact minHeight={60} placeholder="Internal note added to the ticket" /></div>;
  }
  return (
    <ComboBoxInput ariaLabel={`${a.action_type} value`} value={a.value} onChange={onChange} options={choices}
      allowCustom={a.action_type === "Add Tag"} displayLabelInsteadOfValue={a.action_type === "Assign Agent"}
      placeholder={a.action_type === "Add Tag" ? "Pick or type a new tag" : "— Select —"}
      emptyText={a.action_type === "Add Tag" ? "New tag — press Enter to use it." : "Nothing to pick — create it in Settings first."} />
  );
}

export function MacroForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const [title, setTitle] = useState(row?.title || "");
  const [message, setMessage] = useState(row?.message || "");
  const [actions, setActions] = useState<MacroAction[]>(row?.actions || []);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const choices = useChoices();

  const setAt = (i: number, patch: Partial<MacroAction>) => setActions((xs) => xs.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  const save = async () => {
    if (!title.trim()) return setErr("Give it a title.");
    if (!message.trim() && !actions.length) return setErr("Add reply text, at least one action, or both.");
    const blank = actions.find((a) => a.action_type !== "Assign to Me" && !a.value.trim());
    if (blank) return setErr(`Pick a value for “${blank.action_type}”.`);
    setBusy(true); setErr(null);
    const body = { title: title.trim(), message, actions };
    const r = row ? await hdCall("put", `/helpdesk/saved-replies/${encodeURIComponent(row.name)}`, body)
      : await hdCall("post", "/helpdesk/saved-replies", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title={row ? "Edit reply / macro" : "New reply / macro"}
      subtitle="Reply text only = a canned response. Add actions to make it a macro."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Title" required><Input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={255} autoFocus placeholder="e.g. Waiting on customer logs" /></Field>
        <Field label="Reply text" hint="Placeholders fill in from the ticket: {{ name }} (ticket #), {{ subject }}, {{ customer }}, {{ status }}, {{ priority }}, and {{ full_name }} (the agent).">
          <RichEditor value={message} onChange={setMessage} placeholders minHeight={150}
            placeholder="Hi, thanks for reporting {{ subject }}. Could you send us the logs from the last hour?" />
        </Field>
        <AiSuggest form="macro" text={{ message, title }} fields={{ title: [title, setTitle], message: [message, (v: string) => setMessage(toEditorHtml(v, "markdown"))] }} />
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="text-[11.5px] font-semibold text-[#475569]">Actions (run in order after the reply is sent)</span>
            <Btn variant="subtle" icon={<Plus size={14} />} disabled={actions.length >= 20}
              onClick={() => setActions((xs) => [...xs, { action_type: "Set Status", value: "" }])}>Add action</Btn>
          </div>
          {actions.length === 0 ? (
            <p className="m-0 rounded-lg border border-dashed border-slate-200 px-3 py-3 text-[12px] text-slate-400">
              No actions yet. Add one to also set the status, priority, team or assignee, add or remove tags, or leave an internal note.
            </p>
          ) : (
            <div className="flex flex-col gap-2">
              {actions.map((a, i) => (
                <div key={i} className="grid grid-cols-[11rem_1fr_auto] items-start gap-2">
                  <Select aria-label="Action" value={a.action_type} onChange={(e) => setAt(i, { action_type: e.target.value, value: "" })}>
                    {ACTION_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
                  </Select>
                  <ValueInput a={a} choices={choices(a.action_type)} onChange={(v) => setAt(i, { value: v })} />
                  <button onClick={() => setActions((xs) => xs.filter((_, j) => j !== i))} aria-label={`Remove ${a.action_type}`}
                    className="grid h-9 w-8 place-items-center rounded-lg text-slate-400 hover:bg-rose-50 hover:text-rose-600"><Trash2 size={15} /></button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </Modal>
  );
}
