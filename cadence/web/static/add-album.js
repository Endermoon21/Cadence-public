/* The album page of Add: find copies of one album and get one. Everything goes through this site's /add/find/* forwards
   (the web server adds the key and passes it on to `cadence serve`): a search job is started and polled; its folders
   (Soulseek, scored against the catalogues' tracklists) become cards; "Get this album" asks for a preview, which is shown
   in a confirm panel; only "Confirm and download" queues the download, whose progress is then shown at the top.
   Every peer name, folder and file name is put in the page as text, never as HTML. */
(function () {
  'use strict';
  var root = document.getElementById('finder-out');
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var ask = { artist: root.dataset.artist, album: root.dataset.album, q: root.dataset.q };
  var SRC = { soulseek: 'Soulseek', tidal: 'Tidal', ytm: 'YouTube Music', musicbrainz: 'MusicBrainz' };
  var searchJob = null, finalKeys = [], cards = new Map(), previewSeq = 0, busyGet = false, tidalCard = null;

  function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; }
  function human(b) { var u = ['B', 'KiB', 'MiB', 'GiB']; for (var i = 0; i < u.length; i++) { if (b < 1024 || i === 3) return i ? b.toFixed(1) + ' ' + u[i] : b + ' B'; b /= 1024; } }
  function mmss(s) { return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); }
  function say(t) { var e = $('find-err'); e.textContent = t || ''; e.hidden = !t; }
  function call(path, body) {
    var opt = body === undefined ? { headers: { Accept: 'application/json' } }
      : { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body) };
    return fetch(path, opt).then(function (r) {
      return r.json().catch(function () { return { error: 'The server gave an answer Cadence could not read.' }; })
        .then(function (j) { return [r, j]; });
    }).catch(function () { return [null, { error: 'Could not reach Cadence.' }]; });
  }

  // ---------------------------------------------------------------- the search
  function start(fresh, waited) {
    say('');
    var body = ask.artist && ask.album ? { artist: ask.artist, album: ask.album } : { q: ask.q };
    if (fresh) body.fresh = true;
    status('Looking on Soulseek and checking each folder against the album’s real tracklist…', true);
    call('/add/find/search', body).then(function (rj) {
      var r = rj[0], j = rj[1];
      if (r && r.status === 202) { searchJob = null; finalKeys = []; watch(j.job, 700); return; }
      if (r && r.status === 409 && (waited || 0) < 40) {   // one search at a time on the server: wait for the other one
        status('Another search is running on the server. This one starts when it ends…', true);
        setTimeout(function () { start(fresh, (waited || 0) + 1); }, 3000); return;
      }
      status('', false); say(j.error || 'The search could not start.');
    });
  }

  var pollGen = 0;
  function watch(id, every) {
    var gen = ++pollGen, fails = 0;
    (function tick() {
      if (gen !== pollGen) return;
      call('/add/find/job/' + id).then(function (rj) {
        if (gen !== pollGen) return;
        var r = rj[0], j = rj[1];
        if (!r || r.status >= 500) { fails++; setTimeout(tick, Math.min(15000, every * Math.pow(2, fails))); return; }
        fails = 0;
        if (r.status === 404) { status('', false); say(j.error || 'That search is gone. Search again.'); return; }
        var busy = j.state === 'starting' || j.state === 'running' || j.state === 'queued';
        if (j.kind === 'get') { showGet(j); if (busy) setTimeout(tick, 1500); return; }
        if (busy) { if (j.partial) render(j.partial, false); setTimeout(tick, every); return; }
        if (j.state === 'done') { searchJob = id; render(j.result, true); }
        else { status('', false); say('The search failed: ' + (j.error || 'unknown error')); }
      });
    })();
  }

  function status(text, spinning) {
    var s = $('find-status'); s.textContent = '';
    if (spinning) s.appendChild(el('span', null, 'sg-dots'));
    if (text) s.appendChild(document.createTextNode(text));
    s.hidden = !text;
  }

  // ---------------------------------------------------------------- folders as cards
  function reason(f, sl) {
    if (sl.state !== 'ok') return 'Soulseek is off right now.';
    if (!f.lossless) return 'Lossy files: Cadence only takes lossless.';
    if (f.flac === false) return 'Only FLAC is imported (this folder has ' + f.extensions.join('/').toUpperCase() + ').';
    if (f.total == null) return 'No catalogue identified the album, so this folder cannot be checked.';
    if (f.total && f.matched / f.total < 0.5) return 'Only ' + f.matched + ' of ' + f.total + ' tracks match.';
    return '';
  }
  function quality(f) {
    var ext = f.extensions.join(' / ').toUpperCase();
    if (f.lossless && f.bit_depth) return ext + ' ' + f.bit_depth + '/' + (f.sample_rate ? +(f.sample_rate / 1000).toFixed(1) : '?');
    return f.bitrate ? ext + ' ' + f.bitrate + 'k' : ext;
  }
  function details(title, items) {
    var d = el('details', null, 'copy-more'), ul = el('ul');
    d.appendChild(el('summary', title));
    items.slice(0, 60).forEach(function (t) { ul.appendChild(el('li', t)); });
    if (items.length > 60) ul.appendChild(el('li', '… and ' + (items.length - 60) + ' more'));
    d.appendChild(ul); return d;
  }
  function makeCard() {
    var c = { el: el('article', null, 'copy notch bevel') };
    c.head = el('div', null, 'copy-head'); c.best = el('span', 'Best copy', 'badge notch bevel b-owned'); c.best.hidden = true;
    c.peer = el('b', null, 'copy-peer'); c.path = el('span', null, 'copy-path');
    c.head.appendChild(c.best); c.head.appendChild(c.peer); c.head.appendChild(c.path);
    c.fit = el('div', null, 'copy-fit'); c.meter = el('div', null, 'meter'); c.fill = el('i'); c.meter.appendChild(c.fill);
    c.n = el('span', null, 'copy-n'); c.fit.appendChild(c.meter); c.fit.appendChild(c.n);
    c.chips = el('div', null, 'chips copy-chips'); c.lists = el('div', null, 'copy-lists');
    c.acts = el('div', null, 'copy-acts'); c.btn = el('button', 'Get this album', 'btn notch bevel press'); c.btn.type = 'button';
    c.why = el('span', null, 'copy-why'); c.acts.appendChild(c.btn); c.acts.appendChild(c.why);
    c.box = el('div', null, 'copy-confirm');
    [c.head, c.fit, c.chips, c.lists, c.acts, c.box].forEach(function (x) { c.el.appendChild(x); });
    c.btn.addEventListener('click', function () {
      var i = finalKeys.indexOf(c.key); if (i < 0) return;
      c.btn.disabled = true; preview(i, c, null, false).then(function () { c.btn.disabled = false; });
    });
    return c;
  }
  function updateCard(c, f, sl, final, best) {
    c.key = f.peer + '|' + f.folder;
    c.peer.textContent = f.peer; c.path.textContent = f.folder || '(top level)';
    var known = f.total != null, frac = known && f.total ? Math.min(1, f.matched / f.total) : 0;
    c.meter.className = 'meter' + (known && frac < 1 ? ' over' : '') + (!known && !final ? ' indet' : '');
    c.fill.style.width = known ? Math.round(100 * frac) + '%' : '';
    c.n.textContent = known ? f.matched + ' of ' + f.total + ' tracks' : (!final && f.checking ? 'checking…'
      : f.files + ' file' + (f.files === 1 ? '' : 's') + ', completeness unknown');
    var chips = [[quality(f), f.lossless ? 'q-ok' : 'q-lossy'], [f.files + ' file' + (f.files === 1 ? '' : 's'), ''], [human(f.size), ''],
      [f.free_slot ? 'Free slot' : 'Queue ' + f.queue, f.free_slot ? 'q-ok2' : 'q-off'], [Math.round(f.speed / 1024) + ' KiB/s', 'q-off']];
    var nd = Array.isArray(f.discs) ? f.discs.length : +f.discs || 0; if (nd > 1) chips.push([nd + ' discs', '']);
    if (f.small_by_name) chips.push(['Small release, matched by name', 'q-off']);
    var sig = JSON.stringify(chips);
    if (c.chips.dataset.sig !== sig) {
      c.chips.dataset.sig = sig; c.chips.textContent = '';
      chips.forEach(function (x) { c.chips.appendChild(el('span', x[0], 'qchip notch ' + x[1])); });
    }
    var lsig = (known ? f.unmatched_tracks.length : -1) + '|' + f.unmatched_files.length + '|' + f.tracks.length;
    if (c.lists.dataset.sig !== lsig) {
      c.lists.dataset.sig = lsig; c.lists.textContent = '';
      if (known && f.unmatched_tracks.length) c.lists.appendChild(details('Missing from this folder (' + f.unmatched_tracks.length + ')', f.unmatched_tracks));
      if (f.unmatched_files.length) c.lists.appendChild(details('Files that match no track (' + f.unmatched_files.length + ')', f.unmatched_files));
      c.lists.appendChild(details('All files (' + f.tracks.length + ')', f.tracks.map(function (t) { return t.name + (t.length ? '  ·  ' + mmss(t.length) : ''); })));
    }
    var why = final ? reason(f, sl) : '';
    if (why.indexOf('tracks match') >= 0) why += ' Is the album a different release? Pick it under “Tracklists from the catalogues” below.';
    c.btn.disabled = !final || !!why || busyGet;
    c.why.textContent = !final ? 'Still checking the catalogues…' : why;
    c.el.classList.toggle('best', !!best); c.best.hidden = !best;
    c.el.classList.toggle('dim', final && !!why);
  }

  function render(res, final) {
    var sl = res.soulseek, cat = res.catalog, prog = res.progress || { sources: {} };
    // sources as chips: searching / ok / off
    var row = $('srcchips'); row.textContent = '';
    var names = ['soulseek'].concat(Object.keys(cat.sources).concat(Object.keys(prog.sources || {})).filter(function (n, i, a) { return n !== 'soulseek' && a.indexOf(n) === i; }));
    names.forEach(function (n) {
      var running = !final && (prog.sources || {})[n] === 'running', s = n === 'soulseek' ? { state: sl.state, message: sl.message } : cat.sources[n];
      var ok = s && s.state === 'ok', txt = (SRC[n] || n) + (running ? ' …' : ok ? ' ✓' : s ? ' · ' + s.state : ' …');
      var chip = el('span', txt, 'srcchip notch' + (running ? ' run' : ok ? ' ok' : s ? ' off' : ' run'));
      if (s && s.message) chip.title = s.message;
      row.appendChild(chip);
    });
    var box = $('folders'), seen = new Set(), bestDone = false;
    sl.folders.forEach(function (f, i) {
      var k = f.peer + '|' + f.folder; seen.add(k);
      var c = cards.get(k); if (!c) { c = makeCard(); cards.set(k, c); }
      var best = final && !bestDone && !reason(f, sl) && f.total && f.matched === f.total;
      if (best) bestDone = true;
      updateCard(c, f, sl, final, best);
      if (box.children[i] !== c.el) box.insertBefore(c.el, box.children[i] || null);
    });
    cards.forEach(function (c, k) { if (!seen.has(k)) { c.el.remove(); cards.delete(k); } });
    if (final) finalKeys = sl.folders.map(function (f) { return f.peer + '|' + f.folder; });
    tidalOffer(res, final);
    var n = $('copies-n'); n.textContent = sl.folders.length; n.hidden = !sl.folders.length;

    if (!final) status('Looking on Soulseek and checking each folder against the album’s real tracklist… ' +
      (prog.elapsed !== undefined ? Math.round(prog.elapsed) + ' s' : ''), true);
    else {
      var msgs = [];
      if (res.cached) msgs.push('These results are from ' + Math.max(1, Math.round(res.cached.age_s / 60)) + ' min ago.');
      if (sl.partial) msgs.push('Soulseek hit its time limit before it was done, so there may be more copies.');
      if (sl.state === 'ok' && !sl.folders.length) msgs.push('No folder on Soulseek has this album (' + sl.found + ' looked at). Try fewer words or another spelling.');
      if (sl.state !== 'ok' && sl.message) msgs.push(sl.message);
      status(msgs.join(' '), false);
      var s = $('find-status');
      if (res.cached || sl.partial || !sl.folders.length) {
        var again = el('button', 'Search again', 'chip notch'); again.type = 'button';
        again.addEventListener('click', function () { start(true); });
        s.appendChild(document.createTextNode(' ')); s.appendChild(again); s.hidden = false;
      }
    }
    // the catalogues' tracklists, collapsed
    var cl = $('catlist'), csig = cat.candidates.map(function (c) { return c.source + c.ref + c.tracks.length; }).join(',') + '|' + (cat.pinned == null ? '' : cat.pinned);
    if (cl.dataset.sig !== csig) {
      cl.dataset.sig = csig; cl.textContent = '';
      cat.candidates.forEach(function (c) {
        var d = el('div', null, 'cand notch' + (c.idx === cat.pinned ? ' pinned' : '')), h = el('div', null, 'copy-head');
        h.appendChild(el('b', c.artist + ' – ' + c.title, 'copy-peer'));
        h.appendChild(el('span', [SRC[c.source] || c.source, c.year, c.type, c.tracks.length ? c.tracks.length + ' tracks' : 'tracklist not fetched'].filter(Boolean).join(' · '), 'copy-path'));
        d.appendChild(h);
        var pick = el('button', c.idx === cat.pinned ? 'The folders are checked against this release' : 'Check the folders against this release', 'chip notch');
        pick.type = 'button'; pick.disabled = c.idx === cat.pinned || busyGet; pick.className += ' cand-pick';
        pick.addEventListener('click', function () { pin(c.idx, pick); });
        d.appendChild(pick);
        if (c.tracks.length) {
          var ol = el('ol');
          c.tracks.slice(0, 80).forEach(function (t) { ol.appendChild(el('li', t.title + (t.seconds ? '  (' + mmss(t.seconds) + ')' : ''))); });
          d.appendChild(ol);
        }
        cl.appendChild(d);
      });
      $('cat-n').textContent = cat.candidates.length; $('catlists').hidden = !cat.candidates.length;
    }
    var t = res.timings;
    $('timings').textContent = t ? 'Took ' + t.total.toFixed(1) + ' s' : '';
  }

  // Compare every folder with one catalogue release the owner chose (the search only read the best fits' tracklists).
  function pin(idx, btn) {
    if (searchJob == null) return;
    say(''); btn.disabled = true;
    status('Reading that release’s tracklist and checking every folder against it…', true);
    call('/add/find/candidate', { job: searchJob, candidate: idx }).then(function (rj) {
      status('', false);
      if (rj[0] && rj[0].ok && rj[1].result) { previewSeq++; cards.forEach(function (x) { x.box.textContent = ''; }); render(rj[1].result, true); return; }
      btn.disabled = false; say(rj[1].error || 'Could not check the folders against that release.');
    });
  }

  // ---------------------------------------------------------------- Tidal, when Soulseek has no usable copy
  // The Tidal releases the search read the tracklist of (the server keeps the data the ledger needs; only the number goes back).
  function tidalReleases(cat) {
    return (cat.eligible || []).map(function (i) { return cat.candidates[i]; })
      .filter(function (c) { return c && c.source === 'tidal' && c.dto && c.tracks.length; })
      .sort(function (a, b) { return b.score - a.score; });
  }
  function tidalOffer(res, final) {
    var box = $('tidalbox'); if (!box) return;
    var sl = res.soulseek, usable = sl.folders.some(function (f) { return !reason(f, sl); }), found = final ? tidalReleases(res.catalog) : [];
    if (!final || usable || !found.length) { box.textContent = ''; tidalCard = null; return; }
    var best = found[0], sig = found.map(function (c) { return c.idx; }).join(',');
    if (tidalCard && tidalCard.sig === sig) { tidalCard.btn.disabled = busyGet; return; }
    box.textContent = '';
    var c = { sig: sig, el: el('article', null, 'copy notch bevel best') };
    var head = el('div', null, 'copy-head'), why = sl.state !== 'ok' ? 'Soulseek is off right now' : sl.folders.length
      ? 'Soulseek has no folder that can be used' : 'Soulseek has no copy of this album';
    head.appendChild(el('span', 'Tidal', 'badge notch bevel b-owned'));
    head.appendChild(el('b', best.artist + ' – ' + best.title, 'copy-peer'));
    head.appendChild(el('span', [best.year, best.type, best.tracks.length + ' tracks'].filter(Boolean).join(' · '), 'copy-path'));
    c.el.appendChild(head);
    c.el.appendChild(el('p', why + ', but Tidal has this album. Cadence can get it from Tidal instead: lossless where Tidal serves it lossless.', 'copy-why'));
    c.box = el('div', null, 'copy-confirm');
    var acts = el('div', null, 'copy-acts'); c.btn = el('button', 'Get this album from Tidal', 'btn notch bevel press'); c.btn.type = 'button';
    c.btn.disabled = busyGet; acts.appendChild(c.btn); c.el.appendChild(acts); c.el.appendChild(c.box);
    c.btn.addEventListener('click', function () { c.btn.disabled = true; tidalPreview(c, best.idx).then(function () { c.btn.disabled = busyGet; }); });
    box.appendChild(c.el); tidalCard = c;
  }
  function tidalPreview(c, cand) {
    var my = ++previewSeq;
    c.box.textContent = ''; c.box.appendChild(el('p', 'Checking what would happen…', 'label asking'));
    return call('/add/find/tidal-preview', { job: searchJob, candidate: cand }).then(function (rj) {
      if (my !== previewSeq) return;
      c.box.textContent = '';
      if (!rj[0] || !rj[0].ok) { c.box.appendChild(el('p', rj[1].error || 'Could not check this album.', 'note gold notch')); return; }
      tidalPanel(c, rj[1]);
    });
  }
  function tidalPanel(c, pv) {
    var d = el('div', null, 'confirm notch bevel');
    d.setAttribute('role', 'group'); d.setAttribute('aria-label', 'Check before downloading');
    d.appendChild(el('h3', 'Check before downloading from Tidal'));
    if (pv.identities.length > 1) {
      var lab = el('label', 'Which Tidal release?', 'label'), sel = el('select'); sel.id = 'tidal-ident'; lab.htmlFor = sel.id;
      pv.identities.forEach(function (x) {
        var o = el('option', x.artist + ' – ' + x.title + (x.year ? ' (' + x.year + ')' : '') + ' · ' + x.tracks + ' tracks');
        o.value = String(x.idx); if (x.idx === pv.identity.idx) o.selected = true; sel.appendChild(o);
      });
      sel.addEventListener('change', function () { tidalPreview(c, Number(sel.value)); });
      d.appendChild(lab); d.appendChild(sel);
    }
    var dl = el('dl', null, 'kv');
    kv(dl, 'Artist', pv.artist.name + (pv.artist.new ? ' (new in your library)' : ' (already in your library)'));
    kv(dl, 'Goes to', pv.destination + '/');
    kv(dl, 'To get', pv.files + ' track' + (pv.files === 1 ? '' : 's') + ', about ' + human(pv.size) + (pv.free !== null ? ' (' + human(pv.free) + ' free)' : ''));
    d.appendChild(dl);
    var multi = pv.tracks.some(function (x) { return x.disc > 1; }), ol = el('ul', null, 'pvtracks');
    var WORD = { download: 'Gets', owned: 'Have it', exists: 'Have it' };
    pv.tracks.forEach(function (t) {
      var li = el('li', null, 'st-' + (t.status === 'download' ? 'download' : 'exists'));
      li.appendChild(el('span', (multi ? t.disc + '-' : '') + String(t.number).padStart(2, '0'), 'pvno'));
      li.appendChild(el('span', t.title, 'pvtitle'));
      li.appendChild(el('span', WORD[t.status] || t.status, 'pvst'));
      ol.appendChild(li);
    });
    d.appendChild(ol);
    if (pv.warnings.length) { var w = el('ul', null, 'pvwarn'); pv.warnings.forEach(function (x) { w.appendChild(el('li', x)); }); d.appendChild(w); }
    if (pv.refusals.length) { var n = el('ul', null, 'pvno-go'); pv.refusals.forEach(function (x) { n.appendChild(el('li', x)); }); d.appendChild(n); }
    var acts = el('div', null, 'copy-acts'), go = el('button', 'Confirm and download', 'btn notch bevel press'),
      no = el('button', 'Cancel', 'btn ghost notch bevel press');
    go.type = no.type = 'button'; go.disabled = !pv.can_execute;
    no.addEventListener('click', function () { c.box.textContent = ''; c.btn.focus(); });
    go.addEventListener('click', function () {
      go.disabled = true;
      call('/add/find/tidal-get', { job: searchJob, candidate: pv.identity.idx, confirm: true }).then(function (rj) {
        if (rj[0] && rj[0].status === 202) {
          c.box.textContent = ''; busyGet = true; c.btn.disabled = true;
          cards.forEach(function (x) { x.btn.disabled = true; });
          watch(rj[1].job, 1500); window.scrollTo({ top: 0, behavior: document.documentElement.dataset.quiet ? 'auto' : 'smooth' });
        } else { go.disabled = !pv.can_execute; c.box.insertBefore(el('p', rj[1].error || 'The download could not start.', 'note gold notch'), d); }
      });
    });
    acts.appendChild(go); acts.appendChild(no); d.appendChild(acts);
    c.box.appendChild(d);
    go.focus({ preventScroll: true }); d.scrollIntoView({ block: 'nearest', behavior: document.documentElement.dataset.quiet ? 'auto' : 'smooth' });
  }

  // ---------------------------------------------------------------- preview and confirm
  function preview(i, c, cand, override) {
    var my = ++previewSeq;
    c.box.textContent = ''; c.box.appendChild(el('p', 'Checking what would happen…', 'label asking'));
    return call('/add/find/preview', { job: searchJob, folder: i, candidate: cand, override: !!override }).then(function (rj) {
      if (my !== previewSeq) return;
      c.box.textContent = '';
      if (!rj[0] || !rj[0].ok) { c.box.appendChild(el('p', rj[1].error || 'Could not check this folder.', 'note gold notch')); return; }
      panel(i, c, rj[1], override);
    });
  }
  function kv(dl, k, v) { dl.appendChild(el('dt', k)); dl.appendChild(el('dd', v)); }
  function panel(i, c, pv, override) {
    var d = el('div', null, 'confirm notch bevel');
    d.setAttribute('role', 'group'); d.setAttribute('aria-label', 'Check before downloading');
    d.appendChild(el('h3', 'Check before downloading'));
    if (pv.identities.length > 1) {
      var lab = el('label', 'Which album is this?', 'label'), sel = el('select'); sel.id = 'ident-' + i; lab.htmlFor = sel.id;
      pv.identities.forEach(function (x) {
        var o = el('option', (SRC[x.source] || x.source) + ' · ' + x.artist + ' – ' + x.title + (x.year ? ' (' + x.year + ')' : '') + ' · ' + x.tracks + ' tracks');
        o.value = String(x.idx); if (x.idx === pv.identity.idx) o.selected = true; sel.appendChild(o);
      });
      sel.addEventListener('change', function () { preview(i, c, Number(sel.value), override); });
      d.appendChild(lab); d.appendChild(sel);
    }
    var dl = el('dl', null, 'kv');
    kv(dl, 'Artist', pv.artist.name + (pv.artist.new ? ' (new in your library)' : ' (already in your library)'));
    kv(dl, 'Goes to', pv.destination + '/');
    kv(dl, 'Size', pv.files + ' file' + (pv.files === 1 ? '' : 's') + ', ' + human(pv.size) + (pv.free !== null ? ' (' + human(pv.free) + ' free)' : ''));
    d.appendChild(dl);
    var multi = pv.tracks.some(function (x) { return x.disc > 1; }), ol = el('ul', null, 'pvtracks');
    var WORD = { download: 'Gets', exists: 'Have it', missing: 'Not in folder' };
    pv.tracks.forEach(function (t) {
      var li = el('li', null, 'st-' + t.status);
      li.appendChild(el('span', (multi ? t.disc + '-' : '') + String(t.number).padStart(2, '0'), 'pvno'));
      li.appendChild(el('span', t.title, 'pvtitle'));
      li.appendChild(el('span', WORD[t.status] || t.status, 'pvst'));
      if (t.file) li.title = t.file;
      ol.appendChild(li);
    });
    d.appendChild(ol);
    if (pv.unmatched_files.length) d.appendChild(details('Files that will not be imported (' + pv.unmatched_files.length + ')', pv.unmatched_files));
    if (pv.warnings.length) { var w = el('ul', null, 'pvwarn'); pv.warnings.forEach(function (x) { w.appendChild(el('li', x)); }); d.appendChild(w); }
    if (pv.refusals.length) { var n = el('ul', null, 'pvno-go'); pv.refusals.forEach(function (x) { n.appendChild(el('li', x)); }); d.appendChild(n); }
    if (override || pv.refusals.some(function (x) { return x.indexOf('override') >= 0; })) {
      var l = el('label', null, 'pvover'), cb = el('input'); cb.type = 'checkbox'; cb.checked = !!override;
      cb.addEventListener('change', function () { preview(i, c, pv.identity.idx, cb.checked); });
      l.appendChild(cb); l.appendChild(el('span', 'Take this large folder anyway')); d.appendChild(l);
    }
    var acts = el('div', null, 'copy-acts'), go = el('button', 'Confirm and download', 'btn notch bevel press'),
      no = el('button', 'Cancel', 'btn ghost notch bevel press');
    go.type = no.type = 'button'; go.disabled = !pv.can_execute;
    no.addEventListener('click', function () { c.box.textContent = ''; c.btn.focus(); });
    go.addEventListener('click', function () {
      go.disabled = true;
      call('/add/find/get', { job: searchJob, folder: i, candidate: pv.identity.idx, override: !!override, confirm: true }).then(function (rj) {
        if (rj[0] && rj[0].status === 202) {
          c.box.textContent = ''; busyGet = true;
          cards.forEach(function (x) { x.btn.disabled = true; });
          watch(rj[1].job, 1500); window.scrollTo({ top: 0, behavior: document.documentElement.dataset.quiet ? 'auto' : 'smooth' });
        } else { go.disabled = !pv.can_execute; c.box.insertBefore(el('p', rj[1].error || 'The download could not start.', 'note gold notch'), d); }
      });
    });
    acts.appendChild(go); acts.appendChild(no); d.appendChild(acts);
    c.box.appendChild(d);
    go.focus({ preventScroll: true }); d.scrollIntoView({ block: 'nearest', behavior: document.documentElement.dataset.quiet ? 'auto' : 'smooth' });
  }

  // ---------------------------------------------------------------- the download's progress
  var gui = null;
  function ensureGet() {
    if (gui) return gui;
    var w = el('section', null, 'getprog notch bevel'), big = el('h2', null, 'getbig'), meter = el('div', null, 'meter run'), fill = el('i'),
      cur = el('p', null, 'getcur'), more = el('p', null, 'getcur'), acts = el('div', null, 'copy-acts'),
      cancel = el('button', 'Cancel download', 'btn ghost notch bevel press'), open = el('a', 'Open the album', 'btn notch bevel press');
    w.setAttribute('aria-label', 'Download'); meter.appendChild(fill); cancel.type = 'button'; open.hidden = true;
    acts.appendChild(open); acts.appendChild(cancel);
    [big, meter, cur, more, acts].forEach(function (x) { w.appendChild(x); });
    $('getbox').appendChild(w);
    gui = { w: w, big: big, meter: meter, fill: fill, cur: cur, more: more, cancel: cancel, open: open, row: null, asked: false };
    cancel.addEventListener('click', function () {
      if (!gui.row) return; cancel.disabled = true; gui.asked = true; gui.cur.textContent = 'Cancelling…';
      call('/add/jobs/cancel', { job: gui.row }).then(function (rj) {
        if (rj[0] && (rj[0].ok || rj[0].status === 404)) return;
        gui.asked = false; cancel.disabled = false; say(rj[1].error || 'Could not cancel.');
      });
    });
    return gui;
  }
  function showGet(j) {
    var u = ensureGet(), queued = j.state === 'queued', live = queued || j.state === 'starting' || j.state === 'running',
      s = j.summary || {}, p = j.progress || { done: 0, total: 0, current: '' };
    var failed = j.state === 'failed' || (j.state === 'done' && (s.placed === 0 || s.stopped || s.unrecorded > 0)), ok = j.state === 'done' && !failed;
    u.row = j.job_row || null; u.cancel.hidden = !live || !u.row; u.cancel.disabled = u.asked;
    u.w.className = 'getprog notch bevel' + (ok ? ' ok' : failed || j.state === 'cancelled' ? ' failed' : '');
    u.more.textContent = '';
    if (queued) {
      u.big.textContent = 'Waiting to get “' + j.query + '”'; u.meter.className = 'meter'; u.fill.style.width = '0';
      u.cur.textContent = u.asked ? 'Cancelling…' : j.position > 0 ? j.position + ' download' + (j.position === 1 ? '' : 's') + ' ahead in line' : 'Starting next';
      return;
    }
    if (live) {
      var frac = p.total ? Math.min(1, p.done / p.total) : null;
      u.big.textContent = j.waiting ? 'Waiting for another download to finish…' : 'Getting “' + j.query + '”';
      u.meter.className = 'meter' + (frac === null ? ' indet' : ' run'); u.fill.style.width = frac === null ? '' : Math.round(100 * frac) + '%';
      u.cur.textContent = u.asked ? 'Cancelling…' : p.total ? p.done + ' of ' + p.total + (p.current ? ' · ' + String(p.current).replace(/\\/g, '/').split('/').pop() : '') : 'Starting…';
      u.more.textContent = 'You can leave this page: the download goes on on the server, and Add shows it at the top.';
      return;
    }
    busyGet = false; u.meter.className = 'meter'; u.fill.style.width = ok ? '100%' : u.fill.style.width;
    cards.forEach(function (c) { c.btn.disabled = !!c.why.textContent; });
    if (tidalCard) tidalCard.btn.disabled = false;
    if (j.state === 'cancelled') { u.big.textContent = 'Cancelled'; u.cur.textContent = j.kept ? j.kept + ' file' + (j.kept === 1 ? '' : 's') + ' already placed stay in your library.' : 'Nothing had been placed yet.'; return; }
    if (j.state === 'failed') { u.big.textContent = 'The download stopped'; u.cur.textContent = j.error || 'unknown error'; return; }
    u.big.textContent = s.stopped ? 'Stopped: ' + s.placed + ' of ' + s.to_download + ' placed' : s.unrecorded > 0 ? s.placed + ' placed, but ' + s.unrecorded + ' not recorded'
      : s.placed === 0 ? 'Nothing was placed' : 'Done: ' + s.placed + ' of ' + s.to_download + ' file' + (s.to_download === 1 ? '' : 's') + ' placed';
    var bits = [];
    [['missed', 'missed'], ['failed', 'failed'], ['held_lossy', 'only lossy on Tidal, not placed'], ['exists', 'already there'], ['conflict', 'in the way'], ['not_in_folder', 'not in the folder']]
      .forEach(function (x) { if (s[x[0]]) bits.push(s[x[0]] + ' ' + x[1]); });
    if (s.flagged) bits.push(s.flagged + ' kept with a high-frequency roll-off (old master or lossy source)');
    u.cur.textContent = bits.join(' · ');
    if (s.not_in_folder || s.missed) u.more.textContent = s.stopped_reason === 'paused' ? 'Tidal asked Cadence to slow down. Get the album again later: tracks already placed are kept.' : 'A normal fetch can complete what is missing.';
    var at = failed && Array.isArray(s.attempts) ? s.attempts : [];
    if (at.length) u.more.textContent = 'Tried ' + at.map(function (x) { return x.peer + ': ' + (x.why || 'nothing usable'); }).join('; ');
    if (s.release_id) { u.open.href = '/album/' + s.release_id; u.open.hidden = false; }
  }

  start(false);
})();
