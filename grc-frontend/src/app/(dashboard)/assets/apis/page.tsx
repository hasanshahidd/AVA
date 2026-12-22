'use client';

/** IT Asset > APIs: the API catalogue, sources and scans on their own page (it was a tab of IT Asset Inventory,
 *  which had grown too long). /assets?tab=apis redirects here, keeping the api.* parameters. */
import { Suspense } from 'react';
import { PageLoader } from '@/components/ui';
import { OneWindow } from '@/components/interactive/OneWindow';
import ApiCatalogue from '../_apis/ApiCatalogue';

export default function ApisPage() {
  return <Suspense fallback={<PageLoader />}><OneWindow><ApiCatalogue /></OneWindow></Suspense>;
}
