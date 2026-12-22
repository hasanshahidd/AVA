'use client';

/** Small status chips of the AI vendors tab (risk, review, DPA). Private file. */
import { SEV, T } from '@/lib/interactive/tokens';
import { dateOnly } from '@/components/ai/ui';
import { RATING, type Rating, type Vendor } from './_vendors_api';

const chip = 'inline-flex whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold';

export function RatingChip({ r }: { r: Rating | null }) {
  if (!r) return <span className="text-[11.5px]" style={{ color: T.faint }}>Not rated</span>;
  const s = SEV[r];
  return <span className={chip} style={{ color: s.ink, background: s.bg }}>{RATING[r]}</span>;
}

export function ReviewChip({ review }: { review: Vendor['review'] }) {
  if (review.state === 'never') return <span className={chip} style={{ color: T.ink2, background: T.track }}>No review date</span>;
  const tone = review.state === 'overdue' ? { c: T.danger, bg: '#FEF2F2', w: 'Overdue' }
    : review.state === 'due_soon' ? { c: T.warning, bg: '#FFFBEB', w: 'Due soon' } : null;
  return (
    <span className="flex flex-col items-start gap-0.5">
      <span className="tabular-nums">{dateOnly(review.next)}</span>
      {tone && <span className={chip} style={{ color: tone.c, background: tone.bg }} data-review-state={review.state}>{tone.w}</span>}
    </span>
  );
}

export function DpaChip({ dpa }: { dpa: Vendor['dpa'] }) {
  if (dpa.status === 'signed') {
    const expired = !dpa.current;
    return (
      <span className="flex flex-col items-start gap-0.5">
        <span className={chip} style={expired ? { color: T.danger, background: '#FEF2F2' } : { color: T.success, background: '#ECFDF5' }}>
          {expired ? 'Expired' : 'Signed'}
        </span>
        {dpa.expires_on && <span className="text-[11px]" style={{ color: T.muted }}>{expired ? 'on' : 'to'} {dateOnly(dpa.expires_on)}</span>}
      </span>
    );
  }
  return dpa.status === 'requested'
    ? <span className={chip} style={{ color: T.warning, background: '#FFFBEB' }}>Asked for</span>
    : <span className={chip} style={{ color: T.ink2, background: T.track }}>None</span>;
}
