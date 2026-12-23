// Self-check for the Data protection page's pure helpers. Run: node "src/app/(dashboard)/ai/data-protection/_pure.selfcheck.mjs"
import assert from 'node:assert/strict';
import { parseDomains, segments } from './_pure.ts';

assert.deepEqual(parseDomains('chat.example.com\nhttps://Gemini.Google.com/app?x=1, *.poe.com chat.example.com'),
  { ok: ['chat.example.com', 'gemini.google.com', 'poe.com'], bad: [] });
assert.deepEqual(parseDomains('localhost not_a_domain a.b:8080'), { ok: [], bad: ['localhost', 'not_a_domain', 'a.b:8080'] });
assert.deepEqual(parseDomains('  \n '), { ok: [], bad: [] });

const t = 'card 4111 1111 1111 1111 and a@b.co';
const card = { kind: 'card', label: 'Card numbers', start: 5, end: 24 };
const mail = { kind: 'email', label: 'E-mail', start: 29, end: 35 };
assert.deepEqual(segments(t, [mail, card]).map((s) => [s.text, s.hit?.kind]),
  [['card ', undefined], ['4111 1111 1111 1111', 'card'], [' and ', undefined], ['a@b.co', 'email']]);
// overlapping and out-of-range hits are dropped; nothing is shown twice
assert.equal(segments(t, [card, { ...card, start: 10, end: 12 }, { ...mail, end: 99 }]).map((s) => s.text).join(''), t);
assert.deepEqual(segments('', []), []);
// offsets are code points (Python): after an emoji (2 UTF-16 units, 1 code point) the highlight must not shift
const e = '\u{1F600} card 4111 1111 1111 1111!';
assert.deepEqual(segments(e, [{ kind: 'card', label: 'Card numbers', start: 7, end: 26 }]).map((s) => [s.text, s.hit?.kind]),
  [['\u{1F600} card ', undefined], ['4111 1111 1111 1111', 'card'], ['!', undefined]]);
// a hit ending at the last code point of a text with an emoji is still inside it
assert.equal(segments('\u{1F600}ab', [{ kind: 'email', label: 'E-mail', start: 1, end: 3 }])[1].text, 'ab');
console.log('data-protection _pure: ok');
