/**
 * Connector catalogue rules, kept pure so scripts/helpdesk-subpages.selfcheck.mjs can test them:
 * a provider's status from its saved connections, and the set-up form's checks (the backend checks
 * again: required fields, URL safety). Private file: not a route.
 */

export type ConnState = "connected" | "attention" | "not_connected";

/** No connection → not connected; any failing / untested / paused one → needs attention; else connected. */
export function connectorState(conns: { status?: string | null; consecutive_failures?: number | null; is_active?: boolean | null }[]): ConnState {
  if (!conns.length) return "not_connected";
  const bad = conns.some((c) => c.status !== "connected" || (c.consecutive_failures || 0) > 0 || c.is_active === false);
  return bad ? "attention" : "connected";
}

type Field = { key: string; label: string; kind: string; required: boolean; is_credential: boolean };

/** The first problem with the form, as a sentence, or null when it can be sent. */
export function validateConnector(fields: Field[], name: string, values: Record<string, string>, isEdit: boolean): string | null {
  if (!name.trim()) return "Give the connection a name, for example Production.";
  if (name.trim().length > 120) return "Keep the connection name under 120 characters.";
  for (const f of fields) {
    const v = (values[f.key] || "").trim();
    // on edit a blank credential keeps the saved one
    if (f.required && !v && !(isEdit && f.is_credential) && f.kind !== "toggle") return `${f.label} is required.`;
    if (v && f.kind === "url") {
      let ok = false;
      try { const u = new URL(v); ok = u.protocol === "https:" || u.protocol === "http:"; } catch { ok = false; }
      if (!ok) return `${f.label} must be a web address starting with https://`;
    }
  }
  return null;
}
