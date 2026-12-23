'use client';

/** A live picture of the dialog staff see in the browser (the extension's dialog.js: same words, colours and buttons),
 *  for a paste that holds the first kind or two set to Block or to Warn. Only a picture: nothing in it can be clicked. */
import { useState } from 'react';
import { Segmented } from '@/components/ai/ui';
import { T } from '@/lib/interactive/tokens';
import { BROWSER_KINDS, type BrowserKind, type RuleMode } from './_api';

/** The extension's names (detect.js NAMES, singular), so the summary reads as it will on the PC. */
const ONE: Record<BrowserKind, string> = {
  secret: 'password, key or token', card: 'card number', cnic: 'CNIC', iban: 'IBAN / account number', ntn: 'NTN',
  passport: 'passport number', ssn: 'US SSN', email: 'e-mail address',
};
const summary = (ks: BrowserKind[]) => {
  const parts = ks.map((k) => `1 ${ONE[k]}`);
  return parts.length <= 1 ? parts.join('') : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
};

function Btn({ children, kind }: { children: string; kind?: 'primary' | 'risk' }) {
  const s = kind === 'primary' ? { background: '#2F6FED', borderColor: '#2F6FED', color: '#fff' }
    : kind === 'risk' ? { background: '#fff', borderColor: '#FDA29B', color: '#B42318' } : { background: '#fff', borderColor: '#D0D5DD', color: '#0B1F3A' };
  return <span className="rounded-lg border px-3 py-1.5 text-[12.5px] font-semibold" style={s}>{children}</span>;
}

export function DialogPreview({ rules, allowSendAnyway, maskOption, message }: {
  rules: Record<BrowserKind, RuleMode>; allowSendAnyway: boolean; maskOption: boolean; message: string;
}) {
  const [mode, setMode] = useState<'block' | 'warn'>('block');
  const kinds = BROWSER_KINDS.filter((k) => rules[k] === mode).slice(0, 2);
  const blocked = mode === 'block';
  const anyway = !blocked && allowSendAnyway;
  const options = [{ value: 'block', label: 'When it blocks' }, { value: 'warn', label: 'When it warns' }] as const;
  return (
    <figure className="m-0 flex flex-col gap-2" data-dp-preview={mode}>
      <figcaption className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[12.5px] font-semibold" style={{ color: T.text }}>What staff will see</span>
        <Segmented label="Preview" value={mode} options={options} onChange={setMode} />
      </figcaption>
      <div className="rounded-xl p-4" style={{ background: 'rgba(11,31,58,.55)' }}>
        {!kinds.length ? (
          <p className="m-0 rounded-lg bg-white px-3 py-4 text-center text-[12.5px]" style={{ color: T.muted }}>
            Nothing is set to {blocked ? 'Block' : 'Warn'}, so this dialog never shows.
          </p>
        ) : (
          <div className="overflow-hidden rounded-xl bg-white text-[13px] leading-normal shadow-lg" style={{ color: '#0B1F3A', fontFamily: '"Segoe UI", system-ui, sans-serif' }}>
            <div className="flex items-center gap-3 px-4 py-3" style={{ background: '#0B1F3A', color: '#fff' }}>
              <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full text-[15px] font-bold" style={{ background: blocked ? '#D92D20' : '#F79009' }}>!</span>
              <b className="text-[14px] font-semibold">{blocked ? 'Sensitive data blocked' : 'Check before you paste'}</b>
            </div>
            <div className="flex flex-col gap-2.5 px-4 pb-1 pt-3">
              <p className="m-0">The text you are pasting has {summary(kinds)}. {blocked
                ? 'Your organisation blocks sending these to AI websites.' : 'Your organisation asks you not to send these to AI websites.'}</p>
              {message.trim() && (
                <p className="m-0 whitespace-pre-wrap break-words rounded px-3 py-2" style={{ borderLeft: '3px solid #2F6FED', background: '#F3F6FD' }}>{message.trim()}</p>
              )}
              {maskOption && <p className="m-0 text-[12px]" style={{ color: '#475467' }}>&quot;Mask and paste&quot; pastes the text with each value replaced by a tag such as &lt;CARD&gt;.</p>}
            </div>
            <div className="flex flex-wrap justify-end gap-2 px-4 pb-3 pt-2">
              <Btn kind={maskOption ? undefined : 'primary'}>{maskOption || anyway ? 'Cancel' : 'OK'}</Btn>
              {anyway && <Btn kind="risk">Paste anyway</Btn>}
              {maskOption && <Btn kind="primary">Mask and paste</Btn>}
            </div>
            <div className="border-t px-4 py-2 text-[11.5px]" style={{ borderColor: '#EAECF0', color: '#667085' }}>
              CAIVA Data Guard. What you typed stays on this PC; only the kinds found are reported.
            </div>
          </div>
        )}
      </div>
    </figure>
  );
}
