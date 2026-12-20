/* Add an artist: the cards for a name, the add panel (with the discography box) and the progress card. Everything goes through
   this site's /add/artist/* forwards (the web server adds the key and passes it on to `cadence serve`): Tidal's artists for a
   name, then one is added, and its job is polled: a lane per provider, the merge line, the discography step.
   Every name and message from a provider is put in the page as text, never as HTML. */
(function () {
  'use strict';
  var root = document.getElementById('artist-out');
  if (!root) return;
  var q = root.dataset.q, wait = document.getElementById('artist-wait');
  var LANES = [['tidal', 'Tidal'], ['mb', 'MusicBrainz'], ['ytm', 'YouTube Music']];
  var TYPES = [['album', 'Albums', true, 'albums'], ['ep', 'EPs', true, 'EPs'], ['single', 'Singles', false, 'singles'], ['compilation', 'Compilations', false, 'compilations']];
  var SRC = { tidal: 'Tidal', musicbrainz: 'MusicBrainz', ytm: 'YouTube Music' };
  var busy = false, pollGen = 0;

  function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; }
  function fold(s) {
    return (s || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/&/g, ' and ')
      .replace(/'/g, '').replace(/[^\p{L}\p{N}]+/gu, ' ').replace(/^the /, '').trim();
  }
  function call(path, body) {
    var opt = body === undefined ? { headers: { Accept: 'application/json' } }
      : { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body) };
    return fetch(path, opt).then(function (r) {
      return r.json().catch(function () { return { error: 'The server gave an answer Cadence could not read.' }; })
        .then(function (j) { return [r, j]; });
    }).catch(function () { return [null, { error: 'Could not reach Cadence.' }]; });
  }
  function gold(text) { var n = el('p', text, 'note gold notch'); n.setAttribute('role', 'alert'); return n; }

  // ---------------------------------------------------------------- the cards
  function load() {
    var known = {};   // which catalogues know a name: the type-ahead's merged artist rows, by folded name
    var cat = call('/api/suggest/catalog?kind=artist&q=' + encodeURIComponent(q)).then(function (rj) {
      ((rj[1] && rj[1].results) || []).forEach(function (r) { known[fold(r.name)] = r; });
    });
    var tidal = call('/add/artist/find', { q: q });
    Promise.all([tidal, cat]).then(function (both) {
      var r = both[0][0], j = both[0][1];
      wait.remove();
      if (!r || r.status !== 200) { root.appendChild(gold(r && r.status === 503 && j.error ? j.error : (j.error || 'Tidal did not answer. Try again in a moment.'))); return; }
      var rows = j.results || [];
      if (!rows.length) { root.appendChild(el('p', 'Nobody by that name on Tidal. Cadence adds artists from Tidal first; MusicBrainz and YouTube Music then fill in the rest of the discography.', 'note notch')); return; }
      var grid = el('div', null, 'grid');
      rows.forEach(function (a) { grid.appendChild(card(a, known[fold(a.name)])); });
      root.appendChild(grid);
    });
  }

  function card(a, seen) {
    var c = el('article', null, 'card notch bevel artistcard addcard');
    c.appendChild(el('span', 'ARTIST', 'tag'));
    c.appendChild(el('h3', a.name));
    var chips = el('div', null, 'chips');
    chips.appendChild(el('span', 'Tidal', 'qchip q-ok'));
    ((seen && seen.sources) || []).forEach(function (s) { if (s !== 'tidal' && SRC[s]) chips.appendChild(el('span', SRC[s], 'qchip')); });
    c.appendChild(chips);
    if (seen && seen.detail) c.appendChild(el('p', seen.detail, 'label'));
    if (a.artist_id && !a.needs_sync) {
      var lib = el('a', 'Already in your library', 'chip notch act'); lib.href = '/artist/' + a.artist_id;
      c.appendChild(lib);
      return c;
    }
    var open = el('button', a.needs_sync ? 'Finish adding' : 'Add this artist', 'chip notch act'); open.type = 'button';
    open.addEventListener('click', function () { open.remove(); c.appendChild(panel(a, c)); });
    c.appendChild(open);
    return c;
  }

  // ---------------------------------------------------------------- the add panel (the discography box)
  function panel(a, c) {
    var p = el('form', null, 'addpanel');
    var box = el('label', null, 'discog-box'), cb = el('input'); cb.type = 'checkbox'; cb.checked = true;
    box.appendChild(cb); box.appendChild(document.createTextNode('Start getting their discography'));
    p.appendChild(box);
    var row = el('div', null, 'chips typechips'); row.setAttribute('role', 'group'); row.setAttribute('aria-label', 'What to get');
    var picked = {};
    TYPES.forEach(function (t) {
      picked[t[0]] = t[2];
      var b = el('button', t[1], 'chip notch'); b.type = 'button'; b.setAttribute('aria-pressed', String(t[2]));
      b.addEventListener('click', function () { picked[t[0]] = !picked[t[0]]; b.setAttribute('aria-pressed', String(picked[t[0]])); sync(); });
      row.appendChild(b);
    });
    p.appendChild(row);
    var hint = el('p', null, 'addhint');
    var go = el('button', null, 'btn notch bevel press'); go.type = 'submit';
    function chosen() { return TYPES.filter(function (t) { return picked[t[0]]; }).map(function (t) { return t[0]; }); }
    function sync() {
      row.hidden = !cb.checked;
      var none = cb.checked && !chosen().length;
      go.disabled = none;
      go.textContent = cb.checked ? 'Add artist and get ' + (chosen().length ? names(chosen()) : 'nothing yet') : 'Add artist';
      hint.textContent = cb.checked
        ? 'Their releases from Tidal, MusicBrainz and YouTube Music are listed, and what Tidal has goes into the download line. Anything without a clean, complete lossless copy waits as “Needs you”.'
        : 'Their releases from Tidal, MusicBrainz and YouTube Music are listed, and nothing downloads until you ask.';
    }
    function names(list) {
      var w = list.map(function (k) { return TYPES.filter(function (t) { return t[0] === k; })[0][3]; });
      return w.length > 1 ? w.slice(0, -1).join(', ') + ' and ' + w[w.length - 1] : w[0];
    }
    cb.addEventListener('change', sync); sync();
    p.appendChild(hint); p.appendChild(go);
    p.addEventListener('submit', function (e) {
      e.preventDefault();
      if (busy) return;
      var body = { tidal_id: a.tidal_id };
      if (cb.checked) { body.discography = true; body.types = chosen(); }
      start(a, c, p, body);
    });
    return p;
  }

  // ---------------------------------------------------------------- the progress card
  function start(a, c, p, body) {
    busy = true; p.querySelectorAll('button,input').forEach(function (x) { x.disabled = true; });
    var prog = el('div', null, 'addprog'); c.appendChild(prog);
    prog.appendChild(el('p', 'Adding ' + a.name + '…', 'addhint'));
    call('/add/artist/start', body).then(function (rj) {
      var r = rj[0], j = rj[1];
      if (r && r.status === 202) { watch(j.job, prog, a); return; }
      busy = false; p.querySelectorAll('button,input').forEach(function (x) { x.disabled = false; });
      prog.remove();
      c.appendChild(gold(j.error || 'That artist could not be added.'));
    });
  }

  function watch(id, prog, a) {
    var gen = ++pollGen, fails = 0;
    (function tick() {
      if (gen !== pollGen) return;
      call('/add/artist/job/' + id).then(function (rj) {
        if (gen !== pollGen) return;
        var r = rj[0], j = rj[1];
        if (!r || r.status >= 500) { fails++; if (fails > 8) { busy = false; prog.appendChild(gold('Lost touch with Cadence. The artist may still be adding: look on the Activity page.')); return; } setTimeout(tick, 2000); return; }
        fails = 0;
        render(prog, j, a);
        if (j.state === 'starting' || j.state === 'running') setTimeout(tick, 1200); else busy = false;
      });
    })();
  }

  function laneText(l) {
    switch (l.state) {
      case 'waiting': return ['waiting', ''];
      case 'running': return ['asking…', ''];
      case 'ok': return [l.count != null ? l.count + ' release' + (l.count === 1 ? '' : 's') : 'done', 'ok'];
      case 'error': return ['didn’t answer' + (l.error ? ' (' + l.error + ')' : ''), 'bad'];
      case 'none': return ['no artist by that name', 'bad'];
      case 'ambiguous': return ['several artists share the name: pick one on the artist page', 'bad'];
      case 'off': return ['not used', ''];
      default: return [l.state, ''];
    }
  }

  function render(prog, j, a) {
    prog.replaceChildren();
    var ul = el('ul', null, 'lanes');
    LANES.forEach(function (ln) {
      var l = j.lanes && j.lanes[ln[0]]; if (!l) return;
      var t = laneText(l), li = el('li', null, 'lane ' + t[1]);
      li.appendChild(el('span', ln[1], 'lane-name')); li.appendChild(el('span', t[0], 'lane-state'));
      ul.appendChild(li);
    });
    prog.appendChild(ul);
    if (j.merge) prog.appendChild(el('p', j.merge.joined + ' listings matched releases Tidal has; ' + j.merge.new + ' more only the others know' + (j.merge.left_out ? '; ' + j.merge.left_out + ' left out (compilations and the like)' : '') + '.', 'addhint'));
    var d = j.discography;
    if (d && d.state === 'queued') prog.appendChild(el('p', 'Queued ' + (d.releases != null ? d.releases + ' release' + (d.releases === 1 ? '' : 's') + ', ' + d.tracks + ' track' + (d.tracks === 1 ? '' : 's') : 'their discography') + (d.position ? ' (#' + d.position + ' in line)' : '') + '. Watch it in the downloads strip.', 'label'));
    else if (d && d.state === 'not_queued') prog.appendChild(gold('They’re added, but the downloads weren’t queued: ' + (d.reason || 'unknown reason') + ' You can queue them from the artist page.'));
    else if (d && d.state === 'waiting') prog.appendChild(el('p', 'Then their discography goes into the download line…', 'addhint'));
    if (j.state === 'paused') prog.appendChild(gold('Tidal is resting' + (j.until ? ' until ' + j.until : '') + '. They’re in the library; the rest finishes on the next sync.'));
    if (j.state === 'failed') prog.appendChild(gold('That did not finish: ' + (j.error || 'unknown error')));
    if (j.state === 'done') {
      prog.appendChild(el('p', j.summary || 'Added.', 'addhint'));
      var open = el('a', 'Open ' + a.name, 'btn notch bevel press'); open.href = '/artist/' + j.artist_id; prog.appendChild(open);
    }
  }

  load();
})();
