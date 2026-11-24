// Player page: tick an artist or album and see the card meter move. The page is complete without this file (it
// shows the picks read-only); with it the boxes save through POST /player/pick and the answer repaints the page.
(function () {
  var root = document.querySelector('[data-player]'); if (!root) return;
  var $ = function (s, r) { return (r || root).querySelector(s); };
  var $$ = function (s, r) { return [].slice.call((r || root).querySelectorAll(s)); };
  var S; try { S = JSON.parse(document.getElementById('player-state').textContent); } catch (e) { return; }
  var show = 'all', busy = false;
  var plural = function (n, w) { return n + ' ' + w + (n === 1 ? '' : 's'); };

  function badge(cls, text, bevel) { return '<span class="badge notch ' + (bevel ? 'bevel ' : '') + cls + '">' + text + '</span>'; }
  function paint() {
    var byName = {};
    S.artists.forEach(function (a) { byName[a.name] = a; });
    $$('details[data-artist]').forEach(function (d) {
      var a = byName[d.dataset.artist]; if (!a) return;
      var box = $('input[data-scope=artist]', d);
      box.checked = a.check === 'all'; box.indeterminate = a.check === 'some';
      $('[data-abadge]', d).innerHTML = a.wont ? badge('b-lossy', a.wont + " won't fit") : a.on ? badge('b-card', a.on + ' on card', true) : '';
      var rows = {}; a.albums.forEach(function (r) { rows[r.key] = r; });
      $$('li', d).forEach(function (li) {
        var cb = $('input', li), r = rows[cb.dataset.key]; if (!r) return;
        li.dataset.state = r.state; cb.checked = r.state !== 'off';
        $('[data-bbadge]', li).innerHTML = (r.state === 'on' ? badge('b-card', 'On card', true) : r.state === 'wont' ? badge('b-lossy', "Won't fit") : '<span class="off">Not picked</span>') +
          (r.lossy ? ' ' + badge('b-unknown', r.lossy + ' lossy') : '');
      });
    });
    $$('[data-f=used]').forEach(function (n) { n.textContent = S.used; });
    $$('[data-f=cap]').forEach(function (n) { n.textContent = S.cap; });
    $('[data-f=tracks]').textContent = S.tracks + ' of ' + S.max_tracks + ' tracks the player can hold';
    $('[data-f=albums]').textContent = plural(S.albums_on, 'album') + ' on the card';
    $('[data-f=albums2]').textContent = S.albums_on + ' on the card';
    $('[data-f=wonth]').textContent = plural(S.albums_wont, 'ticked album') + " won't fit";
    $('[data-f=line]').textContent = S.albums_wont ? plural(S.albums_wont, 'ticked album') + " won't fit. Untick some, or the smallest ones will still get a turn." :
      S.albums_on ? 'Everything you ticked fits' + (S.free ? ', with ' + S.free + ' to spare' : '') + '.' : 'Nothing ticked yet. Tick an artist or an album below.';
    var m = $('[data-meter]'); m.firstElementChild.style.width = S.pct + '%'; m.classList.toggle('over', S.albums_wont > 0);
    m.setAttribute('aria-valuenow', S.bytes); m.setAttribute('aria-valuetext', S.used + ' of ' + S.cap);
    var t = $('[data-tmeter]'); t.firstElementChild.style.width = S.tracks_pct + '%'; t.setAttribute('aria-valuenow', S.tracks);
    $('[data-wont]').hidden = !S.albums_wont;
    filter();
  }

  function filter() {
    var q = ($('[data-plq]').value || '').toLowerCase(), shown = 0;
    $$('details[data-artist]').forEach(function (d) {
      var any = false;
      $$('li', d).forEach(function (li) {
        var ok = show === 'all' || li.dataset.state === show || (show === 'lossy' && +li.dataset.lossy > 0);
        li.hidden = !ok; any = any || ok;
      });
      var hit = any && (!q || d.dataset.artist.toLowerCase().indexOf(q) > -1);
      d.hidden = !hit; if (hit) shown++;
      if (show !== 'all' && hit) d.open = true;
    });
    $$('[data-show]').forEach(function (b) { if (b.classList.contains('js-only')) b.setAttribute('aria-pressed', b.dataset.show === show ? 'true' : 'false'); });
    var c = $('[data-count]'); if (c) c.textContent = plural(shown, 'artist');
    $('[data-none]').hidden = shown > 0;
  }

  function say(msg) { var e = $('[data-err]'); e.textContent = msg || ''; e.hidden = !msg; }

  root.addEventListener('change', function (e) {
    var b = e.target; if (!b.matches || !b.matches('input[type=checkbox][data-scope]')) return;
    if (busy) { b.checked = !b.checked; return; }
    busy = true; say('');
    fetch('/player/pick', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scope: b.dataset.scope, key: b.dataset.key, mode: b.checked ? 'include' : 'exclude' }) })
      .then(function (r) { return r.json().catch(function () { return { error: 'no answer' }; }).then(function (j) { return [r, j]; }); })
      .then(function (x) { if (x[0].ok) S = x[1]; else say((x[1] && x[1].error) || 'That did not save.'); paint(); })
      .catch(function () { say('Could not reach Cadence. Nothing was saved.'); paint(); })
      .then(function () { busy = false; });
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-show]'); if (!b) return;
    show = b.dataset.show; filter();
  });
  $('[data-plq]').addEventListener('input', filter);
  $$('input[type=checkbox][data-scope]').forEach(function (b) { b.disabled = false; });  // enabled only when this script runs
  paint();
})();
