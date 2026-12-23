/* CAIVA Data Guard - the warn / block dialog. A closed shadow root (the page cannot read or restyle it), a modal
 * with a focus trap, Esc = cancel, Enter = the focused (first: the primary) button. Shows kinds and counts, never a value.
 * CaivaDialog.open(opts) -> Promise<"mask" | "anyway" | "cancel">
 */
(function (root) {
  'use strict';

  var CSS = [
    ':host{all:initial}',
    '.scrim{position:fixed;inset:0;z-index:2147483647;background:rgba(11,31,58,.55);display:flex;align-items:center;',
    'justify-content:center;font:14px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,Arial,sans-serif;color:#0B1F3A}',
    '.box{width:min(460px,calc(100vw - 32px));background:#fff;border-radius:12px;box-shadow:0 20px 50px rgba(11,31,58,.35);',
    'overflow:hidden;animation:in .14s ease-out}',
    '@keyframes in{from{transform:translateY(6px);opacity:0}to{transform:none;opacity:1}}',
    '@media (prefers-reduced-motion:reduce){.box{animation:none}}',
    '.head{display:flex;gap:12px;align-items:center;padding:16px 20px;background:#0B1F3A;color:#fff}',
    '.icon{flex:none;width:32px;height:32px;border-radius:50%;display:flex;align-items:center;justify-content:center;',
    'font-weight:700;font-size:18px;color:#fff}',
    '.block .icon{background:#D92D20}.warn .icon{background:#F79009}',
    'h2{margin:0;font-size:16px;font-weight:600;letter-spacing:.1px}',
    '.body{padding:16px 20px 4px}',
    'p{margin:0 0 12px}',
    '.org{margin:0 0 12px;padding:10px 12px;border-left:3px solid #2F6FED;background:#F3F6FD;border-radius:4px;',
    'white-space:pre-wrap;word-break:break-word}',
    '.hint{color:#475467;font-size:13px}',
    '.actions{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;padding:8px 20px 16px}',
    'button{font:inherit;font-weight:600;border-radius:8px;padding:8px 14px;cursor:pointer;border:1px solid #D0D5DD;',
    'background:#fff;color:#0B1F3A}',
    'button:hover{background:#F2F4F7}',
    'button.primary{background:#2F6FED;border-color:#2F6FED;color:#fff}',
    'button.primary:hover{background:#1F5AD1}',
    'button.risk{color:#B42318;border-color:#FDA29B}',
    'button:focus-visible{outline:3px solid #84ADFF;outline-offset:2px}',
    '.foot{padding:8px 20px;border-top:1px solid #EAECF0;color:#667085;font-size:12px}'
  ].join('');

  var openNow = null;

  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text) e.textContent = text;
    return e;
  }

  /**
   * opts: {action: "block"|"warn", summary: "1 card number and 1 CNIC", trigger: "paste"|"send"|"drop",
   *        message: org message, canMask: bool, canSendAnyway: bool, tag: "CNIC" (an example tag),
   *        tooLarge: bool, size: "1.4 MB" (a text too large to check)}
   */
  function open(opts) {
    sweep();
    if (openNow) return openNow.promise;
    var isPaste = opts.trigger !== 'send';
    var blocked = opts.action === 'block';
    var verb = isPaste ? 'paste' : 'send';

    var host = el('caiva-data-guard', {});
    host.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483647';
    var shadow = host.attachShadow({ mode: 'closed' });
    var style = el('style', {}); style.textContent = CSS; shadow.appendChild(style);

    var scrim = el('div', { class: 'scrim ' + (blocked ? 'block' : 'warn') });
    var box = el('div', { class: 'box', role: blocked ? 'alertdialog' : 'dialog', 'aria-modal': 'true',
      'aria-labelledby': 'cdg-title', 'aria-describedby': 'cdg-text' });
    var head = el('div', { class: 'head' });
    head.appendChild(el('div', { class: 'icon', 'aria-hidden': 'true' }, '!'));
    head.appendChild(el('h2', { id: 'cdg-title' }, opts.tooLarge ? 'Too large to check'
      : blocked ? 'Sensitive data blocked' : 'Check before you ' + verb));
    var body = el('div', { class: 'body' });
    var subject = !isPaste ? 'This message' : 'The text you are ' + (opts.trigger === 'drop' ? 'dropping' : 'pasting');
    body.appendChild(el('p', { id: 'cdg-text' }, opts.tooLarge
      ? subject + ' is too large to check (' + opts.size + '). ' + (blocked
        ? 'Your organisation blocks sending text it cannot check to AI websites.'
        : 'Make sure it holds no card numbers, CNICs, account numbers or passwords.')
      : subject + ' has ' + opts.summary + '. ' + (blocked
        ? 'Your organisation blocks sending these to AI websites.'
        : 'Your organisation asks you not to send these to AI websites.')));
    if (opts.message) body.appendChild(el('p', { class: 'org' }, opts.message));
    if (opts.canMask) {
      var tag = '<' + (opts.tag || 'CARD') + '>';
      body.appendChild(el('p', { class: 'hint' }, isPaste
        ? '"Mask and paste" pastes the text with each value replaced by a tag such as ' + tag + '.'
        : '"Mask" replaces each value in the box with a tag such as ' + tag + '. Check it, then press Send again.'));
    }

    var actions = el('div', { class: 'actions' });
    var buttons = [];
    function add(label, value, cls) {
      var b = el('button', { type: 'button', class: cls || '' }, label);
      b.addEventListener('click', function () { close(value); });
      buttons.push(b);
    }
    if (opts.canMask) add(isPaste ? 'Mask and paste' : 'Mask', 'mask', 'primary');
    if (!blocked && opts.canSendAnyway) add(isPaste ? 'Paste anyway' : 'Send anyway', 'anyway', 'risk');
    add(opts.canMask || (!blocked && opts.canSendAnyway) ? 'Cancel' : 'OK', 'cancel', opts.canMask ? '' : 'primary');
    // shown (and tabbed) Cancel, Send anyway, Mask: the primary on the right; it gets the focus
    buttons.reverse().forEach(function (b) { actions.appendChild(b); });
    var primary = buttons.filter(function (b) { return b.className === 'primary'; })[0];

    box.appendChild(head); box.appendChild(body); box.appendChild(actions);
    box.appendChild(el('div', { class: 'foot' }, 'CAIVA Data Guard. What you typed stays on this PC; only the kinds found are reported.'));
    scrim.appendChild(box);
    shadow.appendChild(scrim);

    var resolve;
    var promise = new Promise(function (r) { resolve = r; });

    function onKey(e) {
      e.stopPropagation();            // the page's own shortcuts must not see keys meant for the dialog
      if (e.type !== 'keydown') return;
      var i = buttons.indexOf(shadow.activeElement);
      if (e.key === 'Escape') { e.preventDefault(); close('cancel'); return; }
      if (e.key === 'Tab') {
        e.preventDefault();
        var next = i < 0 ? 0 : (i + (e.shiftKey ? buttons.length - 1 : 1)) % buttons.length;
        buttons[next].focus();
        return;
      }
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        if (!e.repeat) (buttons[i] || primary).click();   // a held Enter (the one that sent) never answers
      }
    }
    ['keydown', 'keyup', 'keypress'].forEach(function (t) { host.addEventListener(t, onKey); });
    scrim.addEventListener('mousedown', function (e) { if (e.target === scrim) e.preventDefault(); });

    // a page that moves the focus back to its composer would get the keys meant for the dialog
    function keepFocus(e) { if (e.target !== host) primary.focus(); }
    document.addEventListener('focusin', keepFocus, true);

    // a page that re-renders and drops our element must not leave a dialog nobody can see blocking every send
    var watch = new MutationObserver(function () { if (!host.isConnected) close('cancel'); });

    function close(value) {
      if (!openNow) return;
      openNow = null;
      watch.disconnect();
      document.removeEventListener('focusin', keepFocus, true);
      host.remove();
      resolve(value);
    }

    openNow = { promise: promise, host: host, close: close };
    document.documentElement.appendChild(host);
    watch.observe(document.documentElement, { childList: true });
    setTimeout(function () { if (openNow) primary.focus(); }, 0);
    return promise;
  }

  function sweep() { if (openNow && !openNow.host.isConnected) openNow.close('cancel'); }

  root.CaivaDialog = { open: open, isOpen: function () { sweep(); return !!openNow; } };
})(globalThis);
