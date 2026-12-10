'use client';

import { useQuery } from '@tanstack/react-query';
import { authedFetch } from '@/lib/auth-fetch';

/** Install-wide product switches: /auth/me `features` (backend grc/feature_flags.py, env CAIVA_AI_GOVERNANCE). */
type Features = { ai_governance?: boolean };

/** AI Governance (AI inventory/overview, LLM evaluations, AI gateway, AI observability, AI model connections) is
 *  enabled on this install. undefined while loading; a failed read counts as off. */
export function useAiGovernance(): boolean | undefined {
  const { data, isError } = useQuery({
    queryKey: ['auth-me-features'],
    queryFn: async (): Promise<Features> => {
      const res = await authedFetch('/api/auth/me');
      if (!res.ok) throw new Error(`auth/me ${res.status}`);
      return (await res.json())?.features ?? {};
    },
    staleTime: Infinity,
  });
  if (isError) return false;
  return data ? data.ai_governance !== false : undefined;
}
