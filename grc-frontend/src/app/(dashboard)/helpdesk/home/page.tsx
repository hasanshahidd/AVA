"use client";

import { useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

// Home is dropped: the native Dashboard is the single Help Desk landing page. A server
// redirect() here rendered a blank page inside the client dashboard shell (QA r4), so the
// move happens on the client with replace (Back skips this hop) and a link if it can't.
export default function HelpDeskHomeRedirect() {
  const router = useRouter();
  useEffect(() => { router.replace("/helpdesk/dashboard"); }, [router]);
  return (
    <p className="p-6 text-[13px] text-slate-500">
      Opening the Help Desk dashboard… If nothing happens,{" "}
      <Link href="/helpdesk/dashboard" replace className="font-medium text-[#005B96] hover:underline">open it here</Link>.
    </p>
  );
}
