'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

// The AI Overview moved to AI Governance (/ai/overview); keep old links working.
export default function AiOverviewMoved() {
  const router = useRouter();
  useEffect(() => { router.replace('/ai/overview'); }, [router]);
  return null;
}
