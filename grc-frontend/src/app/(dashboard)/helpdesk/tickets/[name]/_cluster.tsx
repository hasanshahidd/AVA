"use client";

/** Cluster escalation banner (night-e): an escalation rule saw several similar
 *  incidents (same category + same CI, service or location) in a short window and
 *  suggests one major incident. Shown on the newest of them. Declaring needs
 *  tickets:edit + processes:manage (as the API); dismissing needs tickets:edit. */
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Siren } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, hdCall } from "../../_admin";

export function ClusterSuggestion({ name, block, onChanged }: { name: string; block: any; onChanged: () => void }) {
  const { hasPermission } = usePermissions();
  const router = useRouter();
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  if (!block) return null;
  const canDeclare = hasPermission("helpdesk:tickets:edit") && hasPermission("helpdesk:processes:manage");
  const canDismiss = hasPermission("helpdesk:tickets:edit");
  const members: any[] = block.members || [];
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}/cluster`;

  const run = async (what: "accept" | "dismiss") => {
    setBusy(what); setErr(null);
    const r = await hdCall("post", `${base}/${what}`);
    setBusy(null);
    if (!r.ok) return setErr(r.error || "Something went wrong.");
    if (what === "accept" && r.data?.major && r.data.major !== name) router.push(`/helpdesk/tickets/${encodeURIComponent(r.data.major)}`);
    else onChanged();
  };

  return (
    <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-[12.5px] text-amber-900" role="status">
      <div className="flex flex-wrap items-start gap-3">
        <Siren size={16} className="mt-0.5 shrink-0 text-amber-700" />
        <div className="min-w-0 flex-1">
          <div className="font-semibold">Possible major incident: {members.length} similar incidents{block.window_minutes ? ` within ${block.window_minutes} minutes` : ""}</div>
          <p className="m-0 mt-0.5 text-amber-800">
            Escalation rule {block.rule ? <b>{block.rule}</b> : "(deleted)"} found these open incidents with the same category and the same CI, service or location.
            Declaring makes the oldest one the major incident and links the others to it, so you update and resolve them together.
          </p>
          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
            {members.map((m) => (
              <Link key={m.name} href={`/helpdesk/tickets/${encodeURIComponent(m.name)}`} className="font-medium text-amber-900 underline-offset-2 hover:underline">
                #{m.name} {m.subject}
              </Link>
            ))}
          </div>
          {err && <div className="mt-1.5 text-rose-700">{err}</div>}
        </div>
        <div className="flex shrink-0 gap-2">
          {canDeclare && <Btn variant="primary" busy={busy === "accept"} disabled={!!busy || members.length < 2} onClick={() => run("accept")}>Declare major incident &amp; link</Btn>}
          {canDismiss && <Btn busy={busy === "dismiss"} disabled={!!busy} onClick={() => run("dismiss")}>Not related</Btn>}
        </div>
      </div>
    </div>
  );
}
