import { redirect } from 'next/navigation';

/** Human review moved into each test's results (failed answers first, marked good or bad): old links land on Tests. */
export default function HumanReviewMoved() {
  redirect('/ai/evaluations');
}
