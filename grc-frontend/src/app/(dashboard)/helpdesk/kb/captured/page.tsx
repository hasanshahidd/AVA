"use client";

/** Old link: the review queue is now the Knowledge base page's "To review" tab (owner #22). Keeps ?view=. */
import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function CapturedRedirect() {
  const router = useRouter();
  useEffect(() => {
    const view = new URLSearchParams(window.location.search).get("view");
    router.replace(`/helpdesk/kb?tab=review${view ? `&view=${encodeURIComponent(view)}` : ""}`);
  }, [router]);
  return null;
}
