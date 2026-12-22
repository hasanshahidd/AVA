'use client';

export const dynamic = 'force-dynamic';

/** AI Governance > AI Vendors (gap 4): the companies behind the AI the organization uses (data location, trains on our data,
 *  contract and DPA, certifications, rating, review date, questionnaire, what uses each one). Its own menu item: vendor
 *  review is procurement / third-party-risk work, not the AI system owners'. Data: /ai/vendors (modules/ai_vendors). */
import { Building2 } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../helpdesk/_confirm';
import { VendorsTab } from './_vendors';

export default function AiVendorsPage() {
  return (
    <div className="flex min-h-0 flex-col" data-ai-vendors>
      <div className="pb-3">
        <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
          <Building2 size={20} style={{ color: T.base }} aria-hidden /> AI vendors
        </h1>
        <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
          The companies behind the AI your organization uses: where they keep your data, whether they train on it, your contract and data agreement, and when each one is next reviewed.
        </p>
      </div>
      <OneWindow className="pr-1"><VendorsTab /></OneWindow>
      <ConfirmHost />
    </div>
  );
}
