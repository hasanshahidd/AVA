'use client';

/** Administration > AI telemetry moved into AI Observability's Settings panel (owner, 2026-12-14), and its text and masking
 *  settings on to AI Governance > Data protection (2026-12-23). Old links land there. */
import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

export default function AiTelemetryMoved() {
  const router = useRouter();
  useEffect(() => { router.replace('/ai/data-protection'); }, [router]);
  return null;
}
