'use client';

import type { ReactNode } from 'react';
import { OneWindow } from '@/components/interactive/OneWindow';

/** One window: the page never scrolls as a whole; its body scrolls inside this region. */
export default function Layout({ children }: { children: ReactNode }) {
  return <OneWindow>{children}</OneWindow>;
}
