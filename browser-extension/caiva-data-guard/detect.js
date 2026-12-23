/* CAIVA Data Guard - the detectors, in plain JS (content script and node tests share this file).
 *
 * Mirrors the server so both sides agree:
 * - personal data: backend/grc/ai_gateway/detectors.py (the regex path) + rails/config.yml recognizers
 *   (card 13-19 digits + Luhn, IBAN + mod 97 incl. PK IBANs, CNIC, NTN, passport, e-mail), the time-stamp rule
 *   (_bare_number_noise), the context-word rule (_lacks_context) and the overlap rule (_dedupe, highest score wins);
 *   US SSN follows Presidio's UsSsnRecognizer (3-2-4 with one kind of separator, its invalid-number rules).
 * - secrets: backend/grc/modules/data_protection/detect.py = the gateway's secret recognizers (rails/config.yml) plus
 *   the data-leak rule's shapes (ai_observability/leaks.py), overlapping spans counted once.
 * One browser-only difference (README "Differences from the server"): an unquoted "password: value" counts only when
 * the value looks like a password (valueOk), so "password: required" does not block.
 *
 * Only hit positions leave this file; values are never stored or sent.
 */
(function (root) {
  'use strict';

  var KINDS = ['secret', 'card', 'cnic', 'iban', 'ntn', 'passport', 'ssn', 'email'];
  var TAGS = { secret: 'SECRET', card: 'CARD', cnic: 'CNIC', iban: 'IBAN', ntn: 'NTN', passport: 'PASSPORT',
    ssn: 'SSN', email: 'EMAIL' };
  // one, many: for the dialog's plain words
  var NAMES = {
    secret: ['password, key or token', 'passwords, keys or tokens'], card: ['card number', 'card numbers'],
    cnic: ['CNIC', 'CNICs'], iban: ['IBAN / account number', 'IBANs / account numbers'], ntn: ['NTN', 'NTNs'],
    passport: ['passport number', 'passport numbers'], ssn: ['US SSN', 'US SSNs'],
    email: ['e-mail address', 'e-mail addresses']
  };

  // Python's \w is Unicode (letters, digits, _); the same here so Urdu text glued to a number behaves the same.
  var W = '\\p{L}\\p{N}_';

  // ---------- checksums ----------
  function luhnOk(digits) {
    var total = 0;
    for (var i = 0; i < digits.length; i++) {
      var n = digits.charCodeAt(digits.length - 1 - i) - 48;
      if (n < 0 || n > 9) return false;
      total += (i % 2) ? (n > 4 ? n * 2 - 9 : n * 2) : n;
    }
    return digits.length > 0 && total % 10 === 0;
  }

  // ISO 13616: 15-34 characters, country letters, check digits, then mod 97 of the rearranged number is 1.
  function ibanOk(value) {
    var v = value.replace(/\s/g, '').toUpperCase();
    if (!/^[A-Z]{2}\d{2}[A-Z0-9]+$/.test(v) || v.length < 15 || v.length > 34) return false;
    var s = v.slice(4) + v.slice(0, 4), rem = 0;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      var d = c <= 57 ? String(c - 48) : String(c - 55);   // A=10 .. Z=35
      for (var j = 0; j < d.length; j++) rem = (rem * 10 + (d.charCodeAt(j) - 48)) % 97;
    }
    return rem === 1;
  }

  // ---------- personal data (detectors.py / config.yml) ----------
  var CARD_RE = /(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])/g;
  var IBAN_RE = /(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])/g;
  var EMAIL_RE = /\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b/g;
  var CNIC_DASHED_RE = new RegExp('(?<![' + W + '-])\\d{5}-\\d{7}-\\d(?![' + W + '-])', 'gu');
  var CNIC_BARE_RE = new RegExp('(?<![' + W + '.-])[1-7]\\d{12}(?![' + W + '-]|\\.\\d)', 'gu');
  var NTN_RE = new RegExp('(?<![' + W + '-])\\d{7}-?\\d(?![' + W + '-]|\\.\\d)', 'gu');
  var PASSPORT_RE = new RegExp('(?<![' + W + '-])(?!KB)[A-Z]{2}\\d{7}(?![' + W + '-])', 'gu');
  var SSN_RE = /\b(\d{3})[- .](\d{2})[- .](\d{4})\b/g;

  // An NTN or passport number counts only with its own word within 40 characters either side (_lacks_context).
  var CONTEXT_WORDS = {
    ntn: /\b(?:ntn|national\s+tax|tax\s*(?:payer|number|no|id|registration)|fbr|strn)\b|ٹیکس|این\s*ٹی\s*این/i,
    passport: /passport|پاسپورٹ/i
  };
  var CONTEXT_WINDOW = 40;
  // A bare 13-digit number is a CNIC only with an identity-card word within 30 characters; a bare 13-digit "card"
  // in the millisecond time-stamp range of 2001-2100 is dropped (_bare_number_noise).
  var ID_WORDS = /\b(?:c?nic|id[\s-]?card|identity\s+card|national\s+id)\b|شناختی/i;
  var ID_WINDOW = 30;
  var EPOCH_MS = [1000000000000, 4102444800000];

  function near(text, h, win) {
    return text.slice(Math.max(0, h.start - win), h.start) + ' ' + text.slice(h.end, h.end + win);
  }

  function ssnOk(v) {   // Presidio UsSsnRecognizer.invalidate_result, inverted
    var seps = v.replace(/\d/g, '');
    if (seps[0] !== seps[1]) return false;
    var d = v.replace(/\D/g, '');
    if (/^(\d)\1*$/.test(d)) return false;
    if (d.slice(3, 5) === '00' || d.slice(5) === '0000') return false;
    var samples = ['000', '666', '123456789', '98765432', '078051120'];
    for (var i = 0; i < samples.length; i++) if (d.indexOf(samples[i]) === 0) return false;
    return true;
  }

  // [kind, regex, score, value check]
  var PII_RULES = [
    ['email', EMAIL_RE, 0.8, null],
    ['card', CARD_RE, 0.8, function (v) { return luhnOk(v.replace(/\D/g, '')); }],
    ['iban', IBAN_RE, 1.0, ibanOk],
    ['cnic', CNIC_DASHED_RE, 1.0, null],
    ['cnic', CNIC_BARE_RE, 0.85, null],
    ['ntn', NTN_RE, 0.8, null],
    ['passport', PASSPORT_RE, 0.8, null],
    ['ssn', SSN_RE, 0.5, ssnOk]
  ];

  // ---------- secrets ----------
  // The server (data_protection/detect.py) counts the gateway's secret recognizers (rails/config.yml: API_KEY,
  // ACCESS_TOKEN, PRIVATE_KEY, CONNECTION_STRING, PASSWORD) plus the data-leak rule's shapes (leaks.py); the same here.
  var LEAK_NAMES = 'password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|apikey|access[_-]?key|secret[_-]?key|' +
    'private[_-]?key|auth[_-]?token|access[_-]?token|refresh[_-]?token|bot[_-]?token';
  var PASSWORD_NAMES = 'pass(?:word|wd|phrase)?|pwd|secret|api[_-]?key|client[_-]?secret|auth[_-]?token|' +
    'snmp[_-]?community|community[_-]?string';
  var DB_SCHEMES = 'postgres(?:ql)?|mysql|mariadb|mongodb(?:\\+srv)?|redis|amqp|mssql|sqlserver|oracle|ldaps?|smb|ftp';
  var PLACEHOLDER = /\*\*\*|\$\{|\{\{|<|>|^x+$|your|change.?me|example|placeholder|dummy|redacted|\.\.\.|^(?:password|secret|token|none|null|true|false|undefined)$/i;

  // [regex, group to mask (0 = whole match), check]
  var SECRET_RULES = [
    // rails/config.yml recognizers
    [/\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}/g, 0, null],
    [/\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g, 0, null],
    [/\bgh[pousr]_[A-Za-z0-9]{30,}\b/g, 0, null],
    [/\bxox[baprs]-[A-Za-z0-9-]{10,}/g, 0, null],
    [/\bAIza[0-9A-Za-z_-]{35}\b/g, 0, null],
    [/\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/g, 0, null],
    [/\bbearer\s+[A-Za-z0-9._~+/=-]{20,}/gi, 0, null],
    [/-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----/g, 0, null],
    [new RegExp('\\b(?:' + DB_SCHEMES + ')://[^\\s:@/]+:[^\\s@/]+@[^\\s"\']+', 'gi'), 0, null],
    // key = value pairs: the value is masked, the name stays readable
    [/\b(?:AccountKey|SharedAccessKey|Password|Pwd)\s*=\s*([^;\s"']{4,})/dgi, 1, function (m) { return valueOk(m[1]); }],
    [new RegExp('\\b(?:' + PASSWORD_NAMES + ')\\s*[:=]\\s*["\']?([^\\s"\',;]{4,})', 'dgi'), 1,
      function (m) { return valueOk(m[1]); }],
    // leaks.py shapes
    [/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[A-Za-z0-9+/=\s]{40,}/g, 0, null],
    [/(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])/g, 0, null],
    [/\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})/g, 0, null],
    [/\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}/g, 0, null],
    [/\b[rs]k_live_[0-9A-Za-z]{20,}/g, 0, null],
    [/\bBearer\s+([A-Za-z0-9._~+/-]{20,}=*)/g, 0, null],
    [/\b[a-z][a-z0-9+.-]*:\/\/([^\s:/@'"]+:([^\s@/'"]{4,}))@/dgi, 1, function (m) { return !PLACEHOLDER.test(m[2]); }],
    [new RegExp('(?<![A-Za-z0-9_])["\']?(?:' + LEAK_NAMES + ')["\']?\\s*[:=]\\s*(["\'])([^"\'\\s]{8,200})\\1', 'dgi'), 2,
      function (m) { return classes(m[2]) >= 2 && !PLACEHOLDER.test(m[2]); }]
  ];

  function classes(v) {
    return (/[a-z]/.test(v) ? 1 : 0) + (/[A-Z]/.test(v) ? 1 : 0) + (/\d/.test(v) ? 1 : 0) + (/[^A-Za-z0-9]/.test(v) ? 1 : 0);
  }

  // Browser-only filter on an unquoted "password: value" (the server's PASSWORD recognizer takes any 4+ characters):
  // a block must not fire on "password: required", "secret: true" or "pwd = self.pwd". The value counts with a letter
  // and a digit, or three kinds of character, and never as a placeholder or a dotted name without digits.
  function valueOk(v) {
    if (PLACEHOLDER.test(v)) return false;
    if (/^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$/.test(v) && !/\d/.test(v)) return false;
    return (/[A-Za-z]/.test(v) && /\d/.test(v)) || classes(v) >= 3;
  }

  // ---------- the scan ----------
  function scan(rx, text, fn) {
    rx.lastIndex = 0;
    var m;
    while ((m = rx.exec(text)) !== null) {
      if (m[0] === '') { rx.lastIndex++; continue; }
      fn(m);
    }
  }

  function piiHits(text) {
    var hits = [];
    PII_RULES.forEach(function (r) {
      scan(r[1], text, function (m) {
        if (!r[3] || r[3](m[0])) hits.push({ kind: r[0], start: m.index, end: m.index + m[0].length, score: r[2] });
      });
    });
    return hits.filter(function (h) { return !bareNumberNoise(text, h) && !lacksContext(text, h); });
  }

  function bareNumberNoise(text, h) {
    var v = text.slice(h.start, h.end);
    if (!/^\d{13}$/.test(v)) return false;
    if (h.kind === 'cnic') return !ID_WORDS.test(near(text, h, ID_WINDOW));
    return h.kind === 'card' && Number(v) >= EPOCH_MS[0] && Number(v) <= EPOCH_MS[1];
  }

  function lacksContext(text, h) {
    var words = CONTEXT_WORDS[h.kind];
    return words ? !words.test(near(text, h, CONTEXT_WINDOW)) : false;
  }

  /** Secret spans, overlaps merged into one (data_protection/detect.py _secret_spans). */
  function secretHits(text) {
    var spans = [];
    SECRET_RULES.forEach(function (r) {
      scan(r[0], text, function (m) {
        if (r[2] && !r[2](m)) return;
        spans.push(r[1] ? m.indices[r[1]] : [m.index, m.index + m[0].length]);
      });
    });
    spans.sort(function (a, b) { return (a[0] - b[0]) || (a[1] - b[1]); });
    var merged = [];
    spans.forEach(function (s) {
      var last = merged[merged.length - 1];
      if (last && s[0] < last.end) last.end = Math.max(last.end, s[1]);
      else merged.push({ kind: 'secret', start: s[0], end: s[1] });
    });
    return merged;
  }

  // Overlaps resolve to the highest score, then the earliest start (detectors._dedupe).
  function dedupe(hits) {
    var kept = [];
    hits.slice().sort(function (a, b) { return (b.score - a.score) || (a.start - b.start); }).forEach(function (h) {
      if (kept.every(function (k) { return h.end <= k.start || h.start >= k.end; })) kept.push(h);
    });
    return kept;
  }

  /** Every sensitive value in text: [{kind, start, end}] sorted by start, no overlaps. Secrets first; a personal-data
   *  hit that overlaps a secret is not counted again (as on the server). */
  function findAll(text) {
    if (!text || typeof text !== 'string') return [];
    var secrets = secretHits(text);
    var pii = dedupe(piiHits(text)).filter(function (h) {
      return secrets.every(function (s) { return h.end <= s.start || h.start >= s.end; });
    });
    return secrets.concat(pii).map(function (h) { return { kind: h.kind, start: h.start, end: h.end }; })
      .sort(function (a, b) { return a.start - b.start; });
  }

  // A paste of a whole log must not freeze the tab: the first 200,000 and the last 20,000 characters are checked
  // (about 0.2 s); above 1 MB nothing is checked and the policy decides (see CaivaPolicy.decideTooLarge).
  var SCAN_HEAD = 200000, SCAN_TAIL = 20000, TOO_LARGE = 1000000;

  /** {hits, tooLarge, partial}: findAll within the caps above; tail hits keep their offsets in the whole text. */
  function scanText(text) {
    if (!text || typeof text !== 'string') return { hits: [], tooLarge: false, partial: false };
    if (text.length > TOO_LARGE) return { hits: [], tooLarge: true, partial: false };
    if (text.length <= SCAN_HEAD + SCAN_TAIL) return { hits: findAll(text), tooLarge: false, partial: false };
    var tailStart = text.length - SCAN_TAIL;
    var tail = findAll(text.slice(tailStart)).map(function (h) {
      return { kind: h.kind, start: h.start + tailStart, end: h.end + tailStart };
    });
    return { hits: findAll(text.slice(0, SCAN_HEAD)).concat(tail), tooLarge: false, partial: true };
  }

  /** {kind: n} of the hits. */
  function countKinds(hits) {
    var out = {};
    hits.forEach(function (h) { out[h.kind] = (out[h.kind] || 0) + 1; });
    return out;
  }

  /** text with each hit replaced by <TAG> (<CARD>, <CNIC>, <SECRET>...). hits must come from findAll(text). */
  function mask(text, hits) {
    var out = '', last = 0;
    hits.forEach(function (h) {
      out += text.slice(last, h.start) + '<' + (TAGS[h.kind] || 'HIDDEN') + '>';
      last = h.end;
    });
    return out + text.slice(last);
  }

  var api = { KINDS: KINDS, TAGS: TAGS, NAMES: NAMES, findAll: findAll, scanText: scanText, countKinds: countKinds, mask: mask,
    LIMITS: { SCAN_HEAD: SCAN_HEAD, SCAN_TAIL: SCAN_TAIL, TOO_LARGE: TOO_LARGE },
    luhnOk: luhnOk, ibanOk: ibanOk };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CaivaDetect = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
