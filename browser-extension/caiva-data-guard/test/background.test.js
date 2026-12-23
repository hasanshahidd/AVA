'use strict';
// The service worker with a fake chrome.* and fetch: config order, policy cache, 401, queue, backoff, no text in events.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const DIR = path.join(__dirname, '..');
const POLICY = { version: '3', enabled: true, rules: { card: 'block' }, sites: ['chatgpt.com'], refresh_minutes: 30 };

function worker({ managed = {}, local = {}, answer }) {
  const store = { local: JSON.parse(JSON.stringify(local)), managed };
  const listeners = {}, alarms = {}, calls = [], access = [], tabMessages = [];
  const on = (name) => ({ addListener: (fn) => { listeners[name] = fn; } });
  const area = (name) => ({
    get: async (keys) => {
      const s = store[name];
      if (keys === null || keys === undefined) return { ...s };
      const out = {};
      [].concat(keys).forEach((k) => { if (k in s) out[k] = s[k]; });
      return out;
    },
    set: async (o) => { Object.assign(store[name], JSON.parse(JSON.stringify(o))); }
  });
  const chrome = {
    runtime: { id: 'me', getManifest: () => ({ version: '1.0.0' }), onMessage: on('message'), onStartup: on('startup'),
      onInstalled: on('installed') },
    storage: { local: { ...area('local'), setAccessLevel: async (o) => { access.push(o.accessLevel); } },
      managed: area('managed'), onChanged: on('changed') },
    tabs: { query: async () => [{ id: 1 }, { id: 2 }],
      sendMessage: (id, m) => { tabMessages.push([id, m.type]); return Promise.reject(new Error('no script')); } },
    alarms: { onAlarm: on('alarm'), get: async (n) => alarms[n], clear: async (n) => { delete alarms[n]; },
      create: (n, o) => { alarms[n] = { name: n, ...o }; } }
  };
  const fetch = async (url, init) => {
    calls.push({ url, init });
    const a = answer(url, init);
    if (a instanceof Error) throw a;
    return { ok: a.status >= 200 && a.status < 300, status: a.status, json: async () => a.body };
  };
  const ctx = vm.createContext({ chrome, fetch, navigator: { userAgent: 'Mozilla/5.0 Chrome/131 Edg/131' }, console,
    setTimeout, clearTimeout, AbortController, URL, Date, Math, JSON, Promise, Object, Array, String, Number });
  ctx.importScripts = (f) => vm.runInContext(fs.readFileSync(path.join(DIR, f), 'utf8'), ctx);
  ctx.globalThis = ctx;
  vm.runInContext(fs.readFileSync(path.join(DIR, 'background.js'), 'utf8'), ctx);
  const send = (msg, sender = { id: 'me', tab: { url: 'https://chatgpt.com/c/1' } }) =>
    new Promise((resolve) => { if (!listeners.message(msg, sender, resolve)) setTimeout(resolve, 20); });
  return { store, alarms, calls, listeners, send, access, tabMessages };
}

const settle = () => new Promise((r) => setTimeout(r, 30));

test('not set up: no policy, no calls', async () => {
  const w = worker({ answer: () => ({ status: 200, body: POLICY }) });
  await w.send({ type: 'refresh' });
  assert.equal(w.store.local.policy, null);
  assert.equal(w.store.local.status.state, 'not_configured');
  assert.equal(w.calls.length, 0);
});

test('managed config wins over local; policy cached with the bearer key; alarm at refresh_minutes', async () => {
  const w = worker({
    managed: { server_url: 'https://caiva.example/api/', key: 'cdp_bank.MANAGED' },
    local: { config: { server_url: 'https://other.example', key: 'cdp_x.LOCAL' } },
    answer: () => ({ status: 200, body: POLICY })
  });
  await w.send({ type: 'refresh' });
  assert.equal(w.calls[0].url, 'https://caiva.example/api/data-protection/browser/policy');
  assert.equal(w.calls[0].init.headers.Authorization, 'Bearer cdp_bank.MANAGED');
  assert.equal(w.store.local.policy.rules.card, 'block');
  assert.equal(w.store.local.status.source, 'managed');
  assert.equal(w.alarms.policy.periodInMinutes, 30);
});

test('policy off is not cached; a refused key and a network error keep the last good policy', async () => {
  let reply = { status: 200, body: { ...POLICY, enabled: false } };
  const w = worker({ local: { config: { server_url: 'https://c.example', key: 'cdp_b.K' }, policy: POLICY },
    answer: () => reply });
  await w.send({ type: 'refresh' });
  assert.equal(w.store.local.policy, null);
  reply = { status: 200, body: POLICY };
  await w.send({ type: 'refresh' });
  assert.equal(w.store.local.policy.version, '3');
  reply = new Error('offline');
  await w.send({ type: 'refresh' });
  assert.equal(w.store.local.policy.version, '3');             // protection does not lapse offline
  assert.equal(w.store.local.status.state, 'error');
  reply = { status: 401, body: {} };
  await w.send({ type: 'refresh' });
  assert.equal(w.store.local.policy.version, '3');             // the last rules keep protecting
  assert.equal(w.store.local.status.last_error, 'Key refused: ask IT for a new key');
});

test('the key is locked to trusted contexts; pages hear about a new policy', async () => {
  const w = worker({ local: { config: { server_url: 'https://c.example', key: 'cdp_b.K' } },
    answer: () => ({ status: 200, body: POLICY }) });
  await w.send({ type: 'refresh' });
  assert.deepEqual(w.access, ['TRUSTED_CONTEXTS']);
  assert.deepEqual(w.tabMessages, [[1, 'policy-changed'], [2, 'policy-changed']]);
});

test('a page gets the policy only for a site the policy is on for (skip_sites first), never the config', async () => {
  const w = worker({ local: { config: { server_url: 'https://c.example', key: 'cdp_b.SECRET' } },
    answer: () => ({ status: 200, body: { ...POLICY, sites: ['openai.com'], skip_sites: ['platform.openai.com'] } }) });
  await w.send({ type: 'refresh' });
  const ask = (url) => w.send({ type: 'policy' }, { id: 'me', tab: { url } });
  const got = await ask('https://chat.openai.com/');
  assert.equal(got.rules.card, 'block');
  assert.ok(!JSON.stringify(got).includes('SECRET'));
  assert.equal(await ask('https://platform.openai.com/x'), null);
  assert.equal(await ask('https://eu.platform.openai.com/x'), null);
  assert.equal(await ask('https://mail.bank.pk/'), null);
});

test('plain http to a remote server is refused (TLS only)', async () => {
  const w = worker({ local: { config: { server_url: 'http://caiva.example', key: 'cdp_b.K' } },
    answer: () => ({ status: 200, body: POLICY }) });
  await w.send({ type: 'refresh' });
  assert.equal(w.calls.length, 0);
  assert.equal(w.store.local.status.state, 'not_configured');
});

test('events: only kinds, counts, site, action, trigger; text fields never leave', async () => {
  const w = worker({ local: { config: { server_url: 'https://c.example', key: 'cdp_b.K', device_name: 'PC-7' } },
    answer: () => ({ status: 200, body: {} }) });
  await w.send({ type: 'event', event: { kinds: { card: 2, bogus: 1 }, action: 'blocked', trigger: 'send',
    text: '4111111111111111', value: 'x', content: 'y' } });
  await w.send({ type: 'event', event: { kinds: { card: 1 }, action: 'evil', trigger: 'send' } });   // dropped
  await w.send({ type: 'event', event: { kinds: { card: 1 }, action: 'masked', trigger: 'paste' } }, { id: 'other' });
  await settle();
  const posts = w.calls.filter((c) => c.init.method === 'POST');
  assert.equal(posts.length, 1);
  const body = JSON.parse(posts[0].init.body);
  assert.equal(body.events.length, 1);
  const ev = body.events[0];
  assert.deepEqual(Object.keys(ev).sort(), ['action', 'at', 'browser', 'device', 'ext_version', 'kinds', 'site', 'trigger']);
  assert.deepEqual(ev.kinds, { card: 2 });
  assert.equal(ev.site, 'chatgpt.com');
  assert.equal(ev.browser, 'Edge');
  assert.ok(!posts[0].init.body.includes('4111'));
  assert.equal(w.store.local.queue.length, 0);
  assert.equal(w.store.local.sent.n, 1);
});

test('events: a bad host is skipped before queuing; IPs, localhost and intranet names are kept', async () => {
  const w = worker({ local: { config: { server_url: 'https://c.example', key: 'cdp_b.K' } },
    answer: () => ({ status: 200, body: { stored: 4, skipped: 0 } }) });
  const ev = { kinds: { card: 1 }, action: 'blocked', trigger: 'send' };
  for (const url of ['https://10.0.0.5/chat', 'http://localhost:3000/', 'http://intranet/ai', 'https://[::1]/',
    'file:///C:/x.html', 'about:blank', 'https://bad_host.example/']) {
    await w.send({ type: 'event', event: ev }, { id: 'me', tab: { url } });
  }
  await w.send({ type: 'event', event: { kinds: {}, action: 'warned', trigger: 'paste' } }, { id: 'me', tab: { url: 'https://chatgpt.com/' } });
  await settle();
  const sites = w.calls.filter((c) => c.init.method === 'POST').flatMap((c) => JSON.parse(c.init.body).events.map((e) => e.site));
  assert.deepEqual(sites, ['10.0.0.5', 'localhost', 'intranet', '[::1]', 'chatgpt.com']);   // too-large: no kinds
  const posts = w.calls.filter((c) => c.init.method === 'POST').length;
  assert.equal(w.store.local.sent.n, 4 * posts);                   // counted from the server's "stored"
});

test('send failure: queue kept, backoff doubles, capped at 500', async () => {
  let status = 503;
  const w = worker({ local: { config: { server_url: 'https://c.example', key: 'cdp_b.K' } }, answer: () => ({ status, body: {} }) });
  await w.send({ type: 'event', event: { kinds: { cnic: 1 }, action: 'warned', trigger: 'paste' } });
  await settle();
  assert.equal(w.store.local.queue.length, 1);
  assert.equal(w.alarms.flush.delayInMinutes, 1);
  w.listeners.alarm({ name: 'flush' });
  await settle();
  assert.equal(w.alarms.flush.delayInMinutes, 2);
  w.store.local.queue = Array.from({ length: 499 }, () => ({ kinds: { card: 1 }, action: 'blocked', trigger: 'send' }));
  await w.send({ type: 'event', event: { kinds: { card: 1 }, action: 'blocked', trigger: 'send' } });
  await w.send({ type: 'event', event: { kinds: { card: 1 }, action: 'blocked', trigger: 'send' } });
  await settle();
  assert.equal(w.store.local.queue.length, 500);
  status = 200;
  w.listeners.alarm({ name: 'flush' });
  await settle();
  assert.equal(w.store.local.queue.length, 0);                    // 5 batches of 100
  assert.equal(w.calls.filter((c) => c.init.method === 'POST').length >= 5, true);
  assert.equal(w.store.local.backoff, 0);
});

test('test connection reports the policy state without saving anything', async () => {
  const w = worker({ answer: () => ({ status: 200, body: POLICY }) });
  const r = await w.send({ type: 'test', config: { server_url: 'https://c.example', key: 'cdp_b.K' } });
  assert.equal(r.ok, true);
  assert.match(r.message, /ON on 1 AI websites/);
  assert.equal(w.store.local.config, undefined);
  const bad = worker({ answer: () => ({ status: 401, body: {} }) });
  assert.equal((await bad.send({ type: 'test', config: { server_url: 'https://c.example', key: 'cdp_b.K' } })).ok, false);
});
