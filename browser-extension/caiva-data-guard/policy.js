/* CAIVA Data Guard - what to do with what was found (shared by the content script, the service worker and tests). */
(function (root) {
  'use strict';

  var RULES = ['off', 'warn', 'block'];
  var KINDS = ['secret', 'card', 'cnic', 'iban', 'ntn', 'passport', 'ssn', 'email'];
  var MIN_REFRESH = 5, MAX_REFRESH = 1440, DEFAULT_REFRESH = 15;

  function str(v, max) { return typeof v === 'string' ? v.slice(0, max) : ''; }

  function cleanDomain(d) {
    if (typeof d !== 'string') return '';
    d = d.trim().toLowerCase().replace(/^[a-z]+:\/\//, '').replace(/[/:].*$/, '').replace(/^\*\./, '').replace(/\.$/, '');
    return /^[a-z0-9.-]{1,253}$/.test(d) && d.indexOf('.') > 0 ? d : '';
  }

  /** The server's policy answer, checked field by field: anything unknown is dropped, a missing rule is "off". */
  function sanitize(p) {
    if (!p || typeof p !== 'object') return null;
    var rules = {};
    KINDS.forEach(function (k) {
      var r = p.rules && p.rules[k];
      rules[k] = RULES.indexOf(r) >= 0 ? r : 'off';
    });
    var domains = function (list) { return Array.isArray(list) ? list.slice(0, 5000).map(cleanDomain).filter(Boolean) : []; };
    var refresh = Number(p.refresh_minutes);
    return {
      version: str(String(p.version == null ? '' : p.version), 64),
      enabled: p.enabled === true,
      rules: rules,
      allow_send_anyway: p.allow_send_anyway !== false,
      mask_option: p.mask_option !== false,
      message: str(p.message, 300),
      sites: domains(p.sites),
      skip_sites: domains(p.skip_sites),
      refresh_minutes: isFinite(refresh) && refresh > 0
        ? Math.min(MAX_REFRESH, Math.max(MIN_REFRESH, Math.round(refresh))) : DEFAULT_REFRESH
    };
  }

  function under(h, list) {
    return Array.isArray(list) && list.some(function (d) { return h === d || h.slice(-(d.length + 1)) === '.' + d; });
  }

  /** True when hostname is one of the sites or below one (chat.deepseek.com under deepseek.com), unless it is a
   *  skipped site or below one: skip_sites is checked first. */
  function siteMatches(hostname, sites, skipSites) {
    var h = cleanDomain(hostname || '');
    return !!h && !under(h, skipSites) && under(h, sites);
  }

  /** Is the extension active on this page? Off (do nothing at all) unless a policy is on and lists the site. */
  function activeOn(policy, hostname) {
    return !!(policy && policy.enabled && siteMatches(hostname, policy.sites, policy.skip_sites));
  }

  /**
   * hits from CaivaDetect.findAll -> {action: "block"|"warn"|"allow", kinds: {kind: n} (only kinds with a rule),
   * hits: the hits to mask (only kinds with a rule), sendAnyway, mask}.
   */
  function decide(policy, hits) {
    var flagged = [], kinds = {}, worst = 0;
    (hits || []).forEach(function (h) {
      var rule = policy && policy.rules ? policy.rules[h.kind] : 'off';
      var level = RULES.indexOf(rule);
      if (level <= 0) return;
      flagged.push(h);
      kinds[h.kind] = (kinds[h.kind] || 0) + 1;
      if (level > worst) worst = level;
    });
    var action = worst === 2 ? 'block' : worst === 1 ? 'warn' : 'allow';
    return {
      action: action, kinds: kinds, hits: flagged,
      sendAnyway: action === 'warn' && !!policy.allow_send_anyway,
      mask: action !== 'allow' && !!policy.mask_option
    };
  }

  /** A text too large to check: the strictest rule the policy has decides (any block -> block, else any warn ->
   *  warn); nothing can be masked because nothing was read. */
  function decideTooLarge(policy) {
    var worst = 0;
    KINDS.forEach(function (k) { worst = Math.max(worst, RULES.indexOf(policy && policy.rules ? policy.rules[k] : 'off')); });
    var action = worst === 2 ? 'block' : worst === 1 ? 'warn' : 'allow';
    return { action: action, kinds: {}, hits: [], tooLarge: true, mask: false,
      sendAnyway: action === 'warn' && !!policy.allow_send_anyway };
  }

  /** "1 card number and 2 CNICs" in a fixed order. names = CaivaDetect.NAMES. */
  function describe(kinds, names) {
    var parts = KINDS.filter(function (k) { return kinds[k] > 0; }).map(function (k) {
      var n = kinds[k], nm = names && names[k] ? names[k][n === 1 ? 0 : 1] : k;
      return n + ' ' + nm;
    });
    if (parts.length <= 1) return parts.join('');
    return parts.slice(0, -1).join(', ') + ' and ' + parts[parts.length - 1];
  }

  var api = { RULES: RULES, KINDS: KINDS, sanitize: sanitize, siteMatches: siteMatches, activeOn: activeOn,
    decide: decide, decideTooLarge: decideTooLarge, describe: describe, cleanDomain: cleanDomain };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CaivaPolicy = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
