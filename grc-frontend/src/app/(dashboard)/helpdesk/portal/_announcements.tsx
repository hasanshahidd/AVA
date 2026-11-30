"use client";

/** Portal home banners (r15): the active announcements for this requester (GET /helpdesk/portal/announcements).
 *  Closing one is stored for the user on the server (POST …/{id}/dismiss), so it stays closed on every device.
 *  Private file: not a route. */
import { useState } from "react";
import { AlertOctagon, AlertTriangle, Info, X } from "lucide-react";
import { RichView } from "@/components/editor/RichView";
import { useHd } from "../_ui";
import { hdCall } from "../_admin";
import { SEVERITY_LABEL, SEVERITY_STYLE, type Severity } from "./_announcement_style";

type Item = { id: number; title: string; body: string; severity: Severity };
const ICON = { outage: AlertOctagon, warning: AlertTriangle, info: Info };

export function PortalAnnouncements() {
  const { data } = useHd<{ announcements: Item[] }>("/helpdesk/portal/announcements");
  const [closed, setClosed] = useState<number[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const items = (data?.announcements ?? []).filter((a) => !closed.includes(a.id));
  if (!items.length && !err) return null;

  const dismiss = async (id: number) => {
    setClosed((c) => [...c, id]);
    const r = await hdCall("post", `/helpdesk/portal/announcements/${id}/dismiss`);
    if (!r.ok) {
      setClosed((c) => c.filter((x) => x !== id));
      setErr("That announcement could not be closed. Please try again.");
    } else setErr(null);
  };

  return (
    <div className="flex flex-col gap-2" aria-label="Announcements">
      {items.map((a) => {
        const Icon = ICON[a.severity] ?? Info;
        return (
          <div key={a.id} role={a.severity === "info" ? "status" : "alert"}
            className={`flex items-start gap-3 rounded-xl border px-4 py-2.5 ${SEVERITY_STYLE[a.severity]?.banner ?? SEVERITY_STYLE.info.banner}`}>
            <Icon size={18} className="mt-0.5 shrink-0" aria-label={SEVERITY_LABEL[a.severity]} />
            <div className="min-w-0 flex-1">
              <div className="text-[13.5px] font-semibold">{a.title}</div>
              {a.body && <RichView value={a.body} className="text-[12.5px]" />}
            </div>
            <button type="button" onClick={() => dismiss(a.id)} aria-label={`Close: ${a.title}`} title="Close this announcement"
              className="shrink-0 rounded p-1 opacity-70 hover:bg-black/5 hover:opacity-100"><X size={15} /></button>
          </div>
        );
      })}
      {err && <div role="alert" className="text-[12px] text-rose-700">{err}</div>}
    </div>
  );
}
