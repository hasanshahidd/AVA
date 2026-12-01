"use client";

// r18 website widget: the virtual agent chat alone, for the iframe that /helpdesk-widget.js opens on an intranet
// page. Who may frame it is enforced server-side (src/middleware.ts sets CSP frame-ancestors from Settings → Portal →
// Website widget). The requester uses the portal's own session; without one they sign in on the portal first.
import { useEffect, useState } from "react";
import { Bot } from "lucide-react";
import { AssistantPanel } from "../(dashboard)/helpdesk/portal/_assistant";

export default function HelpdeskWidget() {
  const [signedIn, setSignedIn] = useState<boolean | null>(null);
  useEffect(() => {
    try { setSignedIn(!!localStorage.getItem("token")); } catch { setSignedIn(false); } // storage blocked in a third-party frame
  }, []);
  return (
    <div className="flex h-screen flex-col bg-white p-3 text-[#0F172A]">
      <div className="mb-2 flex items-center gap-2 text-[13.5px] font-semibold"><Bot size={17} className="text-[#005B96]" /> Get help</div>
      {signedIn === null ? null : signedIn ? <div className="min-h-0 flex-1"><AssistantPanel channel="widget" external /></div> : (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center text-[13px] text-[#475569]">
          <p className="m-0">Sign in to the self-service portal to chat with the virtual agent.</p>
          <div className="flex gap-2">
            <a href="/login" target="_blank" rel="noopener" className="rounded-lg bg-[#005B96] px-3 py-1.5 font-semibold text-white">Sign in</a>
            <button type="button" onClick={() => window.location.reload()} className="rounded-lg border border-[#E2E5EC] px-3 py-1.5 font-semibold">I&apos;ve signed in</button>
          </div>
        </div>
      )}
    </div>
  );
}
