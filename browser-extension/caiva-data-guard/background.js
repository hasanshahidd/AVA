/* CAIVA Data Guard - service worker.
 * Config: chrome.storage.managed (set by GPO / Intune) first, else the options page's values in chrome.storage.local.
 * Fetches the policy on start and every refresh_minutes (alarm), caches it in storage.local for the content scripts,
 * queues events (kinds, counts, site, action - never any text) and sends them with backoff.
 * Everything lives in storage, so the worker can be stopped at any time (Manifest V3) and pick up where it was.
 */
'use strict';
importScripts('policy.js');

var POLICY_PATH = '/data-protection/browser/policy';
var EVENTS_PATH = '/data-protection/browser/events';
var QUEUE_CAP = 500, BATCH = 100, FETCH_TIMEOUT_MS = 15000;
var BACKOFF_MIN = 1, BACKOFF_MAX = 60, DEFAULT_REFRESH_MIN = 15;   // minutes
var EVENT_ACTIONS = ['blocked', 'warned', 'masked', 'sent_anyway', 'cancelled'];
var EVENT_TRIGGERS = ['paste', 'send', 'drop'];
var VERSION = chrome.runtime.getManifest().version;
// A host name, an IP (v4 or [v6]), localhost or a one-word intranet name; anything else is not reported.
var HOST_RE = /^(?:\[[0-9a-f:.]+\]|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*)$/i;

// The key lives in storage.local: only the worker and the extension's own pages may read it, never a content script
// (content.js asks for the policy by message). Chrome versions without setAccessLevel on local keep the default.
try {
  var lock = chrome.storage.local.setAccessLevel && chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
  if (lock && lock.catch) lock.catch(function () {});
} catch (e) { /* not supported here */ }
var BROWSER = /\bEdg\//.test(navigator.userAgent) ? 'Edge' : 'Chrome';

// One storage read-modify-write at a time (messages and alarms can arrive together).
var chain = Promise.resolve();
function serial(fn) {
  var run = chain.then(fn, fn);
  chain = run.catch(function () {});
  return run;
}

function today() { return new Date().toISOString().slice(0, 10); }

async function getConfig() {
  var managed = {};
  try { managed = await chrome.storage.managed.get(null); } catch (e) { managed = {}; }  // no policy store (e.g. Linux dev)
  if (managed && managed.server_url && managed.key) return clean(managed, 'managed');
  var local = (await chrome.storage.local.get('config')).config || {};
  return local.server_url && local.key ? clean(local, 'local') : null;
}

function clean(c, source) {
  var url = String(c.server_url).trim().replace(/\/+$/, '');
  if (!/^https:\/\//i.test(url) && !/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/i.test(url)) return null;  // TLS only
  return { server_url: url, key: String(c.key).trim(), device_name: String(c.device_name || '').slice(0, 120),
    user_email: String(c.user_email || '').slice(0, 200), source: source };
}

async function call(cfg, method, path, body) {
  var ctl = new AbortController();
  var timer = setTimeout(function () { ctl.abort(); }, FETCH_TIMEOUT_MS);
  try {
    return await fetch(cfg.server_url + path, {
      method: method, signal: ctl.signal, cache: 'no-store', credentials: 'omit',
      headers: Object.assign({ Authorization: 'Bearer ' + cfg.key }, body ? { 'Content-Type': 'application/json' } : {}),
      body: body ? JSON.stringify(body) : undefined
    });
  } finally { clearTimeout(timer); }
}

async function setStatus(patch) {
  var st = (await chrome.storage.local.get('status')).status || {};
  await chrome.storage.local.set({ status: Object.assign(st, patch) });
}

/** Store the policy and tell open pages to ask for it again. */
async function savePolicy(policy) {
  await chrome.storage.local.set({ policy: policy });
  try {
    var tabs = await chrome.tabs.query({});
    tabs.forEach(function (t) {
      var sent = chrome.tabs.sendMessage(t.id, { type: 'policy-changed' });
      if (sent && sent.catch) sent.catch(function () {});     // a tab without our script
    });
  } catch (e) { /* no tabs API (tests) */ }
}

/** GET the policy and cache it. Not set up or policy off -> no policy (the pages do nothing). A refused key or an
 *  unreachable server keeps the last good policy, so protection does not lapse; the popup shows the error. */
async function refreshPolicy() {
  var cfg = await getConfig();
  if (!cfg) {
    await savePolicy(null);
    await setStatus({ state: 'not_configured', last_error: '' });
    await chrome.alarms.clear('policy');
    return;
  }
  var res;
  try {
    res = await call(cfg, 'GET', POLICY_PATH);
  } catch (e) {
    // network down: keep the last policy so protection does not lapse; try again at the next alarm
    await setStatus({ state: 'error', last_error: 'Cannot reach the CAIVA server' });
    await ensurePolicyAlarm(DEFAULT_REFRESH_MIN);
    return;
  }
  if (res.status === 401 || res.status === 403) {
    await setStatus({ state: 'error', last_error: 'Key refused: ask IT for a new key' });
    await ensurePolicyAlarm(DEFAULT_REFRESH_MIN);
    return;
  }
  if (!res.ok) {
    await setStatus({ state: 'error', last_error: 'Server answered ' + res.status });
    await ensurePolicyAlarm(DEFAULT_REFRESH_MIN);
    return;
  }
  var policy = CaivaPolicy.sanitize(await res.json().catch(function () { return null; }));
  if (!policy) {
    await setStatus({ state: 'error', last_error: 'The server answer was not a policy' });
    return;
  }
  await savePolicy(policy.enabled ? policy : null);
  await setStatus({ state: 'ok', last_error: '', last_sync: new Date().toISOString(), policy_version: policy.version,
    enabled: policy.enabled, sites: policy.sites.length, source: cfg.source });
  await ensurePolicyAlarm(policy.refresh_minutes);
}
async function ensurePolicyAlarm(minutes) {
  var a = await chrome.alarms.get('policy');
  if (!a || a.periodInMinutes !== minutes) chrome.alarms.create('policy', { periodInMinutes: minutes, delayInMinutes: minutes });
}

/** An event from a page: only known fields, kinds as counts. Text can never get in: nothing here takes a string
 *  from the page except the site's hostname and the fixed action / trigger words. */
function cleanEvent(e, sender) {
  if (!e || EVENT_ACTIONS.indexOf(e.action) < 0 || EVENT_TRIGGERS.indexOf(e.trigger) < 0) return null;
  var kinds = {};
  CaivaPolicy.KINDS.forEach(function (k) {
    var n = e.kinds && Number(e.kinds[k]);
    if (n > 0) kinds[k] = Math.min(1000, Math.floor(n));
  });
  var site = hostOf(sender);
  if (!site) return null;                          // one bad event must not cost the batch
  return { at: new Date().toISOString(), site: site.slice(0, 253), kinds: kinds, action: e.action, trigger: e.trigger };
}

function hostOf(sender) {
  var h = '';
  try { h = new URL(sender.tab ? sender.tab.url : sender.url).hostname; } catch (x) { h = ''; }
  return h.length <= 253 && HOST_RE.test(h) ? h.toLowerCase() : '';
}

function enqueue(ev) {
  return serial(async function () {
    var q = (await chrome.storage.local.get('queue')).queue || [];
    q.push(ev);
    if (q.length > QUEUE_CAP) q = q.slice(q.length - QUEUE_CAP);   // keep the newest
    await chrome.storage.local.set({ queue: q });
  });
}

/** Send queued events in batches of 100. On failure: exponential backoff (1, 2, 4 ... 60 minutes) by alarm. */
function flush() {
  return serial(async function () {
    var st = (await chrome.storage.local.get(['queue', 'backoff', 'sent']));
    var q = st.queue || [];
    if (!q.length) return;
    var cfg = await getConfig();
    if (!cfg) return;                                  // kept until the extension is set up again
    var stamp = { device: cfg.device_name || undefined, user: cfg.user_email || undefined, browser: BROWSER,
      ext_version: VERSION };
    while (q.length) {
      var batch = q.slice(0, BATCH).map(function (e) { return Object.assign({}, e, stamp); });
      var ok = false, status = 0, stored = 0;
      try {
        var res = await call(cfg, 'POST', EVENTS_PATH, { events: batch });
        status = res.status; ok = res.ok;
        // the server answers {stored, skipped}: it skips a bad event and keeps the rest
        if (ok) stored = Number((await res.json().catch(function () { return {}; })).stored);
        if (ok && !(stored >= 0)) stored = batch.length;
      } catch (e) { ok = false; }
      if (!ok && status >= 400 && status < 500 && status !== 401 && status !== 403 && status !== 429) {
        ok = true;                                     // the server refuses this batch for good: drop it, not loop
      }
      if (!ok) {
        var tries = (st.backoff || 0) + 1;
        var wait = Math.min(BACKOFF_MAX, BACKOFF_MIN * Math.pow(2, tries - 1));
        await chrome.storage.local.set({ queue: q, backoff: tries });
        chrome.alarms.create('flush', { delayInMinutes: wait });
        await setStatus({ last_send_error: new Date().toISOString() });
        return;
      }
      q = q.slice(batch.length);
      var sent = st.sent && st.sent.day === today() ? st.sent : { day: today(), n: 0 };
      sent.n += stored;
      st.sent = sent;
      await chrome.storage.local.set({ queue: q, backoff: 0, sent: sent });
    }
    chrome.alarms.clear('flush');
  });
}

chrome.runtime.onMessage.addListener(function (msg, sender, reply) {
  if (!msg || sender.id !== chrome.runtime.id) return false;
  if (msg.type === 'event') {
    var ev = cleanEvent(msg.event, sender);
    if (ev) enqueue(ev).then(flush);
    return false;
  }
  if (msg.type === 'policy') {
    // a page gets the policy only when it is on for that page's site (the key never leaves the worker)
    chrome.storage.local.get('policy').then(function (r) {
      reply(CaivaPolicy.activeOn(r.policy, hostOf(sender)) ? r.policy : null);
    }, function () { reply(null); });
    return true;
  }
  if (msg.type === 'refresh') {
    refreshPolicy().then(flush).then(function () { reply({ ok: true }); }, function (e) { reply({ ok: false, error: String(e) }); });
    return true;
  }
  if (msg.type === 'test') {
    testConnection(msg.config).then(reply);
    return true;
  }
  return false;
});

/** Options page "Test connection": GET the policy with the typed values (nothing is saved). */
async function testConnection(raw) {
  var cfg = raw && raw.server_url && raw.key ? clean(raw, 'test') : null;
  if (!cfg) return { ok: false, message: 'Enter an https:// server address and a key.' };
  try {
    var res = await call(cfg, 'GET', POLICY_PATH);
    if (res.status === 401 || res.status === 403) return { ok: false, message: 'Connected, but the key was refused.' };
    if (!res.ok) return { ok: false, message: 'The server answered ' + res.status + '.' };
    var p = CaivaPolicy.sanitize(await res.json());
    if (!p) return { ok: false, message: 'The server answer was not a policy.' };
    return { ok: true, message: 'Connected. Protection is ' + (p.enabled ? 'ON' : 'OFF') + ' on ' + p.sites.length +
      ' AI websites (policy ' + (p.version || '-') + ').' };
  } catch (e) {
    return { ok: false, message: 'Cannot reach the server (' + (e && e.name === 'AbortError' ? 'timed out' : 'network error') + ').' };
  }
}

chrome.alarms.onAlarm.addListener(function (a) {
  if (a.name === 'policy') refreshPolicy().then(flush);
  if (a.name === 'flush') flush();
});

chrome.storage.onChanged.addListener(function (changes, area) {
  if (area === 'managed' || (area === 'local' && changes.config)) refreshPolicy();
});

chrome.runtime.onStartup.addListener(function () { refreshPolicy().then(flush); });
chrome.runtime.onInstalled.addListener(function () { refreshPolicy().then(flush); });
