"use client";

/** The release a change belongs to (night-e), in the ticket's right rail. */
import Link from "next/link";
import { Rocket } from "lucide-react";
import { PropRow } from "../../_ui";
import { ReleaseStatus, ReadyBadge } from "../../releases/_shared";

export function ChangeRelease({ t, release }: { t: any; release: any }) {
  if (t?.process !== "change") return null;
  return (
    <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-3">
      <span className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400"><Rocket size={13} /> Release</span>
      {release ? (
        <>
          <Link href={`/helpdesk/releases/${release.id}`} className="block text-[13px] font-semibold text-[#005B96] hover:underline">
            {release.name}{release.version ? ` ${release.version}` : ""}
          </Link>
          <PropRow label="Status"><ReleaseStatus status={release.status} /></PropRow>
          <PropRow label="Readiness"><ReadyBadge readiness={release.readiness} /></PropRow>
        </>
      ) : (
        <p className="m-0 text-[12px] text-slate-500">
          Not in a release. Group changes that ship together from <Link href="/helpdesk/releases" className="font-medium text-[#005B96] hover:underline">Releases</Link>.
        </p>
      )}
    </div>
  );
}
