'use client';

/**
 * Settings tab, below the guardrail table: "Pakistani data" (what "Hide personal data" finds for Pakistan, read only)
 * and "Your own block rules" (the organisation's words and patterns, each hides or stops, with a test box). The rules
 * are part of the settings form: Save on the strip above stores them; the test box uses the rules on screen.
 */
import { useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { guardApi, type GuardSettings, type OwnRule, type TestResult } from '@/lib/interactive/aiGuardrails';
import { Box, DENSE } from './_box';
import { Marked } from './_test';
import type { Row } from './_detail';

// FAKE sample values only: never real people or documents.
const PK_DATA: [string, string, string][] = [
  ['CNIC', '35202-1234567-1', 'Always with dashes; 13 digits without dashes only next to "CNIC" or "ID card".'],
  ['NTN', '1234567-8', 'Only next to "NTN", "tax number" or "FBR", so order and ticket numbers stay.'],
  ['Passport', 'AB1234567', 'Only next to "passport" (پاسپورٹ), so KB5034441 and other codes stay.'],
  ['Mobile and landline', '+92 300 1234567 · 0300-1234567 · 042-35761234', 'Needs +92, 0092, 03xx or an area code; order numbers glued to letters stay.'],
  ['IBAN and card', 'PK36SCBL0000001123456702', 'Checked with the IBAN and card checksums.'],
  ['Names, English letters', 'Ali Raza · Mr Bilal · Hamza sahab', 'A list of common Pakistani names: two names together, or one beside Mr, customer, s/o, sahab.'],
  ['Names, Urdu script', 'جناب احمد علی · ولد محمد اکرم', 'The words after an Urdu title or relation word (janab, mohtarma, naam, walad, bint), or two listed names together.'],
];
const KIND_LABEL = { keyword: 'Word or phrase', regex: 'Pattern' } as const;
const ACTION_LABEL = { redact: 'Hide it', block: 'Stop the request' } as const;
const errText = (e: unknown) => {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof d === 'string' ? d : 'The check could not run. Please try again.';
};
const cell = 'w-full rounded-md border bg-white px-1.5 py-0.5 text-[12.5px] disabled:cursor-not-allowed disabled:opacity-60';

export function PakistaniData({ on, onTest }: { on: boolean; onTest: () => void }) {
  return (
    <Box title="Pakistani data" data-pk-data=""
      sub={`Found and hidden by "Hide personal data" (${on ? 'on' : 'off'}), in CAIVA's own AI and in calls through the AI gateway.`}
      right={<button type="button" onClick={onTest} data-action="pk-test" className="rounded-md border px-2.5 py-1 text-[12px] font-semibold"
        style={{ borderColor: T.base, color: T.base }}>Try it in Test a prompt</button>}>
      <table className={`w-full table-fixed border-collapse text-[12.5px] ${DENSE}`}>
        <colgroup><col style={{ width: 170 }} /><col style={{ width: '34%' }} /><col /></colgroup>
        <tbody>
          {PK_DATA.map(([kind, eg, rule]) => (
            <tr key={kind} className="border-t align-top" style={{ borderColor: T.line }} data-pk-kind={kind}>
              <td className="px-3 py-1 font-semibold" style={{ color: T.text }}>{kind}</td>
              <td className="px-2 py-1 font-mono text-[12px]" style={{ color: T.ink2 }} dir="auto">{eg}</td>
              <td className="px-2 py-1" style={{ color: T.muted }}>{rule}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Box>
  );
}

export function OwnRules({ row, can, settings, onChange }: { row: Row; can: boolean; settings: GuardSettings; onChange: (next: Row) => void }) {
  const rules = row.rules ?? [];
  const [text, setText] = useState('');
  const [res, setRes] = useState<TestResult | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const setRules = (next: OwnRule[]) => { onChange({ ...row, rules: next }); setRes(null); };
  const setOne = (i: number, patch: Partial<OwnRule>) => setRules(rules.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const feature = row.features === 'all' ? 'complychat' : row.features[0] ?? 'complychat';
  const check = async () => {
    setBusy(true); setErr('');
    try { setRes(await guardApi.test({ text, feature, settings })); } catch (e) { setRes(null); setErr(errText(e)); } finally { setBusy(false); }
  };
  const hits = res?.input.hits.filter((h) => h.guardrail === 'own_rules') ?? [];
  return (
    <Box title="Your own block rules" data-own-rules=""
      sub={`Words and patterns only your organisation knows: project code names, internal terms, your own account or ID formats. ${row.enabled ? 'On' : 'Off'} for ${row.features === 'all' ? 'every AI feature and the AI gateway' : `${row.features.length} AI feature(s)`}; turn it on or off and choose where it applies in the table above.`}>
      <div id="own-rules" className="flex scroll-mt-2 flex-col gap-3 px-4 py-3">
        {rules.length === 0 ? (
          <p className="text-[12.5px]" style={{ color: T.muted }} data-own-rules-empty>No rules yet. Add one, test it below, then Save at the top.</p>
        ) : (
          <table className={`w-full table-fixed border-collapse text-[12.5px] ${DENSE}`}>
            <colgroup><col style={{ width: '22%' }} /><col style={{ width: 140 }} /><col /><col style={{ width: 150 }} /><col style={{ width: 36 }} /></colgroup>
            <thead><tr style={{ color: T.ink2 }}>
              {['Name', 'Type', 'Word, phrase or pattern', 'When found', ''].map((h) => (
                <th key={h} className="px-1 text-left text-[11.5px] font-bold uppercase tracking-wide">{h}</th>))}
            </tr></thead>
            <tbody>
              {rules.map((r, i) => (
                <tr key={i} className="border-t" style={{ borderColor: T.line }} data-own-rule={i}>
                  <td className="px-1"><input value={r.name} disabled={!can} maxLength={80} aria-label={`Rule ${i + 1} name`} onChange={(e) => setOne(i, { name: e.target.value })} className={cell} style={{ borderColor: T.border }} /></td>
                  <td className="px-1">
                    <select value={r.kind} disabled={!can} aria-label={`Rule ${i + 1} type`} onChange={(e) => setOne(i, { kind: e.target.value as OwnRule['kind'] })} className={cell} style={{ borderColor: T.border }}>
                      {Object.entries(KIND_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                    </select>
                  </td>
                  <td className="px-1"><input value={r.pattern} disabled={!can} maxLength={300} aria-label={`Rule ${i + 1} word or pattern`} onChange={(e) => setOne(i, { pattern: e.target.value })}
                    placeholder={r.kind === 'regex' ? 'e.g. \\bACC-\\d{8}\\b' : 'e.g. Project Falcon'} className={`${cell} font-mono`} style={{ borderColor: T.border }} /></td>
                  <td className="px-1">
                    <select value={r.action} disabled={!can} aria-label={`Rule ${i + 1} action`} onChange={(e) => setOne(i, { action: e.target.value as OwnRule['action'] })} className={cell} style={{ borderColor: T.border }}>
                      {Object.entries(ACTION_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                    </select>
                  </td>
                  <td className="px-1 text-center">
                    <button type="button" disabled={!can} onClick={() => setRules(rules.filter((_, j) => j !== i))} aria-label={`Remove rule ${i + 1}`} data-action="remove-rule"
                      className="rounded p-1 hover:bg-[#FDECEC] disabled:opacity-50" style={{ color: T.danger }}><Trash2 size={14} aria-hidden /></button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" disabled={!can || rules.length >= 100} data-action="add-rule"
            onClick={() => setRules([...rules, { name: `Rule ${rules.length + 1}`, kind: 'keyword', pattern: '', action: 'redact' }])}
            className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50" style={{ borderColor: T.base, color: T.base }}>
            <Plus size={14} aria-hidden /> Add a rule
          </button>
          <span className="text-[11.5px]" style={{ color: T.muted }}>
            A word or phrase matches whole words in any case. A pattern is a regular expression (Python style); one that could hang or match empty text is refused.
          </span>
        </div>
        <div className="flex flex-col gap-2 border-t pt-3" style={{ borderColor: T.line }} data-own-rules-test>
          <label className="text-[12px] font-bold" style={{ color: T.text }} htmlFor="own-rules-test">Test the rules on screen (saved or not)</label>
          <div className="flex flex-wrap items-start gap-2">
            <textarea id="own-rules-test" value={text} onChange={(e) => setText(e.target.value)} rows={2} placeholder="Type text that should, or should not, match."
              className="min-w-[260px] flex-1 rounded-md border px-2 py-1.5 text-[12.5px]" style={{ borderColor: T.border }} data-own-rules-input />
            <button type="button" onClick={check} disabled={busy || !text.trim()} data-action="own-rules-check"
              className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50" style={{ background: T.base }}>
              {busy ? 'Checking...' : 'Check'}
            </button>
          </div>
          {err && <p className="text-[12px] font-semibold" style={{ color: T.danger }} data-own-rules-error>{err}</p>}
          {res && (
            <div className="flex flex-col gap-1 text-[12.5px]" data-own-rules-result={hits.some((h) => h.action === 'blocked') ? 'blocked' : hits.length ? 'matched' : 'none'}>
              {hits.length === 0 ? <p style={{ color: T.muted }}>No rule matched.</p> : hits.map((h, i) => (
                <p key={i} style={{ color: h.action === 'blocked' ? T.danger : T.warning }} className="font-semibold">
                  {h.action === 'blocked' ? 'Stops the request' : h.action === 'redacted' ? 'Hidden' : 'Warning'}: {h.detail}</p>
              ))}
              <p className="whitespace-pre-wrap break-words rounded-md border px-2 py-1" style={{ borderColor: T.border, color: T.text }} data-own-rules-after>
                {hits.some((h) => h.action === 'blocked') ? 'Not sent: the AI would not be called.' : <Marked text={res.input.text} />}
              </p>
              <p className="text-[11.5px]" style={{ color: T.muted }}>The other guardrails ran too: the full result is in Test a prompt and in Activity.</p>
            </div>
          )}
        </div>
      </div>
    </Box>
  );
}
