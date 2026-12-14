'use client';

/** LLM Evaluations > Human review (was AI Observability > Review & discovery): people grade the answers of the organization's
 *  own AI apps. Turns worth a look, review queues, and (once a judge and a scoring job exist) automatic scoring. */
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { ConfirmHost } from '../../../helpdesk/_confirm';
import { ReviewTab } from '../../observability/_review';
import { EvalHeader } from '../_ui';

const NO_FILTERS = {};

export default function HumanReviewPage() {
  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-review>
      <EvalHeader title="LLM evaluations" sub="Score a model on a set of test prompts, or the replies your AI apps really gave, with an AI judge." />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          <p className="text-[13px]" style={{ color: T.ink2 }} data-ai-eval-review-intro>
            People grade AI answers (good / bad, and why), to check the quality of the organization&apos;s own AI apps. Pick conversations worth a look,
            add them to a queue, grade them.
          </p>
          <ReviewTab range="7d" filters={NO_FILTERS} />
        </div>
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
