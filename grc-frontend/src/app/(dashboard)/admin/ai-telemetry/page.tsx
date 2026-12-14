'use client';

/** Administration > AI telemetry (was AI Observability > Connect & keys): text capture and keep-time (all kept AI
 *  usage), and ingest keys with copy-paste set-up for AI apps that send their own usage data (OpenTelemetry); the CAIVA
 *  agent needs no key. ?tab=onboarding on AI Observability lands here. */
import Link from 'next/link';
import { Radio } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { OnboardingTab } from '../../ai/observability/_onboarding';

export default function AiTelemetryPage() {
  return (
    <div className="flex min-h-0 flex-col" data-admin-ai-telemetry>
      <div className="pb-3">
        <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
          <Radio size={20} style={{ color: T.base }} aria-hidden /> AI telemetry
        </h1>
        <p className="mt-0.5 max-w-[920px] text-[12.5px]" style={{ color: T.muted }}>
          Whether prompt and reply text is kept, and for how long, for all AI usage CAIVA records (the CAIVA agent&apos;s readings
          included). Below that, the set-up for AI apps that send their own usage data (OpenTelemetry), such as an in-house agent or an
          SDK app: <b style={{ color: T.ink2 }}>the CAIVA agent needs none of it</b>. What arrives shows in{' '}
          <Link href="/ai/observability" className="font-semibold hover:underline" style={{ color: T.base }}>AI Observability</Link>.
        </p>
      </div>
      <OneWindow className="pr-1"><OnboardingTab /></OneWindow>
      <ConfirmHost />
    </div>
  );
}
