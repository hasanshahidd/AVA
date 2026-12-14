'use client';

/** Administration > AI telemetry moved into AI Observability's Settings panel (owner, 2026-12-14). Old links land there. */
import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

export default function AiTelemetryMoved() {
  const router = useRouter();
  useEffect(() => { router.replace('/ai/observability?settings=1'); }, [router]);
  return null;
}
