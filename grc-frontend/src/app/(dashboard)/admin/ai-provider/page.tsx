import { redirect } from 'next/navigation';

/** The AI provider page is gone (owner, 2026-12-14): the Help Desk uses CAIVA's own AI like every feature. Old links land here. */
export default function AiProviderMoved() {
  redirect('/admin/ai-usage');
}
