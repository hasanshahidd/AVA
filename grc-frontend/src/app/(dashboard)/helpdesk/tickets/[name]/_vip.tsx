"use client";

// Header chip when the requester is VIP (detail.requester_vip from helpdesk_native/vip.py).
// Private file: not a route.
import { Crown } from "lucide-react";

export function VipChip({ vip }: { vip?: { via: string; label: string } | null }) {
  if (!vip) return null;
  return (
    <span title="Marked VIP on Customers / Contacts. Escalation rules can act on it (Requester is VIP)."
      className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800">
      <Crown size={11} />{vip.label}
    </span>
  );
}
