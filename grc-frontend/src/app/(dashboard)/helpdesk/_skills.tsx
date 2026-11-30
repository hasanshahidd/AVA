"use client";

// Skills-based routing (night-e): skill chips, the skill-list editor (used for an
// agent's skills and for a category/service's required skills) and the
// "Skill requirements" admin tab. Backend: skills.py. Private file: not a route.
import { useMemo, useState } from "react";
import { Pencil, Plus, Sparkles, X } from "lucide-react";
import { ErrorBanner, Loading, Table, useHd } from "./_ui";
import { Btn, FormError, Input, Modal, Select, hdCall } from "./_admin";

export type Skill = { skill: string; level: number };
const LEVELS: [number, string][] = [[1, "1 · Basic"], [2, "2 · Skilled"], [3, "3 · Expert"]];

export function SkillChips({ skills, empty = "—" }: { skills?: Skill[]; empty?: string }) {
  if (!skills?.length) return <span className="text-[12px] text-[#CBD5E1]">{empty}</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {skills.map((s) => (
        <span key={s.skill} className="inline-flex items-center gap-1 rounded-full bg-[#005B96]/10 px-2 py-0.5 text-[11px] font-medium text-[#005B96]">
          {s.skill}{s.level > 1 && <span className="text-[10px] opacity-75">{s.level}+</span>}
        </span>
      ))}
    </span>
  );
}

/** Modal editing a list of {skill, level}; PUTs {skills} to `path`. */
export function SkillEditor({ title, subtitle, path, initial, known, levelLabel, onClose, onSaved }: {
  title: string; subtitle: string; path: string; initial: Skill[]; known: string[]; levelLabel: string;
  onClose: () => void; onSaved: () => void;
}) {
  const [rows, setRows] = useState<Skill[]>(initial.length ? initial : [{ skill: "", level: 1 }]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (i: number, p: Partial<Skill>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...p } : x)));

  const save = async () => {
    const skills = rows.map((r) => ({ skill: r.skill.trim(), level: r.level })).filter((r) => r.skill);
    if (skills.some((s) => s.skill.length > 40)) return setErr("Keep each skill under 40 characters.");
    setBusy(true); setErr(null);
    const r = await hdCall("put", path, { skills });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={title} subtitle={subtitle}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <FormError msg={err} />
      <datalist id="hd-known-skills">{known.map((k) => <option key={k} value={k} />)}</datalist>
      <div className="flex flex-col gap-2">
        <div className="grid grid-cols-[1fr_150px_32px] gap-2 text-[11.5px] font-semibold text-[#475569]"><span>Skill</span><span>{levelLabel}</span><span /></div>
        {rows.map((r, i) => (
          <div key={i} className="grid grid-cols-[1fr_150px_32px] items-center gap-2">
            <Input list="hd-known-skills" aria-label="Skill" value={r.skill} maxLength={40} placeholder="e.g. networking, sql, sap"
              onChange={(e) => set(i, { skill: e.target.value })} />
            <Select aria-label={levelLabel} value={r.level} onChange={(e) => set(i, { level: Number(e.target.value) })}>
              {LEVELS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </Select>
            <button aria-label="Remove skill" onClick={() => setRows((x) => x.filter((_, j) => j !== i))}
              className="grid h-8 w-8 place-items-center rounded-lg text-[#94A3B8] hover:bg-[#F6F7FB] hover:text-rose-500"><X size={14} /></button>
          </div>
        ))}
        {rows.length < 30 && (
          <div><Btn variant="subtle" icon={<Plus size={14} />} onClick={() => setRows((x) => [...x, { skill: "", level: 1 }])}>Add skill</Btn></div>
        )}
      </div>
    </Modal>
  );
}

export function SkillsHowTo() {
  return (
    <div className="rounded-xl border border-[#E2E5EC] bg-white px-4 py-3 text-[12.5px] text-[#475569]">
      <div className="mb-1 flex items-center gap-1.5 font-semibold text-[#0F172A]"><Sparkles size={14} className="text-[#005B96]" /> How skills-based routing works</div>
      <ol className="m-0 list-decimal space-y-0.5 pl-5">
        <li>Give agents their skills on <b>Agents</b> (proficiency 1 basic, 2 skilled, 3 expert).</li>
        <li>Say which skills a ticket needs on <b>Service Catalogue → Skill requirements</b>: by incident category (covers its subcategories), ticket type, business service or request item.</li>
        <li>Turn it on in <b>Settings → General → Auto-assignment → Skills-based</b>.</li>
      </ol>
      <p className="m-0 mt-1">A new ticket then goes to the least-busy agent in its team who has every required skill at the required level. If nobody qualifies, or the ticket needs no skill, it falls back to round robin, and the ticket's timeline says why.</p>
    </div>
  );
}

const KIND_LABEL: Record<string, string> = {
  incident_category: "Incident category", ticket_type: "Ticket type",
  business_service: "Business service", request_item: "Request item",
};

/** Catalogue admin tab: every category / type / service / request item with its required skills. */
export function SkillRequirementsTab() {
  const { data, loading, error, reload } = useHd<{ targets: any[] }>("/helpdesk/admin/skill-requirements");
  const known = useHd<{ known: string[] }>("/helpdesk/skills");
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [edit, setEdit] = useState<any | null>(null);
  const targets = data?.targets || [];
  const rows = useMemo(() => {
    const n = q.trim().toLowerCase();
    return targets.filter((t) => (!kind || t.kind === kind) && (!n || t.name.toLowerCase().includes(n)
      || t.skills.some((s: Skill) => s.skill.includes(n))));
  }, [targets, q, kind]);
  const withReqs = targets.filter((t) => t.skills.length).length;

  return (
    <div className="flex flex-col gap-3">
      <SkillsHowTo />
      {error && <ErrorBanner msg={error} />}
      <div className="flex flex-wrap items-center gap-2">
        <Input className="!w-64" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name or skill…" aria-label="Search" />
        <Select className="!w-52" value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Filter by kind">
          <option value="">All kinds</option>
          {Object.entries(KIND_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </Select>
        <span className="text-[12px] text-slate-500">{withReqs ? `${withReqs} with required skills` : "No requirements yet: pick a row and add the skills it needs."}</span>
      </div>
      {loading ? <Loading what="skill requirements" /> : rows.length === 0 ? (
        <p className="rounded-xl border border-dashed border-slate-300 bg-white py-10 text-center text-[13px] text-slate-500">
          {targets.length ? "Nothing matches." : "Add incident categories, ticket types, business services or request items first, then set the skills they need here."}
        </p>
      ) : (
        <Table head={["Name", "Kind", "Required skills", ""]}>
          {rows.map((t) => (
            <tr key={`${t.kind}:${t.id}`} className="hover:bg-[#F9FAFC]">
              <td className={`px-4 py-2.5 font-medium ${t.enabled ? "" : "text-slate-400"}`}>{t.name}{!t.enabled && " (retired)"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{KIND_LABEL[t.kind]}</td>
              <td className="px-4 py-2.5"><SkillChips skills={t.skills} empty="None" /></td>
              <td className="px-4 py-2.5 text-right">
                <button aria-label={`Edit skills for ${t.name}`} onClick={() => setEdit(t)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
              </td>
            </tr>
          ))}
        </Table>
      )}
      {edit && (
        <SkillEditor title={`Required skills: ${edit.name}`} levelLabel="Minimum level"
          subtitle={`${KIND_LABEL[edit.kind]}. Tickets with this ${KIND_LABEL[edit.kind].toLowerCase()} go to an agent with all of these skills.`}
          path={`/helpdesk/admin/skill-requirements/${edit.kind}/${edit.id}`} initial={edit.skills} known={known.data?.known || []}
          onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); known.reload(); }} />
      )}
    </div>
  );
}
