/* CAIVA Data Guard - content script. Does nothing at all unless the policy is on and lists this site.
 * The policy comes from the service worker by message (only for this site); this script never reads storage, so it
 * never sees the key.
 * On an AI site it listens in the capture phase (before the page) for paste, drop of text and send
 * (Enter without Shift / IME, a form submit, a click on a send button), scans the text with CaivaDetect and, per
 * policy, lets it through, warns or blocks. It never sends anything by itself: "Mask" on a send rewrites the box and
 * the person presses Send again. Events carry kinds, counts, action and trigger only.
 */
(function () {
  'use strict';
  if (window.top !== window || window.__caivaDataGuard) return;
  window.__caivaDataGuard = true;

  var D = globalThis.CaivaDetect, P = globalThis.CaivaPolicy, UI = globalThis.CaivaDialog;
  var policy = null, installed = false;
  var lastComposer = null;     // the editor that last had the focus (send buttons sit outside it)
  var approved = null;         // "Send anyway": exactly this text in this editor goes through, once, within 30 s
  var APPROVAL_MS = 30000, REPLAY_CHECK_MS = 500;
  var SELECT_SETTLE_MS = 30;   // rich editors read a new DOM selection on the (async) selectionchange event
  var NEAR_LEVELS = 8;         // how far up from a send button its composer may sit
  var EDITOR_SELECTOR = 'textarea, [contenteditable="true"], [contenteditable=""], [contenteditable="plaintext-only"]';
  var NOT_SEND = /attach|upload|file|voice|mic|dictat|record|stop|cancel|search|tool|model|menu|more|option|setting|image|photo|camera|copy|edit|share|like|regenerat|retry|new chat|sidebar|close|plus|add|think|reason|canvas|emoji/i;
  var SEND = /send|submit|ارسال|بھیج/i;

  function load() {
    try {
      var asked = chrome.runtime.sendMessage({ type: 'policy' });
      if (asked && asked.then) asked.then(apply, function () {});
    } catch (e) { /* extension reloaded under this page */ }
  }
  try {
    chrome.runtime.onMessage.addListener(function (msg, sender) {
      if (sender.id === chrome.runtime.id && msg && msg.type === 'policy-changed') load();
      return false;
    });
  } catch (e) { return; }
  load();

  function apply(p) {
    policy = P.activeOn(p, location.hostname) ? p : null;
    if (policy && !installed) install();
  }

  function install() {
    installed = true;
    window.addEventListener('paste', onPaste, true);
    window.addEventListener('drop', onDrop, true);
    window.addEventListener('keydown', onKeydown, true);
    window.addEventListener('submit', onSubmit, true);
    window.addEventListener('click', onClick, true);
    window.addEventListener('focusin', function (e) {
      var c = editableOf(origin(e));
      if (c) lastComposer = c;
    }, true);
  }

  // ---------- DOM helpers (open shadow roots included) ----------
  function origin(e) { return (e.composedPath && e.composedPath()[0]) || e.target; }
  function parentOf(n) { return n.parentNode && n.parentNode.nodeType === 11 ? n.parentNode.host : n.parentNode; }

  /** {el, kind: "field"|"rich"} for a textarea / text input / contenteditable editing host at or above node. */
  function editableOf(node) {
    for (var n = node; n; n = parentOf(n)) {
      if (n.nodeType !== 1) continue;
      if (n.tagName === 'TEXTAREA' || (n.tagName === 'INPUT' && /^(text|search)$/i.test(n.type))) return { el: n, kind: 'field' };
      if (n.isContentEditable) {
        var host = n;
        for (var p = parentOf(n); p && p.nodeType === 1 && p.isContentEditable; p = parentOf(p)) host = p;
        return { el: host, kind: 'rich' };
      }
    }
    return null;
  }

  function textOf(c) { return c.kind === 'field' ? c.el.value : c.el.innerText; }

  function rootSelection(c) {
    var r = c.el.getRootNode();
    return (r.getSelection && r !== document ? r.getSelection() : null) || window.getSelection();
  }

  function saveCaret(c) {
    if (c.kind === 'field') return { s: c.el.selectionStart, e: c.el.selectionEnd };
    var sel = rootSelection(c);
    return sel && sel.rangeCount ? { range: sel.getRangeAt(0).cloneRange() } : null;
  }

  function restoreCaret(c, caret) {
    c.el.focus();
    if (!caret) return;
    try {
      if (c.kind === 'field') c.el.setSelectionRange(caret.s, caret.e);
      else { var sel = rootSelection(c); sel.removeAllRanges(); sel.addRange(caret.range); }
    } catch (e) { /* the editor re-rendered: insert where its caret is now */ }
  }

  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  /** Insert text at the caret the way the editor expects. A rich editor (ProseMirror) gets a paste event so new
   *  lines become paragraphs as in a real paste; then execCommand (keeps undo); last, setRangeText for a field. */
  function insertText(c, text) {
    c.el.focus();
    if (c.kind === 'rich') {
      try {
        var dt = new DataTransfer();
        dt.setData('text/plain', text);
        var ev = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true, composed: true });
        var before = textOf(c);
        c.el.dispatchEvent(ev);                // untrusted: our own listener lets it pass
        if (ev.defaultPrevented || textOf(c) !== before) return;   // the editor took it: insert exactly once
      } catch (e) { /* fall through */ }
    }
    if (document.execCommand('insertText', false, text)) return;
    if (c.kind === 'field') {
      c.el.setRangeText(text, c.el.selectionStart, c.el.selectionEnd, 'end');
      c.el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
    }
  }

  async function replaceAll(c, text) {
    c.el.focus();
    if (c.kind === 'field') c.el.select();
    else rootSelection(c).selectAllChildren(c.el);
    await wait(SELECT_SETTLE_MS);
    insertText(c, text);
  }

  // ---------- decisions ----------
  function check(text) {
    var scan = D.scanText(text);
    var d = scan.tooLarge ? P.decideTooLarge(policy) : P.decide(policy, scan.hits);
    if (scan.tooLarge) d.size = (text.length / 1e6).toFixed(1) + ' MB';
    return d.action === 'allow' ? null : d;
  }

  function stop(e) { e.preventDefault(); e.stopImmediatePropagation(); }

  function ask(d, trigger) {
    return UI.open({ action: d.action, summary: P.describe(d.kinds, D.NAMES), trigger: trigger, message: policy.message,
      canMask: d.mask, canSendAnyway: d.sendAnyway, tag: d.hits.length ? D.TAGS[d.hits[0].kind] : '',
      tooLarge: !!d.tooLarge, size: d.size });
  }

  function report(d, choice, trigger) {
    var action = choice === 'mask' ? 'masked' : choice === 'anyway' ? 'sent_anyway'
      : d.action === 'block' ? 'blocked' : 'warned';
    try {
      var sent = chrome.runtime.sendMessage({ type: 'event', event: { kinds: d.kinds, action: action, trigger: trigger } });
      if (sent && sent.catch) sent.catch(function () {});
    } catch (e) { /* extension reloaded: nothing to report to */ }
  }

  // ---------- paste and drop ----------
  function onIncoming(e, c, text, trigger) {
    var d = check(text);
    if (!d) return;
    stop(e);
    if (UI.isOpen()) return;
    var caret = saveCaret(c);
    ask(d, trigger).then(function (choice) {
      restoreCaret(c, caret);
      if (choice === 'mask') insertText(c, D.mask(text, d.hits));
      else if (choice === 'anyway') insertText(c, text);
      report(d, choice, trigger);
    });
  }

  function onPaste(e) {
    if (!policy || !e.isTrusted) return;
    var c = editableOf(origin(e));
    var text = c && e.clipboardData ? e.clipboardData.getData('text/plain') : '';
    if (text) onIncoming(e, c, text, 'paste');
  }

  function onDrop(e) {
    if (!policy || !e.isTrusted) return;
    var c = editableOf(origin(e));
    // shortcut: a dropped file is not read (only text); file uploads are not scanned
    var text = c && e.dataTransfer ? e.dataTransfer.getData('text/plain') : '';
    if (text) onIncoming(e, c, text, 'drop');
  }

  // ---------- send ----------
  function onSend(e, c, replay) {
    var text = c ? textOf(c) : '';
    if (!text) return;
    if (approved && approved.el === c.el && approved.text === text && Date.now() < approved.until) {
      approved = null;                         // one send per "Send anyway"
      return;
    }
    approved = null;
    var d = check(text);
    if (!d) return;
    stop(e);
    if (UI.isOpen()) return;
    ask(d, 'send').then(function (choice) {
      if (choice === 'mask') replaceAll(c, D.mask(text, d.hits));
      else if (choice === 'anyway') {
        approved = { el: c.el, text: text, until: Date.now() + APPROVAL_MS };
        c.el.focus();
        replay();
        // the replay sent it (the box changed): the approval is used up
        setTimeout(function () { if (approved && textOf(c) !== text) approved = null; }, REPLAY_CHECK_MS);
      }
      else c.el.focus();
      report(d, choice, 'send');
    });
  }

  function onKeydown(e) {
    if (!policy || !e.isTrusted || e.key !== 'Enter' || e.shiftKey || e.altKey || e.isComposing || e.keyCode === 229) return;
    var target = origin(e), c = editableOf(target);
    if (!c) return;
    onSend(e, c, function () {
      // the person chose to send: repeat their Enter (a site that ignores it gets the next real Enter, approved)
      target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13,
        ctrlKey: e.ctrlKey, metaKey: e.metaKey, bubbles: true, cancelable: true, composed: true }));
    });
  }

  function onSubmit(e) {
    if (!policy || !e.isTrusted) return;
    var form = origin(e);
    if (!form || form.tagName !== 'FORM') return;
    var c = lastComposer && form.contains(lastComposer.el) ? lastComposer : editableOf(form.querySelector(EDITOR_SELECTOR));
    if (c) onSend(e, c, function () { form.requestSubmit(); });
  }

  function onClick(e) {
    if (!policy || !e.isTrusted || e.button !== 0) return;
    var btn = buttonOf(e.composedPath());
    var near = btn && composerNear(btn);
    if (near && isSendButton(btn, near.box)) onSend(e, near.c, function () { btn.click(); });
  }

  function buttonOf(path) {
    for (var i = 0; i < path.length && i < 8; i++) {
      var n = path[i];
      if (n.nodeType === 1 && n.matches('button, [role="button"], input[type="submit"]')) return n;
    }
    return null;
  }

  function usable(b) { return !b.disabled && b.getAttribute('aria-disabled') !== 'true'; }

  /** A send-like signal is needed: a send / submit label, a submit button of a form, or the last usable button of
   *  the box that holds the composer (its toolbar). Other buttons near the composer are left alone: the Enter check
   *  and the form submit still cover a send from them. */
  function isSendButton(btn, box) {
    if (!usable(btn)) return false;
    var label = [btn.getAttribute('aria-label'), btn.getAttribute('title'), btn.getAttribute('data-testid'), btn.id,
      (btn.textContent || '').slice(0, 40)].join(' ').trim();
    if (NOT_SEND.test(label)) return false;
    if (SEND.test(label) || (btn.getAttribute('type') === 'submit' && btn.form)) return true;
    var buttons = Array.prototype.filter.call(box.querySelectorAll('button, [role="button"], input[type="submit"]'), usable);
    return buttons[buttons.length - 1] === btn;
  }

  /** {c, box}: the composer a button belongs to (the one that last had the focus, or the first editor near the
   *  button) and the closest box that holds both. */
  function composerNear(btn) {
    var node = btn;
    for (var i = 0; i < NEAR_LEVELS; i++) {
      node = parentOf(node);
      if (!node || node.nodeType !== 1) return null;
      if (lastComposer && lastComposer.el.isConnected && node.contains(lastComposer.el)) return { c: lastComposer, box: node };
      var ed = node.querySelector(EDITOR_SELECTOR);
      if (ed) return { c: editableOf(ed), box: node };
    }
    return null;
  }
})();
