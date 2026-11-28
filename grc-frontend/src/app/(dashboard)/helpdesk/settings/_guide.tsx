"use client";

/** "How this works" box shown at the top of the mail-rule / notification screens. */
import { ReactNode } from "react";
import { Info } from "lucide-react";

export function HowItWorks({ children }: { children: ReactNode }) {
  return (
    <div className="flex gap-2.5 rounded-xl border border-[#BFDBFE] bg-[#EFF6FF] px-4 py-3 text-[12.5px] leading-relaxed text-[#1E3A5F]">
      <Info size={16} className="mt-0.5 shrink-0 text-[#005B96]" />
      <div>
        <div className="mb-0.5 font-semibold text-[#0F172A]">How this works</div>
        {children}
      </div>
    </div>
  );
}
