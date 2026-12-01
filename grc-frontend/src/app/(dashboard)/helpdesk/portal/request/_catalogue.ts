// The request catalogue as the portal shows it (rd-portal: moved out of the wizard so the portal home links
// straight into an item). Normalises whichever source answered (the live catalogue, else the request
// templates), builds an item's wizard link and picks a category's icon. Pure: checked by
// scripts/helpdesk-nav.selftest.mjs. Private file: not a route.
import { wizardSearch } from "./_wizard_url";
import type { FormQuestion } from "../../_request_form";

export type FieldDef = { key: string; label: string; type: string; required: boolean; hint?: string; options: string[] };
export type Item = {
  key: string;
  requestItemId: number | null;
  name: string;
  description: string;
  categoryKey: string;
  category: string;
  serviceKey: string;
  service: string;
  approvalRequired: boolean;
  approver: string | null;
  team: string | null;
  slaHours: number | null;
  cost: number | null;
  departmentId: number | null;
  impact: string;
  urgency: string;
  requestCategory: string;
  requestSubcategory: string;
  defaultDescription: string;
  fields: FieldDef[];
  form: FormQuestion[]; // r18: the item's own request form (Service catalogue → Request items)
};
export type Group = { key: string; name: string; description: string; count: number };

export const GENERAL = "__general";
export const DETAILS_STEP = 3;

function toFields(raw: any): FieldDef[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((f: any) => f && (f.key || f.label))
    .map((f: any, i: number) => ({
      key: String(f.key || f.label || `field_${i}`),
      label: String(f.label || f.key),
      type: String(f.type || "text").toLowerCase(),
      required: !!f.required,
      hint: f.hint || f.help || undefined,
      options: Array.isArray(f.options) ? f.options.map((o: any) => String(o)) : [],
    }));
}

export function normalise(cat: any, tpl: any): Item[] {
  const reqs: any[] = Array.isArray(cat?.requests) ? cat.requests : [];
  if (reqs.length > 0) {
    const cats: any[] = Array.isArray(cat?.categories) ? cat.categories : [];
    const svcs: any[] = Array.isArray(cat?.services) ? cat.services : [];
    return reqs.map((r: any) => {
      const categoryId = typeof r.category_id === "number" ? r.category_id : null;
      const serviceId = typeof r.business_service_id === "number" ? r.business_service_id : null;
      const catName = r.category || cats.find((c: any) => c.id === categoryId)?.name || "General";
      const svcName = r.business_service || svcs.find((s: any) => s.id === serviceId)?.name || "";
      return {
        key: `item-${r.id ?? r.code ?? r.name}`,
        requestItemId: typeof r.id === "number" ? r.id : null,
        name: String(r.name || r.code || "Request"),
        description: String(r.description || ""),
        categoryKey: categoryId != null ? `c${categoryId}` : `n:${catName}`,
        category: String(catName),
        serviceKey: serviceId != null ? `s${serviceId}` : (svcName ? `n:${svcName}` : GENERAL),
        service: String(svcName),
        approvalRequired: !!r.approval_required,
        approver: r.approval_required ? (r.approver ? String(r.approver) : null) : null,
        team: r.team ? String(r.team) : null,
        slaHours: typeof r.sla_hours === "number" ? r.sla_hours : null,
        cost: typeof r.cost === "number" ? r.cost : null,
        departmentId: typeof r.department_id === "number" ? r.department_id : null,
        impact: String(r.default_impact || "low"),
        urgency: String(r.default_urgency || "medium"),
        requestCategory: String(catName),
        requestSubcategory: String(svcName),
        defaultDescription: "",
        fields: toFields(r.fields),
        form: Array.isArray(r.form) ? r.form : [],
      };
    });
  }
  // Fallback: the request library portal.py already exposes (no service layer).
  const all: any[] = Array.isArray(tpl?.templates) ? tpl.templates : [];
  const svc = all.filter((t: any) => (t.process || "") === "service_request");
  return (svc.length > 0 ? svc : all).map((t: any) => {
    const catName = String(t.default_category || t.department || "General");
    const svcName = String(t.default_subcategory || "");
    return {
      key: `tpl-${t.id}`,
      requestItemId: null,
      name: String(t.template_name || t.default_subject || "Request"),
      description: String(t.default_description || ""),
      categoryKey: `n:${catName}`,
      category: catName,
      serviceKey: svcName ? `n:${svcName}` : GENERAL,
      service: svcName,
      approvalRequired: false,
      approver: null,
      team: null,
      slaHours: null,
      cost: null,
      departmentId: typeof t.department_id === "number" ? t.department_id : null,
      impact: String(t.default_impact || "low"),
      urgency: String(t.default_urgency || "medium"),
      requestCategory: catName,
      requestSubcategory: svcName,
      defaultDescription: String(t.default_description || ""),
      fields: [],
      form: [],
    };
  });
}

/** Categories with their item counts, by name. */
export function groupCategories(items: Item[], describe: (key: string) => string = () => ""): Group[] {
  const m = new Map<string, Group>();
  for (const i of items) {
    const e = m.get(i.categoryKey) || { key: i.categoryKey, name: i.category, description: describe(i.categoryKey), count: 0 };
    e.count++;
    m.set(i.categoryKey, e);
  }
  return Array.from(m.values()).sort((a, b) => a.name.localeCompare(b.name));
}

/** The wizard link that opens an item straight on its details step. */
export const itemHref = (i: Pick<Item, "categoryKey" | "serviceKey" | "key">) =>
  `/helpdesk/portal/request${wizardSearch("", { step: DETAILS_STEP, cat: i.categoryKey, svc: i.serviceKey, item: i.key })}`;

/** Items whose name or description has every word of `q` (catalogue search). */
export function searchItems(items: Item[], q: string, plain: (v: string) => string = (v) => v): Item[] {
  const words = q.toLowerCase().split(/\s+/).filter((w) => w.length > 1);
  if (!words.length) return [];
  return items.filter((i) => {
    const hay = `${i.name} ${plain(i.description)} ${i.category} ${i.service}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

const ICONS: [RegExp, string][] = [
  [/laptop|desktop|hardware|device|equipment|monitor|mobile|phone/i, "hardware"],
  [/software|application|app\b|licen[cs]e|install/i, "software"],
  [/access|account|identity|password|permission|login/i, "access"],
  [/network|vpn|wi-?fi|internet|connect/i, "network"],
  [/mail|email|collab|teams|meeting|calendar/i, "mail"],
  [/print|scan/i, "print"],
  [/secur|cyber|threat/i, "security"],
  [/facilit|building|office|branch|seat/i, "facility"],
  [/hr\b|people|onboard|offboard|joiner|leaver|staff/i, "people"],
  [/financ|payment|card|banking|cash|atm/i, "finance"],
  [/data|report|database|storage|backup/i, "data"],
];
/** An icon key for a category name (the page maps keys to icons). */
export const iconKey = (name: string) => ICONS.find(([re]) => re.test(name))?.[1] ?? "other";
