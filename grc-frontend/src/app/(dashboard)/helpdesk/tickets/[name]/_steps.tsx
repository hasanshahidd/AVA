"use client";

/** owner 30 Nov: a long tab is split into numbered sub-pages in the order the work happens (① → ② → ③), with a
 *  step bar on top (current step and what is done), "Previous" and "Next: <step>" at the bottom, and the step in
 *  the URL (?step=) so Back is exact. Private file: not a route. */
import type { ReactNode } from "react";
import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { useQueryParam } from "@/lib/useQueryParam";

export type StepPage = { key: string; label: string; sub: string; done?: boolean; body: ReactNode };

export function StepPages({ steps, initial, aria }: { steps: StepPage[]; initial: string; aria: string }) {
  const keys = steps.map((s) => s.key);
  const [step, setStep] = useQueryParam<string>("step", initial, keys);
  const i = Math.max(0, keys.indexOf(step));
  const cur = steps[i];
  const go = (k: string) => setStep(k);
  return (
    <div className="space-y-3">
      <nav aria-label={aria} className="flex flex-wrap items-center gap-1.5">
        {steps.map((s, n) => {
          const on = n === i;
          return (
            <button key={s.key} onClick={() => go(s.key)} aria-current={on ? "step" : undefined} title={s.sub}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12.5px] font-semibold transition ${on
                ? "border-[#005B96] bg-[#005B96] text-white" : s.done ? "border-[#005B96]/30 bg-[#005B96]/5 text-[#005B96] hover:bg-[#005B96]/10"
                  : "border-slate-200 bg-white text-slate-500 hover:border-slate-300"}`}>
              <span className={`grid h-4 w-4 place-items-center rounded-full text-[10px] ${on ? "bg-white text-[#005B96]" : s.done ? "bg-[#005B96] text-white" : "bg-slate-100 text-slate-500"}`}>
                {s.done && !on ? <Check size={10} strokeWidth={3} /> : n + 1}
              </span>
              {s.label}
            </button>
          );
        })}
      </nav>
      <div>
        <h3 className="m-0 text-[14px] font-bold text-[#0F172A]">{i + 1}. {cur.label}</h3>
        <p className="m-0 mb-2 text-[12px] text-[#64748B]">{cur.sub}</p>
        {cur.body}
      </div>
      <div className="flex items-center justify-between border-t border-slate-200 pt-3">
        {i > 0 ? (
          <button onClick={() => go(keys[i - 1])} className="inline-flex items-center gap-1 text-[12.5px] font-medium text-slate-500 hover:text-[#005B96]">
            <ArrowLeft size={14} /> Previous: {steps[i - 1].label}
          </button>
        ) : <span />}
        {i < steps.length - 1 && (
          <button onClick={() => go(keys[i + 1])} className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-[#005B96] px-3 text-[12.5px] font-semibold text-white hover:opacity-90">
            Next: {steps[i + 1].label} <ArrowRight size={14} />
          </button>
        )}
      </div>
    </div>
  );
}
