'use client';

/*
 * Track as asset, as its own page (/assets/<host>/track?software_key=…&name=…&version=…): the same flow as the
 * drawer (components/assets/SoftwareSetupDrawer, variant "page"), one decision per numbered step, read top to
 * bottom with no nested scroll, and a summary of what happens next at the end. Back returns to the exact origin.
 */
import { Suspense } from 'react';
import { useParams, useSearchParams } from 'next/navigation';
import { SoftwareSetupDrawer } from '@/components/assets/SoftwareSetupDrawer';

export default function TrackSoftwarePage() {
  return <Suspense fallback={null}><Track /></Suspense>;
}

function Track() {
  const { id } = useParams<{ id: string }>();
  const sp = useSearchParams();
  const hostId = Number(id);
  const name = sp.get('name') || sp.get('software_key') || '';
  if (!hostId || !name) return <p className="p-4 text-sm text-slate-600">Open this page from a host’s Software list.</p>;
  return (
    <SoftwareSetupDrawer variant="page" open onClose={() => {}} hostAssetId={hostId}
      hostName={sp.get('host_name') || undefined} hostIp={sp.get('host_ip') || undefined}
      entry={{ software_key: sp.get('software_key'), name, version: sp.get('version') || undefined,
               publisher: sp.get('publisher') || undefined }} />
  );
}
