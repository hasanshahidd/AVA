'use strict';
var FIELDS = ['server_url', 'key', 'device_name', 'user_email'];
var $ = function (id) { return document.getElementById(id); };

function values() {
  var v = {};
  FIELDS.forEach(function (f) { v[f] = $(f).value.trim(); });
  return v;
}

function show(ok, text) {
  var r = $('result');
  r.hidden = false;
  r.className = 'note ' + (ok ? 'ok' : 'bad');
  r.textContent = text;
}

function valid(v) {
  if (!/^https:\/\//i.test(v.server_url) && !/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/i.test(v.server_url)) {
    show(false, 'The server address must start with https://');
    return false;
  }
  if (!/^cdp_[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(v.key)) {
    show(false, 'The key should look like cdp_<name>.<code> (copy it from CAIVA).');
    return false;
  }
  return true;
}

async function load() {
  var managed = {};
  try { managed = await chrome.storage.managed.get(null); } catch (e) { managed = {}; }
  if (managed.server_url && managed.key) {
    $('managed').hidden = false;
    FIELDS.forEach(function (f) { $(f).value = f === 'key' ? '********' : (managed[f] || ''); $(f).readOnly = true; });
    $('save').hidden = true;
    $('test').hidden = true;
    return;
  }
  var c = (await chrome.storage.local.get('config')).config || {};
  FIELDS.forEach(function (f) { $(f).value = c[f] || ''; });
}

$('form').addEventListener('submit', async function (e) {
  e.preventDefault();
  var v = values();
  if (!valid(v)) return;
  // the key is for the worker only: keep storage.local out of content scripts' reach (the worker sets this too)
  try { if (chrome.storage.local.setAccessLevel) await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' }); }
  catch (err) { /* this Chrome has no access levels for storage.local; content.js never reads it anyway */ }
  await chrome.storage.local.set({ config: v });
  show(true, 'Saved. The policy is being fetched now; the toolbar button shows the status.');
});

$('test').addEventListener('click', async function () {
  var v = values();
  if (!valid(v)) return;
  show(true, 'Testing...');
  var r = await chrome.runtime.sendMessage({ type: 'test', config: v });
  show(!!(r && r.ok), r ? r.message : 'No answer from the extension.');
});

load();
