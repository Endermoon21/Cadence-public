// Cadence UX layer: command palette, keyboard shortcuts, remembered "Later" cards, copy buttons, release filters,
// pond preferences (sound, quiet pond) and a couple of easter eggs. Progressive enhancement: pages work without it.
(function () {
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return [].slice.call((r || document).querySelectorAll(s)); };
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) {} return null; }
  function toast(msg, withUndo) {
    var t = document.createElement('div');
    t.className = 'toast notch'; t.setAttribute('role', 'status'); t.textContent = msg;
    document.body.appendChild(t); setTimeout(function () { t.remove(); }, 2700);
    return t;
  }

  // ---- preferences: sound (off by default) and quiet pond ----------------------------------------------------
  var audio = null;
  function soundOn() { return store('cadence.sound') === '1'; }
  window.CadenceUX = {
    // A soft synthesized "plip": a short sine glide with a quick envelope. Only plays when sound is switched on.
    plip: function (kind) {
      if (!soundOn()) return;
      try {
        audio = audio || new (window.AudioContext || window.webkitAudioContext)();
        var o = audio.createOscillator(), g = audio.createGain(), t = audio.currentTime;
        var f = { drop: [620, 260], eat: [300, 640], bolt: [200, 120] }[kind] || [440, 220];
        o.type = 'sine'; o.frequency.setValueAtTime(f[0], t); o.frequency.exponentialRampToValueAtTime(f[1], t + 0.12);
        g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.12, t + 0.015); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
        o.connect(g); g.connect(audio.destination); o.start(t); o.stop(t + 0.18);
      } catch (e) {}
    }
  };
  function syncPrefs() {
    $$('[data-pref]').forEach(function (b) {
      var on = store('cadence.' + b.dataset.pref) === '1', name = b.dataset.pref === 'sound' ? 'Sound' : 'Quiet pond';
      b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.textContent = name + ': ' + (on ? 'on' : 'off');
    });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-pref]'); if (!b) return;
    var k = 'cadence.' + b.dataset.pref, on = store(k) !== '1';
    store(k, on ? '1' : '0'); syncPrefs();
    if (b.dataset.pref === 'sound' && on) window.CadenceUX.plip('drop');
    if (b.dataset.pref === 'quiet') location.reload(); // the pond engine reads this once at load
  });
  // Pond light: follow the clock, or pin dawn, day, dusk or night.
  var LIGHTS = ['auto', 'dawn', 'day', 'dusk', 'night'];
  function syncLight() { $$('[data-cycle="light"]').forEach(function (b) { var v = store('cadence.light') || 'auto'; b.textContent = 'Light: ' + v; }); }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-cycle="light"]'); if (!b) return;
    var cur = store('cadence.light') || 'auto', next = LIGHTS[(LIGHTS.indexOf(cur) + 1) % LIGHTS.length];
    store('cadence.light', next); syncLight();
  });
  syncLight();
  syncPrefs();

  // ---- greeting by the viewer's clock --------------------------------------------------------------------------
  $$('[data-greet]').forEach(function (el) {
    var h = new Date().getHours();
    el.textContent = h < 5 ? 'Still up' : h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  });

  // ---- command palette ------------------------------------------------------------------------------------------
  var pal = $('#palette'), help = $('#help'), q = $('#pal-q'), list = $('#pal-list');
  var pages = [['Inbox', '/', 'page'], ['Library', '/library', 'page'], ['Add', '/add', 'page'], ['Activity', '/activity', 'page'],
               ['Player (FiiO card)', '/player', 'page'], ['Held as lossy', '/lossy', 'page'], ['New releases', '/new', 'page'], ['Diagnostics', '/diagnostics', 'page'], ['Command shelf', '#shelf', 'action'], ['Cast a net: random artist with something missing', '/surprise', 'action']];
  var artists = null, items = [], sel = 0;
  function loadArtists(cb) {
    if (artists) return cb();
    var url = ($('meta[name="artists-url"]') || {}).content || '/api/artists';
    fetch(url).then(function (r) { return r.json(); }).then(function (j) { artists = j; cb(); }).catch(function () { artists = []; cb(); });
  }
  function match(name, query) {
    name = name.toLowerCase(); if (!query) return 1;
    if (name.indexOf(query) === 0) return 3; if (name.indexOf(query) > -1) return 2;
    var i = 0; for (var c = 0; c < name.length && i < query.length; c++) if (name[c] === query[i]) i++;
    return i === query.length ? 1 : 0; // letters in order, like a fuzzy finder
  }
  function render() {
    var query = q.value.trim().toLowerCase(), out = [];
    pages.forEach(function (p) { var s = match(p[0], query); if (s) out.push({ s: s + 0.5, label: p[0], href: p[1], hint: p[2] }); });
    (artists || []).forEach(function (a) { var s = match(a.name, query); if (s) out.push({ s: s, label: a.name, href: '/artist/' + a.id,
      hint: a.missing ? a.missing + ' missing' : (a.total ? 'complete' : 'artist') }); });
    out.sort(function (x, y) { return y.s - x.s; }); items = out.slice(0, 8); sel = Math.min(sel, Math.max(0, items.length - 1));
    list.innerHTML = '';
    if (!items.length) { var li = document.createElement('li'); li.className = 'none'; li.textContent = 'Nothing by that name in the pond.'; list.appendChild(li); return; }
    items.forEach(function (it, i) {
      var li = document.createElement('li'); li.setAttribute('role', 'option'); li.setAttribute('aria-selected', i === sel ? 'true' : 'false');
      var a = document.createElement('a'); a.href = it.href;
      var l = document.createElement('span'); l.textContent = it.label; var h = document.createElement('span'); h.className = 'label'; h.textContent = it.hint;
      a.appendChild(l); a.appendChild(h); li.appendChild(a); list.appendChild(li);
    });
  }
  function openPalette() {
    if (!pal || !pal.showModal) return; if (!pal.open) pal.showModal();
    q.value = ''; sel = 0; render(); q.focus(); loadArtists(render);
  }
  if (pal) {
    q.addEventListener('input', function () { sel = 0; render(); });
    q.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown') { sel = Math.min(items.length - 1, sel + 1); render(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { sel = Math.max(0, sel - 1); render(); e.preventDefault(); }
      else if (e.key === 'Enter' && items[sel]) { e.preventDefault(); if (items[sel].href === '#shelf') { pal.close(); var sh = $('#shelf'); sh && sh.showModal && sh.showModal(); } else location.href = items[sel].href; }
    });
    pal.addEventListener('click', function (e) { if (e.target === pal) pal.close(); });
  }
  if (help) help.addEventListener('click', function (e) { if (e.target === help) help.close(); });
  document.addEventListener('click', function (e) {
    var o = e.target.closest('[data-open]'); if (!o) return;
    if (o.dataset.open === 'palette') openPalette(); else if (o.dataset.open === 'help' && help && help.showModal) help.showModal();
  });

  // ---- keyboard shortcuts ---------------------------------------------------------------------------------------
  var goKeys = { i: '/', l: '/library', a: '/add', t: '/activity', f: '/player', h: '/lossy', n: '/new', d: '/diagnostics' }, pending = 0;
  var konami = ['ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'b', 'a'], kpos = 0;
  document.addEventListener('keydown', function (e) {
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || '') || e.target.isContentEditable;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return; }
    if (typing || e.ctrlKey || e.metaKey || e.altKey || (pal && pal.open) || (help && help.open)) return;
    var k = e.key;
    kpos = k.toLowerCase() === konami[kpos].toLowerCase() ? kpos + 1 : (k === konami[0] ? 1 : 0);
    if (kpos === konami.length) { kpos = 0; koiRain(); return; }
    if (pending && goKeys[k]) { pending = 0; location.href = goKeys[k]; return; }
    pending = 0;
    if (k === 'g') { pending = Date.now(); setTimeout(function () { pending = 0; }, 900); }
    else if (k === '/') { e.preventDefault(); openPalette(); }
    else if (k === '?') { help && help.showModal && help.showModal(); }
    else if (k === 'n') { location.href = '/surprise'; }
  });

  // ---- easter eggs: Konami code or five quick clicks on the logo make it rain koi --------------------------------
  function koiRain() {
    var tpl = $('#koi-tpl'); if (!tpl || matchMedia('(prefers-reduced-motion: reduce)').matches) { toast('The koi would like a quiet pond today.'); return; }
    toast('Koi rain!');
    for (var i = 0; i < 18; i++) {
      var el = document.createElement('div'); el.className = 'rain'; el.setAttribute('aria-hidden', 'true');
      el.appendChild(tpl.content.cloneNode(true));
      el.style.top = (Math.random() * 88) + 'vh'; el.style.animationDuration = (5 + Math.random() * 5) + 's'; el.style.animationDelay = (Math.random() * 2.5) + 's';
      el.style.filter = 'hue-rotate(' + Math.floor(Math.random() * 360) + 'deg)'; el.style.transform = 'scale(' + (0.6 + Math.random() * 0.9).toFixed(2) + ')';
      document.body.appendChild(el); setTimeout(function (n) { n.remove(); }, 11000, el);
    }
  }
  var logoClicks = [], logo = $('.logo');
  if (logo) logo.addEventListener('click', function (e) {
    var now = Date.now(); logoClicks = logoClicks.filter(function (t) { return now - t < 1600; }); logoClicks.push(now);
    if (logoClicks.length >= 5) { logoClicks = []; e.preventDefault(); koiRain(); }
  });

  // ---- "Later" on a card tucks it away for a day, and says how many are tucked ----------------------------------------
  var TUCK = 'cadence.tucked', DAY = 864e5;
  function tucked() { try { var o = JSON.parse(store(TUCK) || '{}'), now = Date.now(); Object.keys(o).forEach(function (k) { if (now - o[k] > DAY) delete o[k]; }); return o; } catch (e) { return {}; } }
  function applyTucked() {
    var o = tucked(), n = 0;
    $$('[data-key]').forEach(function (c) { var t = !!o[c.dataset.key]; c.hidden = t; if (t) n++; });
    var bar = $('#tucked'); if (bar) { bar.hidden = !n; var s = $('span', bar); if (s) s.textContent = n + ' card' + (n === 1 ? '' : 's') + ' tucked away until tomorrow.'; }
  }
  document.addEventListener('click', function (e) {
    var d = e.target.closest('[data-dismiss]'), u = e.target.closest('[data-untuck]');
    if (d) {
      var card = d.closest('[data-key]'); if (!card) return;
      var o = tucked(); o[card.dataset.key] = Date.now(); store(TUCK, JSON.stringify(o)); applyTucked();
      var t = toast('Tucked away until tomorrow. '); var b = document.createElement('button'); b.className = 'chip'; b.style.cssText = 'min-height:32px;margin-left:8px'; b.textContent = 'Undo';
      b.onclick = function () { var o2 = tucked(); delete o2[card.dataset.key]; store(TUCK, JSON.stringify(o2)); applyTucked(); t.remove(); };
      t.appendChild(b);
    } else if (u) { store(TUCK, '{}'); applyTucked(); }
  });
  applyTucked();

  // ---- copy buttons --------------------------------------------------------------------------------------------------
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-copy]'); if (!b) return;
    var text = b.dataset.copy;
    function done() { toast('Copied.'); }
    function fallback() { var ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); try { document.execCommand('copy'); done(); } catch (x) { toast('Could not copy. Select the text instead.'); } ta.remove(); }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
  });

  // ---- artist page: filter the release grid by state -----------------------------------------------------------------
  $$('.js-only').forEach(function (el) { el.hidden = false; });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-filter]'); if (!b) return;
    var f = b.dataset.filter;
    $$('[data-filter]').forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
    $$('#releases [data-state]').forEach(function (r) { r.hidden = !(f === 'all' || r.dataset.state === f); });
    $$('#releases .yearhead').forEach(function (h) { h.hidden = !$$('#releases [data-state][data-year="' + h.dataset.year + '"]').some(function (r) { return !r.hidden; }); });
  });
})();
