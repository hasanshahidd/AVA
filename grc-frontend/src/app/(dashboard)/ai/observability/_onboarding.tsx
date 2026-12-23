'use client';

/** AI Observability settings: keeping the text of AI prompts and replies, masking it and how long it is kept moved to
 *  AI Governance > Data protection (one place for all masking), so this panel only points there. */
import Link from 'next/link';
import { T } from '@/lib/interactive/tokens';
import { Box, btn } from './_ui';

export function OnboardingTab() {
  return (
    <div className="flex flex-col gap-3" data-obs-onboarding>
      <Box title="Text capture and keep-time">
        <div className="flex flex-col items-start gap-3 p-4 text-[12.5px]" style={{ color: T.text }} data-moved-to-data-protection>
          <p className="m-0">Whether the text of AI chats is kept, whether personal data in it is hidden, and how long it is kept, are set on Data protection, with the other places CAIVA hides data.</p>
          <Link href="/ai/data-protection" className={btn} style={{ borderColor: T.base, color: T.base }}>Open Data protection →</Link>
        </div>
      </Box>
    </div>
  );
}
