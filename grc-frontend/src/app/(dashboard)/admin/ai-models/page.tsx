'use client';

/** Administration → AI model connections moved into the AI gateway's Providers tab (owner, 2026-12-14): old links,
 *  including "Create model connection" from an AI item (?from_item=), land there. */
import { useEffect } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';

export default function AiModelsMoved() {
  const router = useRouter();
  const item = useSearchParams()?.get('from_item');
  useEffect(() => {
    router.replace(`/ai/gateway?tab=providers${item ? `&from_item=${encodeURIComponent(item)}` : ''}`);
  }, [router, item]);
  return null;
}
