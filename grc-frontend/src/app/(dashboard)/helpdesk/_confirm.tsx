"use client";

// In-app confirm/alert for Help Desk pages (replaces the native window.confirm / window.alert boxes).
//   if (!(await confirmDialog({ message: "Delete X? This cannot be undone.", danger: true }))) return;
// <ConfirmHost /> is mounted once in helpdesk/layout.tsx. Private file: not a route.
import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Info } from "lucide-react";

type Ask = {
  title?: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  alertOnly?: boolean; // one OK button (replaces window.alert)
};
type Pending = Ask & { resolve: (ok: boolean) => void };

let show: ((p: Pending) => void) | null = null;

/** Ask the user to confirm; resolves true on confirm, false on cancel / Escape / backdrop. */
export function confirmDialog(ask: Ask | string): Promise<boolean> {
  const a = typeof ask === "string" ? { message: ask } : ask;
  // shortcut: falls back to the native box only if no host is mounted (a page outside the Help Desk layout)
  if (!show) return Promise.resolve(a.alertOnly ? (window.alert(a.message), true) : window.confirm(a.message));
  return new Promise((resolve) => show!({ ...a, resolve }));
}

/** Show a message with a single OK button. */
export function alertDialog(message: string, title = "Something went wrong"): Promise<void> {
  return confirmDialog({ message, title, alertOnly: true, confirmLabel: "OK" }).then(() => undefined);
}

export function ConfirmHost() {
  const [p, setP] = useState<Pending | null>(null);
  const okRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    show = (next) => setP((prev) => { prev?.resolve(false); return next; });
    return () => { show = null; };
  }, []);

  const done = (ok: boolean) => { p?.resolve(ok); setP(null); };

  useEffect(() => {
    if (!p) return;
    okRef.current?.focus();
    // capture phase + stopPropagation: Escape must close only this box, not the form underneath it
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation(); e.preventDefault();
      done(!!p.alertOnly);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [p]);

  if (!p) return null;
  const Icon = p.alertOnly ? Info : AlertTriangle;
  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-slate-900/40 p-4" onClick={() => done(!!p.alertOnly)}>
      <div role="alertdialog" aria-modal="true" aria-labelledby="hd-confirm-title" aria-describedby="hd-confirm-msg"
        className="w-full max-w-md rounded-2xl bg-white shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex gap-3 px-5 pb-3 pt-5">
          <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-full ${p.danger ? "bg-rose-50 text-rose-600" : "bg-[#005B96]/10 text-[#005B96]"}`}>
            <Icon size={18} />
          </span>
          <div className="min-w-0">
            <h2 id="hd-confirm-title" className="m-0 text-[15px] font-semibold text-[#0F172A]">{p.title || (p.alertOnly ? "Notice" : "Are you sure?")}</h2>
            <p id="hd-confirm-msg" className="m-0 mt-1 whitespace-pre-line text-[13px] text-[#475569]">{p.message}</p>
          </div>
        </div>
        <div className="flex justify-end gap-2 border-t border-[#EEF1F5] px-5 py-3">
          {!p.alertOnly && (
            <button type="button" onClick={() => done(false)}
              className="inline-flex h-8 items-center rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
              {p.cancelLabel || "Cancel"}
            </button>
          )}
          <button ref={okRef} type="button" onClick={() => done(true)}
            className={`inline-flex h-8 items-center rounded-[9px] px-3 text-[12.5px] font-semibold text-white ${p.danger ? "bg-rose-600 hover:bg-rose-700" : "bg-[#005B96] hover:bg-[#014A81]"}`}>
            {p.confirmLabel || (p.alertOnly ? "OK" : "Confirm")}
          </button>
        </div>
      </div>
    </div>
  );
}
