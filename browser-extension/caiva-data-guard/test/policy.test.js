'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const P = require('../policy.js');
const D = require('../detect.js');

// the server's defaults (contract): secret/card/cnic/iban block, ntn/passport/ssn warn, email off
const DEFAULTS = P.sanitize({
  version: '7', enabled: true, allow_send_anyway: true, mask_option: true, message: 'Ask the IT desk.',
  rules: { secret: 'block', card: 'block', cnic: 'block', iban: 'block', ntn: 'warn', passport: 'warn', ssn: 'warn', email: 'off' },
  sites: ['chatgpt.com', 'claude.ai', 'gemini.google.com', 'deepseek.com'], refresh_minutes: 15
});
const decide = (text, policy = DEFAULTS) => P.decide(policy, D.findAll(text));

test('block wins over warn; kinds lists only kinds with a rule', () => {
  const d = decide('NTN 1234567-8 and card 4111111111111111 and a@b.com');
  assert.equal(d.action, 'block');
  assert.deepEqual(d.kinds, { ntn: 1, card: 1 });
  assert.equal(d.sendAnyway, false);                 // "send anyway" is only for a warning
  assert.equal(d.mask, true);
});

test('warn offers send anyway when the policy allows it', () => {
  const d = decide('Passport number AB1234567');
  assert.equal(d.action, 'warn');
  assert.equal(d.sendAnyway, true);
  const strict = P.sanitize(Object.assign({}, DEFAULTS, { allow_send_anyway: false, mask_option: false }));
  const d2 = P.decide(strict, D.findAll('Passport number AB1234567'));
  assert.equal(d2.sendAnyway, false);
  assert.equal(d2.mask, false);
});

test('a kind set to off is allowed and not masked', () => {
  const d = decide('mail me at jane.roe@example.com');
  assert.equal(d.action, 'allow');
  assert.deepEqual(d.hits, []);
  const text = 'card 4111111111111111 to jane.roe@example.com';
  const d2 = decide(text);
  assert.equal(D.mask(text, d2.hits), 'card <CARD> to jane.roe@example.com');
});

test('no hits, no policy rules: allow', () => {
  assert.equal(decide('hello').action, 'allow');
  assert.equal(P.decide(P.sanitize({ enabled: true }), D.findAll('card 4111111111111111')).action, 'allow');
});

test('sanitize: unknown rules become off, refresh is clamped, sites are cleaned', () => {
  const p = P.sanitize({ enabled: 'yes', rules: { card: 'BLOCK', cnic: 'warn', evil: 'block' }, refresh_minutes: 1,
    sites: ['https://ChatGPT.com/c/1', '*.claude.ai', 'not a domain', 42, 'localhost'], message: 'x'.repeat(400) });
  assert.equal(p.enabled, false);                     // only true is true
  assert.equal(p.rules.card, 'off');
  assert.equal(p.rules.cnic, 'warn');
  assert.equal(p.rules.evil, undefined);
  assert.equal(p.refresh_minutes, 5);
  assert.deepEqual(p.sites, ['chatgpt.com', 'claude.ai']);
  assert.equal(p.message.length, 300);
  assert.equal(P.sanitize(null), null);
  assert.equal(P.sanitize({ refresh_minutes: 'x' }).refresh_minutes, 15);
});

test('site matching: the domain and its subdomains only', () => {
  assert.ok(P.siteMatches('chat.deepseek.com', DEFAULTS.sites));
  assert.ok(P.siteMatches('CLAUDE.AI', DEFAULTS.sites));
  assert.ok(!P.siteMatches('evildeepseek.com', DEFAULTS.sites));
  assert.ok(!P.siteMatches('google.com', DEFAULTS.sites));
  assert.ok(!P.siteMatches('chatgpt.com.evil.net', DEFAULTS.sites));
});

test('inactive when not set up, off, or not an AI site', () => {
  assert.ok(P.activeOn(DEFAULTS, 'chatgpt.com'));
  assert.ok(!P.activeOn(null, 'chatgpt.com'));
  assert.ok(!P.activeOn(Object.assign({}, DEFAULTS, { enabled: false }), 'chatgpt.com'));
  assert.ok(!P.activeOn(DEFAULTS, 'mail.bank.pk'));
});

test('describe: plain words with counts, never the values', () => {
  assert.equal(P.describe({ card: 1, cnic: 1 }, D.NAMES), '1 card number and 1 CNIC');
  assert.equal(P.describe({ secret: 2, iban: 1, email: 3 }, D.NAMES),
    '2 passwords, keys or tokens, 1 IBAN / account number and 3 e-mail addresses');
  assert.equal(P.describe({}, D.NAMES), '');
});

test('skip_sites win over sites, subdomains included', () => {
  const p = P.sanitize({ ...DEFAULTS, sites: ['google.com', 'openai.com'], skip_sites: ['mail.google.com', 'https://Platform.OpenAI.com/'] });
  assert.deepEqual(p.skip_sites, ['mail.google.com', 'platform.openai.com']);
  assert.ok(P.activeOn(p, 'gemini.google.com'));
  assert.ok(!P.activeOn(p, 'mail.google.com'));
  assert.ok(!P.activeOn(p, 'eu.mail.google.com'));
  assert.ok(P.activeOn(p, 'chat.openai.com'));
  assert.ok(!P.activeOn(p, 'platform.openai.com'));
  assert.ok(P.siteMatches('chatgpt.com', ['chatgpt.com']));            // no skip list
});

test('too large to check: the strictest rule decides, nothing to mask', () => {
  const d = P.decideTooLarge(DEFAULTS);
  assert.equal(d.action, 'block');
  assert.equal(d.mask, false);
  assert.deepEqual(d.kinds, {});
  const warnOnly = P.sanitize({ ...DEFAULTS, rules: { ntn: 'warn' } });
  assert.equal(P.decideTooLarge(warnOnly).action, 'warn');
  assert.equal(P.decideTooLarge(warnOnly).sendAnyway, true);
  assert.equal(P.decideTooLarge(P.sanitize({ enabled: true })).action, 'allow');
});
