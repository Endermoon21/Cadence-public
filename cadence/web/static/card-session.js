// "Sync to card" on the Player and Activity pages. The panel itself (templates/_card_session.html) is plain HTML that
// htmx refreshes; this file only makes the button work: it posts to /player/sync, shows the server's answer under the
// button, and asks for a fresh panel at once. Without JavaScript the panel still shows the state, read-only.
(function () {
  var note = null, noteAt = 0;  // the last answer, kept for a few seconds across the panel's refreshes
  function reveal() { [].slice.call(document.querySelectorAll('[data-card-sync]')).forEach(function (b) { b.hidden = false; }); }
  function paint() {
    var m = document.querySelector('[data-card-msg]'); if (!m) return;
    var on = note && Date.now() - noteAt < 15000;
    m.textContent = on ? note : ''; m.hidden = !on;
  }
  function refresh() {
    var p = document.getElementById('card-session');
    if (p && window.htmx) window.htmx.ajax('GET', p.getAttribute('hx-get'), { target: '#card-session', swap: 'outerHTML' });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-card-sync]'); if (!b || b.disabled) return;
    b.disabled = true; note = null; paint();
    fetch('/player/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return [r, j]; }); })
      .then(function (x) { note = x[0].ok ? null : ((x[1] && (x[1].error || x[1].message)) || 'That did not start.'); })
      .catch(function () { note = 'Could not reach Cadence. Nothing was started.'; })
      .then(function () { noteAt = Date.now(); b.disabled = false; paint(); refresh(); });
  });
  // The panel is replaced every few seconds. A refresh that does not change the state must not pull the button out from under
  // a press or take away keyboard focus, so while the pointer is down on the panel or focus is inside it that refresh waits
  // for the next one (a state change, like the button going away, is always shown).
  document.addEventListener('htmx:beforeSwap', function (e) {
    var t = e.detail && e.detail.target; if (!t || t.id !== 'card-session') return;
    var cur = t.querySelector('[data-card-state]'), next = /data-card-state="([a-z]+)"/.exec(e.detail.serverResponse || '');
    var same = (cur ? cur.getAttribute('data-card-state') : '') === (next ? next[1] : '');
    var held = t.querySelector(':active') || (document.activeElement && document.activeElement !== document.body && t.contains(document.activeElement));
    if (same && held) e.detail.shouldSwap = false;
  });
  document.addEventListener('htmx:afterSwap', function () { reveal(); paint(); });
  reveal();
})();
