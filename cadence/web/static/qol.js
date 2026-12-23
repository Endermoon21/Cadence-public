// Cadence quality-of-life layer: the command shelf, relative times, tab-title count and fetch notifications,
// j/k list navigation, library selection and saved views, text size. Progressive enhancement: pages work without it.
(function () {
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return [].slice.call((r || document).querySelectorAll(s)); };
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) {} return null; }
  function json(k, d) { try { return JSON.parse(store(k) || '') || d; } catch (e) { return d; } }
  function toast(msg) {
    var t = document.createElement('div'); t.className = 'toast notch'; t.setAttribute('role', 'status'); t.textContent = msg;
    document.body.appendChild(t); setTimeout(function () { t.remove(); }, 2700); return t;
  }
  function copy(text, done) {
    function ok() { toast(done || 'Copied.'); }
    function fb() { var ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); try { document.execCommand('copy'); ok(); } catch (x) { toast('Could not copy. Select the text instead.'); } ta.remove(); }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(ok, fb); else fb();
  }
  // One shell word, always in single quotes (a ' becomes '"'"'), the same as the server's shq filter, so a name
  // like A$AP Rocky or Guns N' Roses is passed through literally and shelf entries from either side dedupe.
  function q(s) { return "'" + String(s).replace(/'/g, "'\"'\"'") + "'"; }

  // ---- relative times: "3 min ago", with the exact time on hover. The ledger stores UTC. ------------------------
  function ago(ms) {
    var s = Math.max(0, Math.round(ms / 1000));
    if (s < 45) return 'just now'; if (s < 3600) return Math.max(1, Math.round(s / 60)) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago'; return null;
  }
  function stamps() {
    $$('time[datetime]').forEach(function (t) {
      var raw = t.getAttribute('datetime'), d = new Date(raw.replace(' ', 'T') + (/[zZ]|[+-]\d\d:?\d\d$/.test(raw) ? '' : 'Z'));
      if (isNaN(d)) return; if (!t.title) t.title = d.toLocaleString();
      var r = ago(Date.now() - d.getTime()); // a log has its day as a heading, so the time is enough there; anywhere else an old stamp needs its date
      t.textContent = r || (t.closest('.log') ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' }));
    });
  }
  stamps(); setInterval(stamps, 30000);
  document.body.addEventListener('htmx:afterSwap', stamps);

  // ---- command shelf: set commands aside, copy them as one dry-run script ----------------------------------------
  var SHELF = 'cadence.shelf', shelf = $('#shelf');
  function items() { return json(SHELF, []); }
  function save(a) { store(SHELF, JSON.stringify(a)); drawShelf(); }
  function drawShelf() {
    var a = items();
    $$('[data-shelf-count]').forEach(function (n) { n.textContent = a.length; });
    $$('[data-shelf]').forEach(function (b) { var on = a.indexOf(b.dataset.shelf) > -1; b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.textContent = on ? 'On the shelf' : 'Add to shelf'; });
    var list = $('#shelf-list'), n = $('[data-shelf-n]'); if (n) n.textContent = a.length + ' command' + (a.length === 1 ? '' : 's');
    if (!list) return; list.innerHTML = '';
    if (!a.length) { var e = document.createElement('li'); e.className = 'label'; e.textContent = 'Nothing on the shelf. Use Add to shelf beside a command.'; list.appendChild(e); }
    a.forEach(function (c, i) {
      var li = document.createElement('li'), code = document.createElement('code'), x = document.createElement('button');
      code.textContent = c; x.type = 'button'; x.className = 'chip'; x.textContent = 'Remove'; x.setAttribute('data-unshelf', i); x.setAttribute('aria-label', 'Remove ' + c);
      li.appendChild(code); li.appendChild(x); list.appendChild(li);
    });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-shelf]');
    if (b) {
      var c = b.dataset.shelf; if (/--execute/.test(c)) { toast('The shelf only holds dry runs.'); return; }
      var a = items(), i = a.indexOf(c); if (i > -1) a.splice(i, 1); else a.push(c);
      save(a); toast(i > -1 ? 'Taken off the shelf.' : 'On the shelf.'); return;
    }
    var many = e.target.closest('[data-shelf-many]');
    if (many) { var l = many.dataset.shelfMany.split('\n').filter(Boolean), cur = items(), added = 0; l.forEach(function (c) { if (!/--execute/.test(c) && cur.indexOf(c) < 0) { cur.push(c); added++; } }); save(cur); toast(added ? 'Put ' + added + ' on the shelf.' : 'Already on the shelf.'); return; }
    var o = e.target.closest('[data-open="shelf"]');
    if (o) { e.preventDefault(); var p = $('#palette'); if (p && p.open) p.close(); drawShelf(); shelf && shelf.showModal && shelf.showModal(); return; }
    var u = e.target.closest('[data-unshelf]'); if (u) { e.preventDefault(); var a2 = items(); a2.splice(+u.dataset.unshelf, 1); save(a2); return; }
    if (e.target.closest('[data-shelf-clear]')) { e.preventDefault(); save([]); return; }
    if (e.target.closest('[data-shelf-copy]')) {
      e.preventDefault(); var all = items(); if (!all.length) { toast('The shelf is empty.'); return; }
      copy('#!/bin/sh\n# Cadence command shelf: dry runs only. Read each one, then add --execute yourself if you want it to act.\nset -e\n' + all.join('\n') + '\n', 'Copied as a script.');
    }
  });
  if (shelf) shelf.addEventListener('click', function (e) { if (e.target === shelf) shelf.close(); });
  drawShelf();

  // ---- text size -------------------------------------------------------------------------------------------------
  function syncText() { var v = store('cadence.text') || 'normal'; $$('[data-text-size]').forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.textSize === v ? 'true' : 'false'); }); }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-text-size]'); if (!b) return;
    var v = b.dataset.textSize; store('cadence.text', v); document.documentElement.dataset.text = v === 'normal' ? '' : v; syncText(); window.dispatchEvent(new Event('resize'));
  });
  syncText();

  // ---- a background check every 20 s: tab-title count, rail LEDs, and notifications when fetches end --------------
  var baseTitle = document.title, last = null;
  function notifyOn() { return store('cadence.notify') === '1' && window.Notification && Notification.permission === 'granted'; }
  function led(el, state, label) { if (!el) return; el.className = 'led ' + state; el.textContent = label; }
  // Android only shows a notification through the service worker (new Notification throws there); desktop browsers
  // take either, so try the worker first and fall back.
  function notify(body, tag) {
    var opts = { body: body, icon: '/static/icon-192.png', tag: tag };
    function direct() { try { new Notification('Cadence', opts); } catch (e) {} }
    if (!navigator.serviceWorker || !navigator.serviceWorker.getRegistration) { direct(); return; }
    navigator.serviceWorker.getRegistration().then(function (reg) {
      if (reg && reg.showNotification) return reg.showNotification('Cadence', opts); direct();
    }).catch(direct);
  }
  function poll() {
    // a hidden tab only keeps checking when it has a notification to give (browsers slow this to about once a minute)
    if (document.hidden && !notifyOn()) return;
    fetch('/api/status', { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).then(function (s) {
      if (!s) return;
      document.title = (s.attention ? '(' + s.attention + ') ' : '') + baseTitle;
      led($('[data-led="tidal"]'), s.tidal === 'ok' ? 'ok' : s.tidal ? 'warn' : 'off', s.tidal_words);
      if (s.card) led($('[data-led="card"]'), s.card.plugged ? 'ok' : 'off', s.card.words);
      if (last && notifyOn()) {
        if (last.running > 0 && s.running === 0) notify('Downloads finished.', 'cadence-fetch');
        if (last.tidal === 'cooling' && s.tidal === 'ok') notify('Tidal is accepting requests again.', 'cadence-tidal');
      }
      last = s;
    }).catch(function () {});
  }
  poll(); setInterval(poll, 20000); document.addEventListener('visibilitychange', poll);
  function syncNotify() {
    $$('[data-notify]').forEach(function (b) {
      if (!window.Notification) { (b.closest('.pref') || b).hidden = true; return; }
      if (b.matches('.sw')) {
        var no = window.isSecureContext === false ? 'Needs the https address, not plain http' : Notification.permission === 'denied' ? 'Blocked in this browser\u2019s settings for the site' : '';
        b.disabled = !!no; b.setAttribute('aria-pressed', notifyOn() ? 'true' : 'false'); if (no) $('[data-notify-say]').textContent = no; return;
      }
      var on = notifyOn(); b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.textContent = on ? 'Notifications on' : 'Notify me when downloads finish';
    });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-notify]'); if (!b || !window.Notification) return;
    if (notifyOn()) { store('cadence.notify', '0'); syncNotify(); toast('Notifications off.'); return; }
    if (window.isSecureContext === false) { toast('Notifications need the https address (Tailscale Serve), not plain http.'); return; }
    Notification.requestPermission().then(function (p) {
      if (p === 'granted') { store('cadence.notify', '1'); toast('You will hear when downloads finish, even from another tab.'); } else toast('The browser blocked notifications.');
      syncNotify();
    });
  });
  syncNotify();

  // ---- j / k move through a list, Enter opens, x selects a library row, s opens the shelf ---------------------------
  document.addEventListener('keydown', function (e) {
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || '') || e.target.isContentEditable;
    if (typing || e.ctrlKey || e.metaKey || e.altKey || $('dialog[open]')) return;
    if (e.key === 's' && shelf && shelf.showModal) { e.preventDefault(); drawShelf(); shelf.showModal(); return; }
    var links = $$('[data-jk]').filter(function (a) { return a.offsetParent !== null; });
    if ((e.key === 'j' || e.key === 'k') && links.length) {
      e.preventDefault(); var i = links.indexOf(document.activeElement), n = e.key === 'j' ? i + 1 : i - 1;
      n = Math.max(0, Math.min(links.length - 1, i < 0 ? 0 : n)); links[n].focus(); links[n].scrollIntoView({ block: 'nearest' });
    } else if (e.key === 'x') {
      var row = document.activeElement && document.activeElement.closest && document.activeElement.closest('tr'), cb = row && $('[data-sel]', row);
      if (cb) { cb.checked = !cb.checked; bulk(); }
    }
  });

  // ---- library: select rows, then copy their missing lists or dry-run commands, or shelve them ----------------------
  var bar = null;
  function picked() { return $$('[data-sel]:checked'); }
  function bulk() {
    var p = picked();
    if (!p.length) { if (bar) bar.hidden = true; return; }
    if (!bar) {
      bar = document.createElement('div'); bar.id = 'bulk'; bar.className = 'bulk notch'; bar.setAttribute('role', 'region'); bar.setAttribute('aria-label', 'Selected artists');
      bar.innerHTML = '<span class="label" data-bulk-n></span><button class="chip notch" type="button" data-bulk="missing">Copy missing lists</button><button class="chip notch" type="button" data-bulk="cmds">Copy dry-run commands</button><button class="chip notch" type="button" data-bulk="shelve">Add to shelf</button><button class="chip notch" type="button" data-bulk="clear">Clear</button>';
      document.body.appendChild(bar);
    }
    bar.hidden = false; $('[data-bulk-n]', bar).textContent = p.length + ' selected';
  }
  document.addEventListener('change', function (e) {
    if (e.target.matches('[data-sel]')) bulk();
    if (e.target.matches('[data-sel-all]')) { $$('[data-sel]').forEach(function (c) { c.checked = e.target.checked; }); bulk(); }
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-bulk]'); if (!b) return;
    var p = picked(), ids = p.map(function (c) { return c.value; }), names = p.map(function (c) { return c.dataset.name; });
    if (b.dataset.bulk === 'clear') { $$('[data-sel],[data-sel-all]').forEach(function (c) { c.checked = false; }); bulk(); }
    else if (b.dataset.bulk === 'cmds') copy(names.map(function (n) { return 'cadence fetch --artist ' + q(n); }).join('\n'), 'Copied ' + names.length + ' dry-run commands.');
    else if (b.dataset.bulk === 'shelve') {
      var a = items(); names.forEach(function (n) { var c = 'cadence fetch --artist ' + q(n); if (a.indexOf(c) < 0) a.push(c); }); save(a); toast('Put ' + names.length + ' on the shelf.');
    } else fetch('/api/missing?ids=' + ids.join(',')).then(function (r) { return r.json(); }).then(function (j) { j.text ? copy(j.text, 'Copied the missing lists.') : toast('Nothing is missing for those artists.'); }).catch(function () { toast('Could not fetch the lists.'); });
  });
  function headerBox() {
    var th = $('th.sel'); if (!th || $('[data-sel-all]', th)) return;
    th.innerHTML = '<input type="checkbox" data-sel-all aria-label="Select all shown artists">';
  }
  headerBox();
  document.body.addEventListener('htmx:afterSwap', function (e) {
    if (!e.detail || !e.detail.target || e.detail.target.id !== 'rows') return;
    var all = $('[data-sel-all]'); if (all) all.checked = false; bulk();
    var n = $$('#rows [data-sel], #rows [data-card]').length, c = $('#count'); if (c) c.textContent = n + ' artist' + (n === 1 ? '' : 's');
    keepSearch();
  });
  // The live search swaps only the list, so carry the search into the address bar (reload, back and saved views keep
  // it) and into the page's other library links: filters, sort, Covers/List and the CSV export.
  function keepSearch() {
    var form = $('form.searchbar[action="/library"]'); if (!form) return;
    var qv = form.elements.q.value.trim(), p = new URLSearchParams();
    ['q', 'filter', 'sort', 'view'].forEach(function (k) {
      var v = k === 'q' ? qv : form.elements[k] && form.elements[k].value;
      if (v && !(k === 'sort' && v === 'name')) p.set(k, v);
    });
    var s = p.toString(); try { history.replaceState(history.state, '', '/library' + (s ? '?' + s : '')); } catch (x) {}
    $$('.content a[href^="/library"]').forEach(function (a) {
      var u = new URL(a.getAttribute('href'), location.origin);
      if (qv) u.searchParams.set('q', qv); else u.searchParams.delete('q');
      a.setAttribute('href', u.pathname + u.search);
    });
    $$('form.sortpick [name=q]').forEach(function (i) { i.value = qv; });
    drawViews();
  }
  // the library sort picker applies as soon as you choose (without scripts it has its own Sort button)
  document.addEventListener('change', function (e) { if (e.target.matches('select[data-autosubmit]') && e.target.form) e.target.form.submit(); });

  // ---- saved library views: the current filter, sort and search, kept as a chip -----------------------------------
  var VIEWS = 'cadence.views', box = $('#views');
  function here() { return location.pathname + location.search; }
  function viewName() {
    var p = new URLSearchParams(location.search), bits = [], f = $('.filters[aria-label="Filter"] [aria-current], .tri [aria-pressed="true"]');
    if (f && f.textContent.trim() !== 'All') bits.push(f.textContent.trim()); if (p.get('q')) bits.push('“' + p.get('q') + '”');
    if (p.get('sort') && p.get('sort') !== 'name') bits.push('by ' + p.get('sort')); if (p.get('view') === 'table') bits.push('list');
    return bits.join(' · ') || 'Everyone';
  }
  function drawViews() {
    if (!box) return; var v = json(VIEWS, []); box.innerHTML = ''; box.hidden = !v.length;
    v.forEach(function (x, i) {
      var a = document.createElement('a'), r = document.createElement('button');
      a.className = 'chip notch'; a.href = x.url; a.textContent = x.name; if (x.url === here()) a.setAttribute('aria-current', 'true');
      r.type = 'button'; r.className = 'chip'; r.textContent = '×'; r.setAttribute('aria-label', 'Forget view ' + x.name); r.setAttribute('data-forgetview', i);
      var w = document.createElement('span'); w.className = 'viewchip'; w.appendChild(a); w.appendChild(r); box.appendChild(w);
    });
  }
  document.addEventListener('click', function (e) {
    if (e.target.closest('[data-saveview]')) {
      var v = json(VIEWS, []); if (v.some(function (x) { return x.url === here(); })) { toast('That view is already saved.'); return; }
      if (v.length >= 6) v.shift(); v.push({ name: viewName(), url: here() }); store(VIEWS, JSON.stringify(v)); drawViews(); toast('View saved.');
    }
    var f = e.target.closest('[data-forgetview]'); if (f) { var v2 = json(VIEWS, []); v2.splice(+f.dataset.forgetview, 1); store(VIEWS, JSON.stringify(v2)); drawViews(); }
  });
  drawViews(); document.addEventListener('cadence:view', drawViews);   // the wall of covers changes the address without a reload
  // ---- back to top: a pill that appears once you have scrolled a screen or so --------------------------------------
  var topBtn = document.createElement('button'), reduce = window.matchMedia && (matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.dataset.quiet === '1');
  topBtn.type = 'button'; topBtn.className = 'totop notch'; topBtn.hidden = true; topBtn.setAttribute('aria-label', 'Back to top'); topBtn.textContent = '\u2191 Top';
  document.body.appendChild(topBtn);
  var tick = false;
  window.addEventListener('scroll', function () {
    if (tick) return; tick = true;
    requestAnimationFrame(function () { tick = false; topBtn.hidden = window.scrollY < Math.max(500, window.innerHeight * 0.8); });
  }, { passive: true });
  topBtn.addEventListener('click', function () { window.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' }); var m = $('#main'); if (m) m.focus({ preventScroll: true }); });

  // ---- f: filter whatever is on the page (rows, cards, tracks) by typing; Esc puts everything back --------------------
  var FIND = '.content .tracks li:not(.dayhead):not(.note), .content tbody tr, .content .release, .content article.card, .content .todo > li, .content .shelf-list li, .pl .tracks li, .sq > li';
  var bar2 = null;
  function applyFind() {
    if (!bar2) return; var term = $('input', bar2).value.trim().toLowerCase(), all = $$(FIND), shown = 0;
    all.forEach(function (el) { var hit = !term || el.textContent.toLowerCase().indexOf(term) > -1; el.classList.toggle('nofind', !hit); if (hit) shown++; });
    $$('.content .group').forEach(function (h) { var sec = h.closest('section'); if (sec) h.hidden = !!term && !$$(h.dataset.group ? '[data-in="' + h.dataset.group + '"]' : FIND, sec).some(function (e) { return !e.classList.contains('nofind'); }); });
    $('.label', bar2).textContent = term ? shown + ' of ' + all.length : all.length + ' on this page';
  }
  function closeFind() { if (!bar2) return; $('input', bar2).value = ''; applyFind(); bar2.remove(); bar2 = null; $$('.nofind').forEach(function (e) { e.classList.remove('nofind'); }); $$('.content .group[hidden]').forEach(function (h) { h.hidden = false; }); }
  function openFind() {
    if (bar2) { $('input', bar2).focus(); return; }
    bar2 = document.createElement('div'); bar2.id = 'findbar'; bar2.className = 'findbar notch'; bar2.setAttribute('role', 'search');
    bar2.innerHTML = '<label class="sr-only" for="find-q">Filter this page</label><input id="find-q" type="search" placeholder="Filter this page" autocomplete="off"><span class="label" aria-live="polite"></span><button class="chip notch" type="button">Close</button>';
    document.body.appendChild(bar2); var i = $('input', bar2);
    i.addEventListener('input', applyFind); i.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.preventDefault(); closeFind(); } });
    $('button', bar2).addEventListener('click', closeFind); applyFind(); i.focus();
  }
  document.addEventListener('keydown', function (e) {
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || '') || e.target.isContentEditable;
    if (typing || e.ctrlKey || e.metaKey || e.altKey || $('dialog[open]') || e.key !== 'f') return;
    e.preventDefault(); if ($(FIND)) openFind(); else toast('There is no list to filter on this page.');
  });
  document.body.addEventListener('htmx:afterSwap', applyFind);
})();
