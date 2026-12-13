'use client';

/** AI guardrails > Settings, second section: the PC usage rules (flag only) that AI Observability checks on AI apps
 *  running on PCs with their own keys, and those apps' approval and monthly budget. The hits are on the Observability
 *  dashboard (Policy hits). Moved here from AI Observability > Rules & findings. */
import Link from 'next/link';
import { T } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { RulesForm, SourcesBox } from '../../ai/observability/_rules';
import { Box } from './_box';

export function PcUsageRules() {
  return (
    <section id="pc-usage-rules" className="flex scroll-mt-2 flex-col gap-3 pb-4" data-pc-usage-rules>
      <div className="border-t pt-4" style={{ borderColor: T.border }}>
        <h2 className="text-[16px] font-bold" style={{ color: T.text }}>PC usage rules
          <span className="ml-2 text-[12.5px] font-semibold" style={{ color: T.muted }}>flag only, for AI apps on PCs that use their own keys</span></h2>
        <p className="mt-0.5 max-w-[960px] text-[12.5px]" style={{ color: T.ink2 }}>
          These never block or change anything. They check the AI apps people run on their PCs (read by the CAIVA agent, or sent by
          the app itself) and raise a finding on the AI item and its PC when a rule is broken. The hits are listed in{' '}
          <Link href="/ai/observability" className="font-semibold hover:underline" style={{ color: T.base }}>AI Observability</Link>, Dashboard, Policy hits.
          The guardrails above are different: they block or mask, on CAIVA&apos;s own AI features and on calls through the CAIVA AI gateway.
        </p>
      </div>
      <Box title="Rules"><RulesForm /></Box>
      <SourcesBox />
      <ConfirmHost />
    </section>
  );
}
