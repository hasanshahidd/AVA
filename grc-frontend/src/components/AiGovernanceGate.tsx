'use client';

import { PowerOff } from 'lucide-react';
import { useAiGovernance } from '@/hooks/useFeatures';

/** Full-page gate for AI Governance routes (RouteGuard): "not enabled" when the install switched it off. */
export default function AiGovernanceGate({ children }: { children: React.ReactNode }) {
  const on = useAiGovernance();
  if (on === undefined) {
    return (
      <div className="flex items-center justify-center min-h-[60vh]">
        <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-primary-500" />
      </div>
    );
  }
  if (!on) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[60vh] gap-4 text-center px-6">
        <div className="p-5 bg-slate-100 rounded-full">
          <PowerOff className="w-10 h-10 text-slate-400" />
        </div>
        <h2 className="text-xl font-semibold text-slate-700">This module is not enabled</h2>
        <p className="text-sm text-slate-500 max-w-sm">AI Governance is not part of this installation.</p>
      </div>
    );
  }
  return <>{children}</>;
}

/** Inline: renders its children only once AI Governance is known to be on (nothing while loading or off). */
export function IfAiGovernance({ children }: { children: React.ReactNode }) {
  return useAiGovernance() === true ? <>{children}</> : null;
}
