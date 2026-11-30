"use client";

/** rd-flows: a page that moved sends its old URL to the new home with the query kept (old links and bookmarks keep
 *  working); replace(), so Back skips this hop. The map is MOVED in _subpages.ts. Private file: not a route. */
import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { movedTarget } from "./_subpages";

export function MovedPage() {
  const router = useRouter();
  const path = usePathname() || "";
  const [to, setTo] = useState<string | null>(null);
  useEffect(() => {
    const target = movedTarget(path, window.location.search);
    setTo(target);
    if (target) router.replace(target);
  }, [path, router]);
  return (
    <p className="p-6 text-[13px] text-slate-500">
      This page has moved.{" "}
      {to ? <Link href={to} replace className="font-medium text-[#005B96] hover:underline">Open it here</Link>
        : <Link href="/helpdesk/settings" className="font-medium text-[#005B96] hover:underline">Open Help Desk settings</Link>}.
    </p>
  );
}
