'use strict';
// Detector unit cases beyond the shared vectors: browser-only rules, false-positive guards, masking.
const test = require('node:test');
const assert = require('node:assert/strict');
const D = require('../detect.js');

const kinds = (text) => D.countKinds(D.findAll(text));

test('checksums: Luhn and IBAN mod 97', () => {
  assert.ok(D.luhnOk('4111111111111111'));
  assert.ok(!D.luhnOk('4111111111111112'));
  assert.ok(!D.luhnOk(''));
  assert.ok(D.ibanOk('PK36SCBL0000001123456702'));
  assert.ok(D.ibanOk('pk36 scbl 0000 0011 2345 6702'));       // spaces and case do not matter to the checksum
  assert.ok(!D.ibanOk('PK36SCBL0000001123456703'));
  assert.ok(!D.ibanOk('PK36SCBL00'));                            // too short
});

test('cards: Amex 15 digits, Mastercard; time stamp and bad Luhn are not cards', () => {
  assert.deepEqual(kinds('amex 378282246310005'), { card: 1 });
  assert.deepEqual(kinds('MC 5555 5555 5555 4444'), { card: 1 });
  assert.deepEqual(kinds('ts=1734012345678'), {});
  assert.deepEqual(kinds('4111-1111-1111-1112'), {});
  assert.deepEqual(kinds('order 123456789012'), {});             // 12 digits: too short for a card
});

test('CNIC: undashed only with an identity-card word near it', () => {
  assert.deepEqual(kinds('3520212345671'), {});
  assert.deepEqual(kinds('his ID card 3520212345671'), { cnic: 1 });
  assert.deepEqual(kinds('شناختی کارڈ 35202-1234567-1'), { cnic: 1 });
  assert.deepEqual(kinds('x35202-1234567-1'), {});                // glued to a letter: not a CNIC
});

test('NTN, passport and SSN need their shape and rules', () => {
  assert.deepEqual(kinds('FBR tax number 12345678'), { ntn: 1 });
  assert.deepEqual(kinds('passport: KB1234567'), {});            // KB numbers are Windows updates
  assert.deepEqual(kinds('SSN 536-22-1234'), { ssn: 1 });
  assert.deepEqual(kinds('SSN 123-45-6789'), {});                // a published sample number
  assert.deepEqual(kinds('SSN 536-00-1234'), {});                // group 00 is never issued
  assert.deepEqual(kinds('SSN 536-22.1234'), {});                // mixed separators
});

test('secrets: provider keys, PEM blocks, connection strings', () => {
  assert.deepEqual(kinds('token ghp_' + 'a'.repeat(36)), { secret: 1 });
  assert.deepEqual(kinds('slack xoxb-1234567890-abcdefghij'), { secret: 1 });
  assert.deepEqual(kinds('AIza' + 'B'.repeat(35)), { secret: 1 });
  assert.deepEqual(kinds('-----BEGIN RSA PRIVATE KEY-----\n' + 'A'.repeat(64) + '\n-----END RSA PRIVATE KEY-----'),
    { secret: 1 });
  assert.deepEqual(kinds('Server=db;User Id=sa;Password=Str0ng!Pass;'), { secret: 1 });
  assert.deepEqual(kinds('https://ali:Hunter22@files.bank.pk/x'), { secret: 1 });
});

test('secrets: unquoted password values that are words or code are not secrets (browser rule)', () => {
  assert.deepEqual(kinds('password: Pak1stan2024'), { secret: 1 });
  assert.deepEqual(kinds('pwd=Abc@def'), { secret: 1 });            // three kinds of character
  assert.deepEqual(kinds('password: required'), {});
  assert.deepEqual(kinds('secret: true'), {});
  assert.deepEqual(kinds('password = self.password'), {});
  assert.deepEqual(kinds('password=${DB_PASSWORD}'), {});
  assert.deepEqual(kinds('max_tokens=4096 temperature=0.2'), {});
  assert.deepEqual(kinds('"password": "changeme123"'), {});         // a placeholder
});

test('no false positives on ordinary IT text', () => {
  const text = [
    'Patch CVE-2021-44228 with KB5034441 on DESKTOP-CE3EFJB (Windows 10.0.26300).',
    'Commit 3f1e2d4c5b6a79881726354453627180a9b8c7d6 fixed it; request id 550e8400-e29b-41d4-a716-446655440000.',
    'Server 192.168.10.25:8443, backup at 2026-12-23 02:00, phone 0300-1234567.',
    'The password policy needs 12 characters. Reset your password from the portal.',
    'Invoice INV-2026-000123 total 1,250,000.00 PKR.'
  ].join('\n');
  assert.deepEqual(kinds(text), {});
});

test('secret spans win over personal data inside them', () => {
  // user:pass@host is not also an e-mail address
  assert.deepEqual(kinds('mysql://root:S3cret99@db.bank.pk/core'), { secret: 1 });
});

test('mask replaces each hit with its tag and keeps the rest', () => {
  const text = 'Card 4111 1111 1111 1111, CNIC 35202-1234567-1, IBAN PK36SCBL0000001123456702, password=Winter2024!x end';
  assert.equal(D.mask(text, D.findAll(text)), 'Card <CARD>, CNIC <CNIC>, IBAN <IBAN>, password=<SECRET> end');
  assert.equal(D.mask('nothing here', D.findAll('nothing here')), 'nothing here');
});

test('hits are sorted and never overlap', () => {
  const text = 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop and 4111111111111111';
  const hits = D.findAll(text);
  for (let i = 1; i < hits.length; i++) assert.ok(hits[i].start >= hits[i - 1].end);
  assert.deepEqual(D.countKinds(hits), { secret: 1, card: 1 });
});

test('large text is scanned in reasonable time', () => {
  const big = ('Lorem ipsum 12345 dolor sit amet, a=b; ' + '9'.repeat(30) + ' ').repeat(20000);   // ~1.4 MB
  const t0 = Date.now();
  D.findAll(big);
  assert.ok(Date.now() - t0 < 3000, 'took ' + (Date.now() - t0) + ' ms');
});

test('scanText: head and tail of a big text are checked, offsets kept; above 1 MB it is too large', () => {
  const { SCAN_HEAD, SCAN_TAIL, TOO_LARGE } = D.LIMITS;
  const filler = (n) => 'lorem ipsum '.repeat(Math.ceil(n / 12)).slice(0, n);
  const head = 'card 4111111111111111 ';
  const tail = ' CNIC 35202-1234567-1';
  const text = head + filler(400000) + 'IBAN PK36SCBL0000001123456702 ' + filler(100000) + tail;
  const r = D.scanText(text);
  assert.equal(r.partial, true);
  assert.deepEqual(D.countKinds(r.hits), { card: 1, cnic: 1 });    // the IBAN in the middle is not read (cap)
  const cnic = r.hits.find((h) => h.kind === 'cnic');
  assert.equal(text.slice(cnic.start, cnic.end), '35202-1234567-1');
  assert.ok(D.mask(text, r.hits).endsWith('CNIC <CNIC>'));
  assert.deepEqual(D.scanText(filler(SCAN_HEAD + SCAN_TAIL)), { hits: [], tooLarge: false, partial: false });
  assert.deepEqual(D.scanText(filler(TOO_LARGE + 1)), { hits: [], tooLarge: true, partial: false });
  const t0 = Date.now();
  D.scanText(('a=b 12345 ' + '9'.repeat(30) + ' ').repeat(Math.floor(TOO_LARGE / 42)));
  assert.ok(Date.now() - t0 < 1000, 'capped scan took ' + (Date.now() - t0) + ' ms');
});
