"use client";

/**
 * The signed-in user's email (lower-cased), fetched once per page load and shared by
 * every caller, so a list of N rows that each need it makes one /auth/me request, not N.
 * "" until loaded or when it can't be read (callers then fall back to the server's check).
 */
import { useEffect, useState } from "react";
import { apiClient } from "@/lib/api";

let pending: Promise<string> | null = null;

function loadMe(): Promise<string> {
  pending ??= apiClient.get("/auth/me")
    .then((r: any) => String(r?.data?.user?.email || r?.data?.email || "").toLowerCase())
    .catch(() => { pending = null; return ""; }); // retry on the next mount
  return pending;
}

export function useMyEmail(): string {
  const [email, setEmail] = useState("");
  useEffect(() => {
    let live = true;
    loadMe().then((e) => { if (live) setEmail(e); });
    return () => { live = false; };
  }, []);
  return email;
}
