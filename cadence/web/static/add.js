/* Add page type-ahead. As you type: albums and artists already in your library at once (/api/suggest/library), then
   names from Tidal, MusicBrainz and YouTube Music after a short pause (/api/suggest/catalog, which asks `cadence serve`).
   Picking a suggestion fills the box with the exact name AND searches for it. An ARIA 1.2 combobox: arrow keys move,
   Enter picks (or searches what was typed), Escape closes. Each keystroke cancels the requests of the one before. */
(function () {
  'use strict';
  var form = document.querySelector('form[data-suggest]');
  if (!form) return;
  var input = form.querySelector('#find-q'), pop = form.querySelector('#find-pop'), list = form.querySelector('#find-list');
  var live = form.querySelector('#find-live');
  var kind = form.dataset.suggest;                    // 'album' (Find an album) or 'artist' (Add an artist)
  var MAX = 8, MAX_ARTISTS = kind === 'artist' ? 8 : 3, LIB_WAIT = 60, CAT_WAIT = 300, CAT_MIN = 3;
  var SRC = { tidal: 'TIDAL', musicbrainz: 'MB', ytm: 'YTM' };
  var SRC_LONG = { tidal: 'Tidal', musicbrainz: 'MusicBrainz', ytm: 'YouTube Music' };
  var state = { q: '', lib: [], cat: [], catPending: false, catOff: false, active: -1, rows: [] };
  var cache = { lib: new Map(), cat: new Map() };
  var ctl = { lib: null, cat: null }, timers = { lib: 0, cat: 0 };

  function fold(s) {
    return (s || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/&/g, ' and ')
      .replace(/'/g, '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  }
  function albumKey(artist, title) { return fold(artist).replace(/^the /, '') + '|' + fold(title); }

  function get(which, url, q) {
    if (ctl[which]) ctl[which].abort();
    var c = cache[which].get(q);
    if (c) return Promise.resolve(c);
    ctl[which] = new AbortController();
    return fetch(url, { signal: ctl[which].signal, headers: { Accept: 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : { results: [] }; })
      .then(function (d) { if (!d.error) { cache[which].set(q, d); if (cache[which].size > 80) cache[which].delete(cache[which].keys().next().value); } return d; });
  }

  // ---- merging: library first; a catalogue album the library has is dropped; artists after albums; at most MAX ----
  function build() {
    var albums = [], artists = [], seenA = {}, seenP = {};
    state.lib.forEach(function (r) {
      if (r.kind === 'album' && kind === 'album') { seenA[albumKey(r.artist, r.title)] = 1; albums.push(r); }
      if (r.kind === 'artist') { seenP[fold(r.name)] = 1; artists.push(r); }
    });
    state.cat.forEach(function (r) {
      if (r.kind === 'album' && kind === 'album') {
        var k = albumKey(r.artist, r.title);
        if (!seenA[k]) { seenA[k] = 1; albums.push(r); }
      } else if (r.kind === 'artist' && !seenP[fold(r.name)]) { seenP[fold(r.name)] = 1; artists.push(r); }
    });
    artists = artists.slice(0, MAX_ARTISTS);
    albums = albums.slice(0, Math.max(0, MAX - artists.length));
    // typing an artist's name ("neil yo"): that artist is what you most likely want, so artists go first
    var q = fold(state.q), named = artists.some(function (r) { return fold(r.name).replace(/^the /, '').indexOf(q.replace(/^the /, '')) === 0; });
    return named ? artists.concat(albums) : albums.concat(artists);
  }

  function mark(text, q) {                        // the typed words in bold, safely (text nodes only)
    var frag = document.createDocumentFragment(), words = fold(q).split(' ').filter(Boolean);
    if (!words.length) { frag.appendChild(document.createTextNode(text)); return frag; }
    var re = new RegExp('(' + words.map(function (w) { return w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('|') + ')', 'giu');
    var last = 0, m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      var b = document.createElement('mark'); b.textContent = m[0]; frag.appendChild(b);
      last = m.index + m[0].length;
      if (m[0].length === 0) re.lastIndex++;
    }
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
    return frag;
  }

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  var ICON = {
    album: 'M2 0h5v1h1v1h1v5H8v1H7v1H2V8H1V7H0V2h1V1h1zM4 3v3h1V3z',
    artist: 'M3 0h3v1h1v3H6v1H3V4H2V1h1zM1 6h7v1h1v2H0V7h1z'
  };
  function icon(k) {
    var s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    s.setAttribute('viewBox', '0 0 9 9'); s.setAttribute('class', 'px sg-ico'); s.setAttribute('aria-hidden', 'true');
    var p = document.createElementNS('http://www.w3.org/2000/svg', 'path'); p.setAttribute('d', ICON[k]); p.setAttribute('fill', 'currentColor');
    s.appendChild(p); return s;
  }

  // the picture of a suggestion over its little icon: your own cover (/cover/<release id>.jpg) or the catalogues' (/cover/<kind>/<id>.jpg).
  // Pictures are stacked, the one to prefer on top; one that does not exist removes itself and shows the next, then the icon.
  function pictures(r) {
    if (r.id != null) { var own = r.kind === 'album' ? r.id : r.art_id; return own ? ['/cover/' + own + '.jpg'] : []; }
    return (r.art || []).filter(function (a) { return /^[a-z]\/[A-Za-z0-9_-]+$/.test(a); }).map(function (a) { return '/cover/' + a + '.jpg'; });
  }
  function thumb(r) {
    var box = el('span', 'sg-thumb'), urls = pictures(r);
    box.appendChild(icon(r.kind));
    urls.slice(0, 4).reverse().forEach(function (u) {
      var im = document.createElement('img');
      im.alt = ''; im.loading = 'lazy'; im.decoding = 'async'; im.src = u;
      im.onerror = function () { im.remove(); };
      box.appendChild(im);
    });
    return box;
  }

  function render() {
    var rows = build(), q = state.q;
    state.rows = rows;
    list.textContent = '';
    var headLib = '';
    rows.forEach(function (r, i) {
      var fromLib = r.id != null;
      var head = r.kind === 'artist' ? 'Artists' : fromLib ? 'Albums in your library' : 'Albums from the catalogues';
      if (head !== headLib) { headLib = head; list.appendChild(groupHead(head)); }
      var li = el('li', 'sg' + (r.kind === 'artist' ? ' sg-artist' : ''));
      li.id = 'sg-' + i; li.setAttribute('role', 'option'); li.setAttribute('aria-selected', i === state.active ? 'true' : 'false');
      li.dataset.i = i;
      li.appendChild(thumb(r));
      var main = el('span', 'sg-main'), title = el('span', 'sg-title'), sub = el('span', 'sg-sub');
      if (r.kind === 'album') {
        title.appendChild(mark(r.title, q));
        sub.appendChild(mark(r.artist, q));
        sub.appendChild(document.createTextNode([r.year, r.type ? r.type.charAt(0).toUpperCase() + r.type.slice(1).toLowerCase() : ''].filter(Boolean).map(function (x) { return ' · ' + x; }).join('')));
      } else {
        title.appendChild(mark(r.name, q));
        sub.textContent = 'Artist' + (fromLib ? ' · ' + r.releases + ' release' + (r.releases === 1 ? '' : 's') : (r.detail ? ' · ' + r.detail : ''));
      }
      main.appendChild(title); main.appendChild(sub); li.appendChild(main);
      var side = el('span', 'sg-side');
      if (fromLib && r.kind === 'album') {
        var own = { all: ['Owned', 'b-owned'], some: ['Partial', 'b-partial'], none: ['Not owned', 'b-missing'] }[r.own] || ['', ''];
        side.appendChild(el('span', 'badge notch ' + own[1], own[0]));
      } else if (fromLib) {
        side.appendChild(el('span', 'badge notch b-owned', 'Yours'));
      } else {
        (r.sources || []).forEach(function (s) { if (SRC[s]) { var t = el('span', 'src s-' + s, SRC[s]); t.title = SRC_LONG[s]; side.appendChild(t); } });
      }
      li.appendChild(side);
      list.appendChild(li);
    });
    if (state.catPending) {
      var w = el('li', 'sg-wait label'); w.setAttribute('role', 'presentation');
      w.appendChild(el('span', 'sg-dots')); w.appendChild(document.createTextNode(rows.length ? 'More from Tidal, MusicBrainz and YouTube Music…' : 'Asking Tidal, MusicBrainz and YouTube Music…'));
      list.appendChild(w);
    } else if (!rows.length && q) {
      var n = el('li', 'sg-wait label', 'No suggestions. Press Enter to search anyway.'); n.setAttribute('role', 'presentation');
      list.appendChild(n);
    }
    var open = !!q && (rows.length > 0 || state.catPending || q.length >= CAT_MIN);
    pop.hidden = !open;
    input.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (state.active >= rows.length) state.active = -1;
    if (state.active >= 0) input.setAttribute('aria-activedescendant', 'sg-' + state.active); else input.removeAttribute('aria-activedescendant');
    if (live && !state.catPending) live.textContent = rows.length ? rows.length + ' suggestion' + (rows.length === 1 ? '' : 's') + '.' : '';
  }
  function groupHead(text) { var h = el('li', 'sg-group label', text); h.setAttribute('role', 'presentation'); return h; }

  function close() {
    pop.hidden = true; state.active = -1;
    input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant');
  }

  function update() {
    var q = input.value.replace(/\s+/g, ' ').trim();
    state.q = q; state.active = -1;
    clearTimeout(timers.lib); clearTimeout(timers.cat);
    if (!q) { state.lib = []; state.cat = []; state.catPending = false; if (ctl.lib) ctl.lib.abort(); if (ctl.cat) ctl.cat.abort(); close(); return; }
    timers.lib = setTimeout(function () {
      get('lib', '/api/suggest/library?q=' + encodeURIComponent(q), q).then(function (d) {
        if (q !== state.q) return;
        state.lib = (d.results || []).filter(function (r) { return kind === 'album' || r.kind === 'artist'; });
        render();
      }).catch(function () {});
    }, LIB_WAIT);
    if (q.length >= CAT_MIN && !state.catOff) {
      state.catPending = true;
      if (cache.cat.has(q)) { state.catPending = false; state.cat = cache.cat.get(q).results || []; }
      else timers.cat = setTimeout(function () {
        get('cat', '/api/suggest/catalog?kind=' + kind + '&q=' + encodeURIComponent(q), q).then(function (d) {
          if (q !== state.q) return;
          if (d.off) state.catOff = true;
          state.cat = d.results || []; state.catPending = false; render();
        }).catch(function (e) { if (e && e.name === 'AbortError') return; if (q === state.q) { state.catPending = false; render(); } });
      }, CAT_WAIT);
    } else { state.cat = []; state.catPending = false; }
    render();
  }

  function go(r) {                                  // fill the box with the exact name, then search for it
    var url;
    if (kind === 'artist') {
      input.value = r.name; url = '/add/artist?q=' + encodeURIComponent(r.name);
    } else if (r.kind === 'album') {
      input.value = r.artist + ' – ' + r.title;
      url = '/add?artist=' + encodeURIComponent(r.artist) + '&album=' + encodeURIComponent(r.title) + '&view=list';
    } else {
      input.value = r.name; url = '/add?artist=' + encodeURIComponent(r.name) + '&view=list';
    }
    close();
    form.classList.add('is-going');
    location.assign(url);
  }

  function move(d) {
    var n = state.rows.length; if (!n) return;
    state.active = state.active < 0 ? (d > 0 ? 0 : n - 1) : (state.active + d + n) % n;
    list.querySelectorAll('[role=option]').forEach(function (o) { o.setAttribute('aria-selected', o.dataset.i == state.active ? 'true' : 'false'); });
    input.setAttribute('aria-activedescendant', 'sg-' + state.active);
    var a = document.getElementById('sg-' + state.active); if (a && a.scrollIntoView) a.scrollIntoView({ block: 'nearest' });
  }

  input.addEventListener('input', update);
  input.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown') { e.preventDefault(); if (pop.hidden && state.q) render(); move(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
    else if (e.key === 'Enter' && !pop.hidden && state.active >= 0) { e.preventDefault(); go(state.rows[state.active]); }
    else if (e.key === 'Escape') { if (!pop.hidden) { e.preventDefault(); e.stopPropagation(); close(); } }
    else if (e.key === 'Tab') close();
  });
  input.addEventListener('focus', function () { if (state.q && state.rows.length) render(); });
  list.addEventListener('mousedown', function (e) { e.preventDefault(); });   // keep focus in the box while clicking
  list.addEventListener('click', function (e) {
    var o = e.target.closest('[role=option]'); if (o) go(state.rows[+o.dataset.i]);
  });
  list.addEventListener('mousemove', function (e) {
    var o = e.target.closest('[role=option]'); if (!o || +o.dataset.i === state.active) return;
    state.active = +o.dataset.i; move(0);
  });
  document.addEventListener('click', function (e) { if (!form.contains(e.target)) close(); });
  form.addEventListener('submit', function () { close(); form.classList.add('is-going'); });
  // a value already in the box (results page) is not searched again on load, only when it is edited
  state.q = input.value.trim();
})();
