'use client';

/** Try it: paste some text and see what CAIVA finds, how it looks masked and what the browser would do
 *  (POST /data-protection/test: checked on the CAIVA server, nothing kept, sent nowhere else). Runs on the button
 *  (or Ctrl+Enter), never on each key. */
import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { ScanSearch } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Empty, Failed, btn, input, primary } from '@/components/ai/ui';
import { TEST_MAX, errText, runTest, segments, type TestResult } from './_api';
import { ActionBadge, Box, CopyButton, KindChip, MaskMark, actionSay } from './_parts';

const SAMPLE = [
  'Hi, please check why this customer was charged twice.',
  'Name: Ayesha Khan, CNIC 35202-1234567-1, e-mail ayesha.khan@example.com',
  'Card 4111 1111 1111 1111, account PK36SCBL0000001123456702',
  'Our test login is admin / password=Summer2026! and the key is AKIA2E0A8F3B244C9986',
].join('\n');

function Result({ r, text, browserOn }: { r: TestResult; text: string; browserOn?: boolean }) {
  const counts = Object.entries(r.counts).filter(([, n]) => (n ?? 0) > 0) as [string, number][];
  const labelOf = (k: string) => r.hits.find((h) => h.kind === k)?.label ?? k;
  return (
    <div className="flex flex-col gap-3" aria-live="polite" data-dp-test-result>
      <div className="flex flex-wrap items-start gap-3 rounded-lg border px-3 py-2.5" style={{ borderColor: T.border, background: T.subtle }}>
        <span className="flex flex-col gap-0.5">
          <span className="text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>The browser would</span>
          <ActionBadge action={r.browser_action} big />
        </span>
        <p className="m-0 min-w-[200px] flex-1 pt-0.5 text-[12.5px]" style={{ color: T.ink2 }}>
          {actionSay(r.browser_action)}
          {browserOn === false && <span className="block" style={{ color: T.muted }}>Browser protection is off right now: this is what it would do with your current rules once it is on.</span>}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[12px] font-semibold" style={{ color: T.ink2 }}>Found:</span>
        {counts.length ? counts.map(([k, n]) => <KindChip key={k} kind={k} label={labelOf(k)} n={n} />)
          : <span className="text-[12px]" style={{ color: T.muted }}>nothing CAIVA hides</span>}
      </div>
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="m-0 text-[12.5px] font-bold" style={{ color: T.text }}>How it looks masked</h3>
          <CopyButton text={r.masked} label="Copy masked text" />
        </div>
        <div className="max-h-[360px] overflow-auto whitespace-pre-wrap break-words rounded-lg border bg-white p-3 font-mono text-[12.5px] leading-relaxed"
          style={{ borderColor: T.border, color: T.text }} tabIndex={0} aria-label="The text with what was found hidden">
          {segments(text, r.hits).map((s, i) => (s.hit ? <MaskMark key={i} kind={s.hit.kind} label={s.hit.label} /> : <span key={i}>{s.text}</span>))}
        </div>
      </div>
    </div>
  );
}

export function TryTab({ browserOn }: { browserOn?: boolean }) {
  const [text, setText] = useState('');
  const [checked, setChecked] = useState<string | null>(null);   // the text the result is for
  const run = useMutation({ mutationFn: (t: string) => runTest(t), onSuccess: (_, t) => setChecked(t) });
  const tooLong = text.length > TEST_MAX;
  const go = () => { if (text.trim() && !tooLong && !run.isPending) run.mutate(text); };
  const stale = run.data && checked !== text;
  return (
    <div className="grid items-start gap-3 lg:grid-cols-2" data-dp-try>
      <Box title="Try it" sub="Paste text a person might send to an AI tool. It is checked on the CAIVA server, not kept, and not sent anywhere else.">
        <form className="flex flex-col gap-2 p-4" onSubmit={(e) => { e.preventDefault(); go(); }}>
          <label htmlFor="dp-try-text" className="text-[12.5px] font-semibold" style={{ color: T.text }}>Text to check</label>
          <textarea id="dp-try-text" value={text} onChange={(e) => setText(e.target.value)} rows={12} spellCheck={false}
            onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); go(); } }}
            placeholder="e.g. Customer CNIC 35202-1234567-1, card 4111 1111 1111 1111" aria-describedby="dp-try-count"
            className={`${input} ${focusRing} w-full resize-y font-mono text-[12.5px]`} style={{ borderColor: tooLong ? T.danger : T.border }} />
          <div className="flex flex-wrap items-center gap-2">
            <span id="dp-try-count" className="mr-auto text-[11.5px] tabular-nums" style={{ color: tooLong ? T.danger : T.muted }}>
              {text.length.toLocaleString()} / {TEST_MAX.toLocaleString()} characters{tooLong ? ': too long' : ''} · Ctrl+Enter to check
            </span>
            <button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.ink2 }} onClick={() => setText(SAMPLE)}>Use an example</button>
            <button type="button" className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.ink2 }} disabled={!text} onClick={() => { setText(''); run.reset(); setChecked(null); }}>Clear</button>
            <button type="submit" className={primary} style={{ background: T.base }} disabled={!text.trim() || tooLong || run.isPending}>
              <ScanSearch size={14} aria-hidden /> {run.isPending ? 'Checking…' : 'Check text'}</button>
          </div>
        </form>
      </Box>
      <Box title="Result" sub={stale ? 'The text changed since this check: press Check text again.' : 'What CAIVA found and what would happen.'}>
        <div className="p-4" style={{ opacity: stale ? 0.55 : 1 }}>
          {run.isError ? <Failed message={errText(run.error, 'check')} onRetry={go} />
            : run.data && checked != null ? <Result r={run.data} text={checked} browserOn={browserOn} />
            : <Empty title="Nothing checked yet">Paste some text (or use the example) and press Check text.</Empty>}
        </div>
      </Box>
    </div>
  );
}
