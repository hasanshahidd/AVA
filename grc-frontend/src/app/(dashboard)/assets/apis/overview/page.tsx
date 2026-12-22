'use client';

import { Suspense } from 'react';
import { PageLoader } from '@/components/ui';
import { OneWindow } from '@/components/interactive/OneWindow';
import ApiCatalogue from '../../_apis/ApiCatalogue';

export default function ApisPage() {
  return <Suspense fallback={<PageLoader />}><OneWindow><ApiCatalogue view="overview" /></OneWindow></Suspense>;
}
