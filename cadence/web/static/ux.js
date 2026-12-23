// Cadence UX layer: command palette, keyboard shortcuts, remembered "Later" cards, copy buttons, release filters,
// pond preferences (sound, quiet pond) and a couple of easter eggs. Progressive enhancement: pages work without it.
(function () {
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return [].slice.call((r || document).querySelectorAll(s)); };
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) {} return null; }
  function toast(msg, withUndo, ms) {   // ms: how long it stays (default 2.7 s)
    var t = document.createElement('div');
    t.className = 'toast notch'; t.setAttribute('role', 'status'); t.textContent = msg;
    document.body.appendChild(t); setTimeout(function () { t.remove(); }, ms || 2700);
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
      var on = store('cadence.' + b.dataset.pref) === '1';
      b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.textContent = on ? 'on' : 'off';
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
  function syncLight() { $$('[data-cycle="light"]').forEach(function (b) { var v = store('cadence.light') || 'auto'; b.textContent = v; }); }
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
    el.textContent = h < 5 ? 'Still up?' : h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  });

  // ---- command palette ------------------------------------------------------------------------------------------
  var pal = $('#palette'), help = $('#help'), q = $('#pal-q'), list = $('#pal-list');
  var pages = [['Home', '/', 'page'], ['Library', '/library', 'page'], ['Add', '/add', 'page'], ['Activity', '/activity', 'page'],
               ['Player card', '/player', 'page'], ['Podcasts', '/podcasts', 'page'], ['Held as lossy', '/lossy', 'page'], ['New releases', '/new', 'page'], ['Diagnostics', '/diagnostics', 'page'], ['Command shelf', '#shelf', 'action'], ['Cast a net: a random artist with something missing', '/surprise', 'action']];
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
    pages.forEach(function (p) { var s = match(p[0], query); if (s) out.push({ s: s + (p[2] === 'page' ? 0.5 : -0.5), label: p[0], href: p[1], hint: p[2] }); });
    (artists || []).forEach(function (a) { var s = match(a.name, query); if (s) out.push({ s: s, label: a.name, href: '/artist/' + a.id,
      hint: a.missing ? a.missing + ' missing' : (a.total ? 'complete' : 'artist') }); });
    out.sort(function (x, y) { return y.s - x.s; }); items = out.slice(0, 8); sel = Math.min(sel, Math.max(0, items.length - 1));
    list.innerHTML = '';
    if (!items.length) { var li = document.createElement('li'); li.className = 'none'; li.textContent = 'No page or artist by that name.'; list.appendChild(li); return; }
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
  [help, $('#settings')].forEach(function (d) { if (d) d.addEventListener('click', function (e) { if (e.target === d) d.close(); }); });

  // ---- the bell: a click elsewhere, Escape or its own key (b) closes it -------------------------------------------------
  var bell = $('.bell');
  if (bell) {
    document.addEventListener('click', function (e) { if (bell.open && !bell.contains(e.target) && !e.target.closest('.toast')) bell.open = false; });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && bell.open) { bell.open = false; $('summary', bell).focus(); } });
  }

  // ---- overflow menus (<details class="menu">): one open at a time; a choice, a click elsewhere or Escape closes them ----
  function closeMenus(except) { $$('details.menu[open]').forEach(function (m) { if (m !== except) m.open = false; }); }
  document.addEventListener('click', function (e) {
    var m = e.target.closest('details.menu');
    closeMenus(m && !e.target.closest('.menu-in a, .menu-in button') ? m : null);
  });
  document.addEventListener('htmx:beforeSwap', function (e) {   // a refresh of Activity must not shut a menu that is being read
    var t = e.detail && e.detail.target; if (t && t.id === 'live' && t.querySelector('details.menu[open]')) e.detail.shouldSwap = false;
  });
  document.addEventListener('keydown', function (e) {
    var m = e.key === 'Escape' && $('details.menu[open]'); if (m) { m.open = false; $('summary', m).focus(); }
  });
  document.addEventListener('click', function (e) {
    var o = e.target.closest('[data-open]'); if (!o) return;
    var from = o.closest('dialog'), set = $('#settings'); if (from) from.close();   // Settings makes way for what it opens
    if (o.dataset.open === 'palette') openPalette(); else if (o.dataset.open === 'help' && help && help.showModal) help.showModal();
    else if (o.dataset.open === 'settings' && set && set.showModal) set.showModal();
  });

  // ---- keyboard shortcuts ---------------------------------------------------------------------------------------
  var goKeys = { i: '/', l: '/library', a: '/add', t: '/activity', f: '/player', p: '/podcasts', h: '/lossy', n: '/new', d: '/diagnostics' }, pending = 0;
  var konami = ['ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'b', 'a'], kpos = 0;
  document.addEventListener('keydown', function (e) {
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || '') || e.target.isContentEditable;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return; }
    if (typing || e.ctrlKey || e.metaKey || e.altKey || $('dialog[open]')) return;
    var k = e.key;
    kpos = k.toLowerCase() === konami[kpos].toLowerCase() ? kpos + 1 : (k === konami[0] ? 1 : 0);
    if (kpos === konami.length) { kpos = 0; koiRain(); return; }
    if (pending && goKeys[k]) { pending = 0; location.href = goKeys[k]; return; }
    pending = 0;
    if (k === 'g') { pending = Date.now(); setTimeout(function () { pending = 0; }, 900); }
    else if (k === '/') { e.preventDefault(); openPalette(); }
    else if (k === '?') { help && help.showModal && help.showModal(); }
    else if (k === 'n') { location.href = '/surprise'; }
    else if (k === 'b' && bell) { bell.open = !bell.open; $('summary', bell).focus(); }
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
    var bar = $('#tucked'); if (bar) { bar.hidden = !n; var s = $('span', bar); if (s) s.textContent = n + ' tucked away until tomorrow.'; }
    var left = $$('.bell [data-key]').length - n, num = $('[data-bell-n]'); if (!num) return;
    var words = left ? left + ' thing' + (left === 1 ? ' needs' : 's need') + ' you' : 'Nothing needs you';
    num.textContent = left; num.hidden = !left; $('[data-bell-h]').textContent = words; $('[data-bell-none]').hidden = !!left; $('.bell > summary').setAttribute('aria-label', words);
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

  // ---- artist page: "Grab album" opens the cadence serve pop-up; reload when it reports done ---------------------------
  var grabWin = null;
  document.addEventListener('click', function (e) {
    var a = e.target.closest('a[data-grab]'); if (!a) return;
    var w = window.open(a.href, 'cadence-grab', 'popup,width=960,height=820');
    if (w) { grabWin = w; e.preventDefault(); }   // pop-up blocked: let the link open a tab instead
  });
  window.addEventListener('message', function (e) {
    if (grabWin && e.source === grabWin && e.data && e.data.type === 'cadence-grab-done') { if (window.Fold && window.Fold.on) window.Fold.refresh(); else location.reload(); }
  });

  // ---- artist page: filter the release grid by state -----------------------------------------------------------------
  $$('.js-only').forEach(function (el) { el.hidden = false; });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-filter]'); if (!b) return;
    var f = b.dataset.filter;
    $$('[data-filter]').forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
    $$('#releases [data-state]').forEach(function (r) { r.hidden = !(f === 'all' || r.dataset.state === f); });
    $$('#releases .group').forEach(function (h) { h.hidden = !$$('#releases [data-in="' + h.dataset.group + '"]').some(function (r) { return !r.hidden; }); });
  });

  // ---- Delete buttons: one click moves files to the Trash on the action server (:8765), then an Undo toast -------------
  // The action server allows this page's origin (CORS + cookie); a 401 means this browser has not signed in to :8765 yet.
  var delBusy = false;
  function idle() { delBusy = false; $$('[data-delete]').forEach(function (x) { x.disabled = false; }); }
  function api(path, body) {
    return fetch('http://' + location.hostname + ':8765' + path, {
      method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
  }
  window.cadenceApi = api;                                 // the fold (fold.js) deletes and puts back with its own words
  function stayToast(msg, ms) {   // like toast() but stays for ms; close() removes it early
    var t = toast(msg, false, ms);   // (toast() owns the one timer: a short one must not remove it early)
    t.classList.add('stay');
    return { el: t, close: function () { t.remove(); } };
  }
  function count(x) { return Array.isArray(x) ? x.length : (x || 0); }   // the answer's failed / skipped: a list of problems
  function nfiles(n) { return n + (n === 1 ? ' file' : ' files'); }
  function undoToast(batches, text) {
    var s = stayToast((text || 'Deleted.') + ' ', 10000), b = document.createElement('button'), undone = false;
    b.className = 'chip'; b.type = 'button'; b.style.cssText = 'min-height:32px;margin-left:8px'; b.textContent = 'Undo';
    b.onclick = function () {
      undone = true; b.disabled = true;
      Promise.all(batches.map(function (n) {
        return api('/trash/restore', { batch: n, confirm: true }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, ok: r.ok, j: j }; });
        });
      })).then(function (rs) {
        var restored = 0, skipped = 0, busy = false, bad = false, why = '';
        rs.forEach(function (r) {
          if (r.status === 409) { busy = true; why = why || (r.j && r.j.error) || ''; } else if (!r.ok) bad = true;
          else { restored += r.j.restored || 0; skipped += count(r.j.skipped); }
        });
        var msg;
        if (busy && why) msg = (restored ? 'Restored ' + nfiles(restored) + '. ' : '') + why + '. The files are safe in the Trash.';
        else if (busy) msg = (restored ? 'Restored ' + nfiles(restored) + ', but a' : 'A') + ' download is running, so Undo is unavailable right now. The files are safe in the Trash.';
        else if (bad) msg = (restored ? 'Restored ' + nfiles(restored) + ', but c' : 'C') + 'ould not restore everything. Open the Trash.';
        else if (!restored) msg = 'Nothing was restored' + (skipped ? ' (' + nfiles(skipped) + ' skipped, the path is taken or the file is gone). Open the Trash.' : '.');
        else msg = 'Restored ' + nfiles(restored) + (skipped ? ', ' + skipped + ' skipped. Open the Trash.' : '.');
        s.close(); toast(msg);
        if (restored) setTimeout(function () { location.reload(); }, (busy || bad || skipped) ? 3000 : 1500); else idle();
      }).catch(function () { s.close(); toast('Could not reach Cadence to undo.'); idle(); });
    };
    s.el.appendChild(b);
    setTimeout(function () { if (!undone) location.reload(); }, 10000);   // toast over: the page now shows what is left
  }
  function deleteIds(ids) {
    var batches = [], i = 0, moved = 0, failed = 0, skipped = 0, forgotten = 0;
    function summary() {   // what the answers said, not what we hoped for
      var tail = (failed ? ', ' + failed + ' failed' : '') + (skipped ? ', ' + skipped + ' skipped' : '');
      var gone = forgotten ? forgotten + (forgotten === 1 ? ' entry' : ' entries') + ' whose file was already gone' : '';
      if (moved) return 'Deleted ' + moved + tail + (gone ? '. Removed ' + gone : '') + '.';
      if (gone && !failed && !skipped) return 'Cleaned up ' + gone + '.';
      if (gone) return 'Removed ' + gone + tail + '.';
      return failed ? 'Nothing was deleted, ' + failed + ' failed.' : 'Nothing was deleted (already in the Trash or gone).';
    }
    function stop(msg, link) {   // stop on the first failure; whatever was already moved can still be undone
      var s = stayToast(msg, 10000);
      if (link) { var a = document.createElement('a'); a.href = link; a.target = '_blank'; a.rel = 'noopener'; a.textContent = ' Sign in'; s.el.appendChild(a); }
      if (batches.length) undoToast(batches, summary()); else idle();
    }
    function next() {
      if (i >= ids.length) {
        if (batches.length) undoToast(batches, summary());
        else if (forgotten) { toast(summary()); setTimeout(function () { location.reload(); }, 2500); }   // ghost rows are gone: show what is left
        else { toast(summary()); idle(); }
        return;
      }
      api('/trash/delete', { ids: ids.slice(i, i += 300) }).then(function (r) {
        if (r.status === 401) return stop('Open Cadence once to sign in.', 'http://' + location.hostname + ':8765/trash');
        if (r.status === 409) return r.json().catch(function () { return {}; }).then(function (j) { stop((j && j.error) || 'Cadence is busy with a download; try again in a minute'); });
        if (!r.ok) return stop('Delete failed (HTTP ' + r.status + ').');
        return r.json().then(function (j) {
          if (j.batch) batches.push(j.batch);
          moved += j.moved || 0; failed += count(j.failed); skipped += count(j.skipped); forgotten += j.forgotten || 0;
          next();
        });
      }).catch(function () { stop('Could not reach Cadence. Is it running?'); });
    }
    next();
  }
  // ---- Cancel buttons on the Activity page: stop a manual download that `serve` is running or has queued (POST /jobs/cancel) ----
  function signInToast() {
    var s = stayToast('Open Cadence once to sign in.', 10000), a = document.createElement('a');
    a.href = 'http://' + location.hostname + ':8765/trash'; a.target = '_blank'; a.rel = 'noopener'; a.textContent = ' Sign in'; s.el.appendChild(a);
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-cancel-job]'); if (!b || b.disabled) return;
    var id = parseInt(b.dataset.cancelJob, 10); if (!(id > 0)) return;
    b.disabled = true;
    api('/jobs/cancel', { job: id }).then(function (r) {
      if (r.status === 401) { signInToast(); b.disabled = false; return; }
      if (r.status === 404) { toast('That download has already finished.'); return; }
      if (!r.ok) { toast('Could not cancel (HTTP ' + r.status + ').'); b.disabled = false; return; }
      b.textContent = 'Cancelling\u2026'; toast('Cancelling. Tracks already placed stay in your library.'); document.dispatchEvent(new Event('cadence:queue'));
    }).catch(function () { toast('Could not reach Cadence. Is it running?'); b.disabled = false; });
  });
  // "Clear queue": drops every download that is still waiting in line (POST /jobs/clear-queue); the one running goes on
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-clear-queue]'); if (!b || b.disabled) return;
    b.disabled = true;
    api('/jobs/clear-queue', {}).then(function (r) {
      if (r.status === 401) { signInToast(); b.disabled = false; return; }
      if (!r.ok) { toast('Could not clear the queue (HTTP ' + r.status + ').'); b.disabled = false; return; }
      return r.json().catch(function () { return {}; }).then(function (j) {
        toast(j.cleared ? 'Cleared ' + j.cleared + ' from the queue.' : 'Nothing was waiting in line.');
        document.dispatchEvent(new Event('cadence:queue'));   // the Activity wall asks again by itself
        if (!document.getElementById('live')) return;
        if (window.htmx && window.htmx.ajax) window.htmx.ajax('GET', '/activity/live', { target: '#live', swap: 'outerHTML' });
        else location.reload();
      });
    }).catch(function () { toast('Could not reach Cadence. Is it running?'); b.disabled = false; });
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-delete]'); if (!b || delBusy) return;
    var ids; try { ids = JSON.parse(b.dataset['delete']); } catch (x) { return; }
    if (!ids.length) return;
    delBusy = true; $$('[data-delete]').forEach(function (x) { x.disabled = true; });
    deleteIds(ids);
  });
  // ---- artist page: "Queue discography" -> POST /artist/preview, a calm confirm panel, then POST /artist/queue (:8765) ----
  var discBusy = false, discPending = null;
  var DISC_NAMES = [['album', 'Albums'], ['ep', 'EPs'], ['single', 'Singles'], ['compilation', 'Compilations']];
  function discBusySet(on) {
    discBusy = on;
    $$('[data-queue-discography],[data-discography-go],[data-discography-cancel]').forEach(function (x) { x.disabled = on; });
  }
  function discNoun(types, n) {   // 'albums' only when nothing but albums were asked for, else 'releases'
    var only = types && types.length === 1 && types[0] === 'album';
    return n + (only ? (n === 1 ? ' album' : ' albums') : (n === 1 ? ' release' : ' releases'));
  }
  function discPanel(j, p) {
    var n = j.releases || 0, m = j.tracks || 0, by = j.by_type || {};
    var parts = DISC_NAMES.filter(function (t) { return by[t[0]] && by[t[0]].releases > 0; })
      .map(function (t) { return t[1] + ' ' + by[t[0]].releases + ' (' + by[t[0]].tracks + (by[t[0]].tracks === 1 ? ' track)' : ' tracks)'); });
    var sum = $('[data-discography-summary]'), brk = $('[data-discography-breakdown]'), pan = $('[data-discography-panel]');
    if (!pan) return;
    if (sum) sum.textContent = discNoun(p.types, n) + ', ' + m + (m === 1 ? ' track' : ' tracks') + ' will be queued for ' + (j.artist || 'this artist') + '.'
      + (j.per_run_cap > 0 && n > j.per_run_cap ? ' It downloads ' + j.per_run_cap + ' albums per run; queue it again for the rest.' : '');
    if (brk) brk.textContent = parts.join(' · ');
    discPending = p; pan.hidden = false;
  }
  function discClose() { var pan = $('[data-discography-panel]'); if (pan) pan.hidden = true; discPending = null; }
  function discText(r, fallback) {   // the server's own words if it sent any
    return r.json().catch(function () { return {}; }).then(function (j) { return (j && j.error) || fallback; });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-queue-discography]'); if (!b || b.disabled || discBusy) return;
    var id = parseInt(b.dataset.artistId, 10); if (!(id > 0)) return;
    var types = $$('[data-discography-type]').filter(function (c) { return c.checked; }).map(function (c) { return c.dataset.discographyType; });
    if (!types.length) { toast('Tick Albums, EPs or Singles first.'); return; }
    discClose(); discBusySet(true);
    api('/artist/preview', { artist_id: id, types: types }).then(function (r) {
      if (r.status === 401) { signInToast(); return; }
      if (!r.ok) return discText(r, 'Could not check the discography (HTTP ' + r.status + ').').then(function (t) { stayToast(t, 6000); });
      return r.json().then(function (j) {
        if (j.reason) stayToast(j.reason, 6000);   // e.g. 'too big: narrow the types': said, and no confirm panel
        else if (!j.matched || !(j.tracks > 0)) toast('Nothing missing for those types');
        else if (j.already_queued) toast('Already queued or downloading');
        else discPanel(j, { id: id, types: types });
      });
    }).then(function () { discBusySet(false); }, function () { toast('Could not reach Cadence. Is it running?'); discBusySet(false); });
  });
  document.addEventListener('click', function (e) {
    if (e.target.closest('[data-discography-cancel]') && !discBusy) discClose();
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-discography-go]'); if (!b || b.disabled || discBusy || !discPending) return;
    var p = discPending;
    discBusySet(true);
    api('/artist/queue', { artist_id: p.id, types: p.types, confirm: true }).then(function (r) {
      if (r.status === 401) { signInToast(); return; }   // the panel stays: sign in, then press Queue it again
      if (r.status === 202) return r.json().catch(function () { return {}; }).then(function (j) {
        var s = stayToast('Queued: ' + discNoun(p.types, j.releases || 0) + (j.position != null ? (j.position === 0 ? ' (starts next)' : ' (' + j.position + ' ahead)') : '') + '. Watch it on Activity.', 10000);
        var a = document.createElement('a'); a.href = '/activity'; a.textContent = ' Open Activity'; s.el.appendChild(a);
        discClose();
      });
      if (r.status === 503) { toast('The queue is full. Try again in a bit.'); return; }
      var fb = r.status === 409 ? 'Already queued or downloading' : 'Could not queue (HTTP ' + r.status + ').';
      return discText(r, fb).then(function (t) { stayToast(t, 6000); if (r.status === 400 || r.status === 409) discClose(); });
    }).then(function () { discBusySet(false); }, function () { toast('Could not reach Cadence. Is it running?'); discBusySet(false); });
  });
})();
