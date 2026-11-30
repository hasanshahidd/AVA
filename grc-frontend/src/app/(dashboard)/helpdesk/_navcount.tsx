"use client";

/** Owner #22: the count on the one "Knowledge base" sidebar entry: AI drafts from resolved tickets waiting for
 *  review, the same number as the KB page's "To review" tab (_tabs.tsx). Nothing shows while loading, without
 *  KB-author rights (the API refuses), on error or at zero. Private file. */
import { useEffect, useState } from "react";
import { apiClient } from "@/lib/api";

export function CapturedReviewCount() {
  const [n, setN] = useState(0);
  useEffect(() => {
    let live = true;
    apiClient.get("/helpdesk/kb/captured?view=review")
      .then((r) => { if (live) setN(Number(r.data?.counts?.review) || 0); })
      .catch(() => undefined); // a badge is a hint: without it the link still works
    return () => { live = false; };
  }, []);
  if (!n) return null;
  return (
    <span title={`${n} AI draft${n === 1 ? "" : "s"} waiting for review`}
      className="ml-auto shrink-0 rounded-full bg-[#005B96]/10 px-1.5 text-[10.5px] font-semibold tabular-nums text-[#005B96]">{n}</span>
  );
}
