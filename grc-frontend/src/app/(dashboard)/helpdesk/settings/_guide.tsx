"use client";

/** "How this works" for the mail-rule / notification screens: the shared small (i) link (deploy 4: no always-open panels). */
import { ReactNode } from "react";
import { HowThisWorks } from "../_how";

export function HowItWorks({ children }: { children: ReactNode }) {
  return <HowThisWorks>{children}</HowThisWorks>;
}
