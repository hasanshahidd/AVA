'use strict';
var $ = function (id) { return document.getElementById(id); };

function when(iso) {
  if (!iso) return 'never';
  var d = new Date(iso);
  return isNaN(d) ? '-' : d.toLocaleString();
}

function fact(name, value) {
  var dt = document.createElement('dt'), dd = document.createElement('dd');
  dt.textContent = name; dd.textContent = value;
  $('facts').append(dt, dd);
}

async function render() {
  var s = await chrome.storage.local.get(['status', 'policy', 'queue', 'sent']);
  var st = s.status || {}, today = new Date().toISOString().slice(0, 10);
  var dot = document.querySelector('.dot'), text;
  if (st.state === 'not_configured' || !st.state) { dot.className = 'dot'; text = 'Not set up'; }
  else if (st.state === 'error') { dot.className = 'dot err'; text = st.last_error || 'Cannot sync'; }
  else if (s.policy) { dot.className = 'dot on'; text = 'Connected - protection on'; }
  else { dot.className = 'dot off'; text = 'Connected - protection off'; }
  $('state-text').textContent = text;
  $('facts').textContent = '';
  if (st.state && st.state !== 'not_configured') {
    fact('Policy version', st.policy_version || '-');
    fact('AI websites', s.policy ? String(s.policy.sites.length) : '-');
    fact('Last sync', when(st.last_sync));
    fact('Events sent today', String(s.sent && s.sent.day === today ? s.sent.n : 0));
    fact('Waiting to send', String((s.queue || []).length));
    fact('Set by', st.source === 'managed' ? 'Organisation policy' : 'This PC');
  }
}

$('sync').addEventListener('click', async function () {
  $('sync').disabled = true;
  await chrome.runtime.sendMessage({ type: 'refresh' });
  $('sync').disabled = false;
  render();
});
$('setup').addEventListener('click', function () { chrome.runtime.openOptionsPage(); });
render();
