/** Portal announcement severities (r15): outage = red, warning = amber, info = blue. Shared by the portal banner and
 *  Settings → Portal → Announcements. Private file: not a route. */
export type Severity = "info" | "warning" | "outage";

export const SEVERITY_LABEL: Record<Severity, string> = { info: "Information", warning: "Warning", outage: "Outage" };

export const SEVERITY_STYLE: Record<Severity, { banner: string; chip: string }> = {
  outage: { banner: "border-rose-300 bg-rose-50 text-rose-900", chip: "border-rose-200 bg-rose-50 text-rose-700" },
  warning: { banner: "border-amber-300 bg-amber-50 text-amber-900", chip: "border-amber-200 bg-amber-50 text-amber-800" },
  info: { banner: "border-sky-300 bg-sky-50 text-sky-900", chip: "border-sky-200 bg-sky-50 text-sky-700" },
};
