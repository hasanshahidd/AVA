/**
 * Template pre-fill for the New ticket form. Admins set the values in
 * Settings → Templates; GET /helpdesk/request-templates serves them.
 *
 * Rule (also shown in the Settings guidance): picking a template sets every field
 * the template defines, replacing what is there; a field the template leaves blank
 * keeps what the agent already typed. A category always brings its own subcategory
 * (or clears it), so a stale subcategory never sits under the wrong category.
 */
import { apiClient } from "@/lib/api";

export type PrefillTemplate = {
  template_name: string;
  process?: string | null;
  department_id?: number | null;
  default_subject?: string | null;
  default_description?: string | null;
  default_category?: string | null;
  default_subcategory?: string | null;
  default_impact?: string | null;
  default_urgency?: string | null;
  default_team?: string | null;
};

type Setter = (v: string) => void;
export type PrefillForm = {
  process: string;
  setProcess: (p: any) => void;
  setDepartmentId: Setter;
  setSubject: Setter;
  setDescription: Setter;
  setCategory: Setter;
  setSubcategory: Setter;
  setImpact: Setter;
  setUrgency: Setter;
  setTeam: Setter;
  setCatId: Setter;
  setSubcatId: Setter;
};

type Cat = { id: number; name: string; level: string; parent_id: number | null };

// Incident/problem/change pick from their own per-process taxonomy (seeded from the same
// catalogue names), so a template's category name is matched to that process's ids.
const TAXONOMY = new Set(["incident", "problem", "change"]);
let pickSeq = 0; // a later pick wins over a slower taxonomy lookup

export function applyTemplatePrefill(t: PrefillTemplate, f: PrefillForm) {
  const run = ++pickSeq;
  const proc = t.process || f.process;
  if (proc !== f.process) f.setProcess(proc);
  f.setSubject(t.default_subject || t.template_name || "");
  if (t.department_id) f.setDepartmentId(String(t.department_id));
  if (t.default_description) f.setDescription(t.default_description);
  if (t.default_impact) f.setImpact(t.default_impact);
  if (t.default_urgency) f.setUrgency(t.default_urgency);
  if (t.default_team) f.setTeam(t.default_team);
  const cat = t.default_category;
  if (!cat) return;
  const sub = t.default_subcategory || "";
  f.setCategory(cat);
  f.setSubcategory(sub);
  if (!TAXONOMY.has(proc)) return;
  apiClient
    .get(`/helpdesk/process-categories?process=${encodeURIComponent(proc)}`)
    .then((r) => {
      if (run !== pickSeq) return;
      const cats: Cat[] = r.data?.categories || [];
      const top = cats.find((c) => c.level === "category" && c.name === cat);
      const leaf = top && sub ? cats.find((c) => c.parent_id === top.id && c.name === sub) : undefined;
      f.setCatId(top ? String(top.id) : "");
      f.setSubcatId(leaf ? String(leaf.id) : "");
    })
    .catch(() => { /* category stays blank for the agent to pick; every other value is filled */ });
}
