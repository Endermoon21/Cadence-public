/* The album page's DSD panel: the HiBy's separate .dsf/.dff copy of an album in the ledger. Opening it reads what serve
   already found (/add/dsd/<release>); "Look for DSD" asks Soulseek (up to a couple of minutes); each result is a card
   with the tracks it covers as checkboxes; "Get DSD copy" opens a confirm panel, and only "Confirm and download" queues
   it in serve's download line, whose progress is then shown here. All names go in as text. */
(function () {
  'use strict';
  var box = document.getElementById('dsd');
  if (!box || !box.dataset.release) return;
  var rid = box.dataset.release, $ = function (id) { return document.getElementById(id); };
  var run = $('dsd-run'), why = $('dsd-why'), list = $('dsd-results'), sum = $('dsd-sum'), loaded = false, state = null, watching = null;

  function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; }
  function human(b) { var u = ['B', 'KiB', 'MiB', 'GiB']; for (var i = 0; i < u.length; i++) { if (b < 1024 || i === 3) return i ? b.toFixed(1) + ' ' + u[i] : b + ' B'; b /= 1024; } }
  function say(t) { var e = $('dsd-err'); e.textContent = t || ''; e.hidden = !t; }
  function call(path, body) {
    var opt = body === undefined ? { headers: { Accept: 'application/json' } }
      : { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body) };
    return fetch(path, opt).then(function (r) {
      return r.json().catch(function () { return { error: 'The server gave an answer Cadence could not read.' }; })
        .then(function (j) { return [r, j]; });
    }).catch(function () { return [null, { error: 'Could not reach Cadence.' }]; });
  }

  function load() {
    return call('/add/dsd/' + rid).then(function (rj) {
      var r = rj[0], j = rj[1];
      if (!r || !r.ok) { say(j.error || 'Could not read the DSD results.'); sum.textContent = 'Not available'; return; }
      state = j; render();
    });
  }

  function render() {
    var d = state.dsd;
    if (!d.enabled) {
      run.disabled = true; why.textContent = d.error || 'DSD is not set up on this server.'; sum.textContent = 'Not set up';
    } else {
      run.disabled = !d.wanted || !!watching;
      why.textContent = d.wanted ? d.wanted + ' track' + (d.wanted === 1 ? '' : 's') + ' without a DSD copy.' : 'Every track already has a DSD copy.';
      sum.textContent = d.wanted ? d.wanted + ' without DSD' : 'All done';
    }
    run.textContent = state.results.length ? 'Look again' : 'Look for DSD';
    list.textContent = '';
    if (!state.results.length) {
      if (d.enabled && d.wanted) list.appendChild(el('p', 'Nothing looked up yet. Looking asks Soulseek and takes up to a couple of minutes.', 'dsd-lead'));
      return;
    }
    state.results.forEach(function (res) { list.appendChild(card(res)); });
  }

  function card(res) {
    var c = el('article', null, 'copy notch bevel' + (res.grabbable ? '' : ' dim'));
    var head = el('div', null, 'copy-head');
    head.appendChild(el('span', 'DSD', 'badge notch b-unknown'));
    head.appendChild(el('b', res.label, 'copy-peer'));
    c.appendChild(head);
    var fit = el('div', null, 'copy-fit'), m = el('div', null, 'meter' + (res.covers < res.missing ? ' over' : '')), f = el('i');
    f.style.width = res.missing ? Math.round(100 * Math.min(1, res.covers / res.missing)) + '%' : '0';
    m.appendChild(f); fit.appendChild(m); fit.appendChild(el('span', res.covers + ' of ' + res.missing + ' tracks', 'copy-n'));
    c.appendChild(fit);
    var chips = el('div', null, 'chips copy-chips');
    chips.appendChild(el('span', res.quality, 'qchip notch q-ok'));
    if (res.size) chips.appendChild(el('span', human(res.size), 'qchip notch'));
    res.notes.forEach(function (n) { chips.appendChild(el('span', n, 'qchip notch q-off')); });
    c.appendChild(chips);
    if (res.rejections.length) { var w = el('ul', null, 'pvno-go'); res.rejections.forEach(function (x) { w.appendChild(el('li', x)); }); c.appendChild(w); }
    var acts = el('div', null, 'copy-acts'), btn = el('button', 'Get DSD copy', 'btn notch bevel press'), conf = el('div', null, 'copy-confirm');
    btn.type = 'button'; btn.disabled = !res.grabbable || !res.tracks.length || !!watching;
    acts.appendChild(btn); c.appendChild(acts); c.appendChild(conf);
    btn.addEventListener('click', function () { confirm(res, conf, btn); });
    return c;
  }

  function confirm(res, conf, btn) {
    conf.textContent = '';
    var d = el('div', null, 'confirm notch bevel');
    d.setAttribute('role', 'group'); d.setAttribute('aria-label', 'Check before downloading');
    d.appendChild(el('h3', 'Check before downloading'));
    var dl = el('dl', null, 'kv');
    [['From', res.label], ['Quality', res.quality], ['Goes to', 'The DSD folder (for the HiBy card), not your library']].forEach(function (x) {
      dl.appendChild(el('dt', x[0])); dl.appendChild(el('dd', x[1]));
    });
    d.appendChild(dl);
    var ul = el('ul', null, 'pvtracks dsdpick'), boxes = [];
    res.tracks.forEach(function (t) {
      var li = el('li'), lab = el('label'), cb = el('input');
      cb.type = 'checkbox'; cb.checked = true; cb.value = t.id; boxes.push(cb);
      lab.appendChild(cb);
      lab.appendChild(el('span', (t.disc > 1 ? t.disc + '-' : '') + String(t.number || '').padStart(2, '0'), 'pvno'));
      lab.appendChild(el('span', t.title, 'pvtitle'));
      li.title = t.detail; li.appendChild(lab); ul.appendChild(li);
    });
    d.appendChild(ul);
    var acts = el('div', null, 'copy-acts'), go = el('button', 'Confirm and download', 'btn notch bevel press'),
      no = el('button', 'Cancel', 'btn ghost notch bevel press'), count = el('span', null, 'copy-why');
    go.type = no.type = 'button';
    function recount() {
      var n = boxes.filter(function (b) { return b.checked; }).length;
      go.disabled = !n; count.textContent = n === boxes.length ? '' : n + ' of ' + boxes.length + ' tracks ticked';
    }
    boxes.forEach(function (b) { b.addEventListener('change', recount); });
    no.addEventListener('click', function () { conf.textContent = ''; btn.focus(); });
    go.addEventListener('click', function () {
      var picked = boxes.filter(function (b) { return b.checked; }).map(function (b) { return Number(b.value); });
      go.disabled = true;
      call('/add/grab/' + res.id, picked.length === boxes.length ? {} : { tracks: picked }).then(function (rj) {
        if (rj[0] && rj[0].status === 202 && rj[1].job_row) { conf.textContent = ''; watch(rj[1].job_row, res.label); }
        else { go.disabled = false; say(rj[1].error || 'The download could not start.'); }
      });
    });
    acts.appendChild(go); acts.appendChild(no); acts.appendChild(count); d.appendChild(acts);
    conf.appendChild(d); go.focus({ preventScroll: true }); d.scrollIntoView({ block: 'nearest', behavior: document.documentElement.dataset.quiet ? 'auto' : 'smooth' });
  }

  function watch(row, label) {
    watching = row; render();
    var w = el('section', null, 'getprog notch bevel'), big = el('h2', 'Getting the DSD copy', 'getbig'), m = el('div', null, 'meter'), f = el('i'),
      cur = el('p', label, 'getcur'), acts = el('div', null, 'copy-acts'), cancel = el('button', 'Cancel download', 'btn ghost notch bevel press');
    cancel.type = 'button'; m.appendChild(f); acts.appendChild(cancel);
    [big, m, cur, acts].forEach(function (x) { w.appendChild(x); });
    var g = $('dsd-get'); g.textContent = ''; g.appendChild(w);
    cancel.addEventListener('click', function () {
      cancel.disabled = true; cur.textContent = 'Cancelling…';
      call('/add/jobs/cancel', { job: row }).then(function (rj) { if (!rj[0] || !(rj[0].ok || rj[0].status === 404)) { cancel.disabled = false; say(rj[1].error || 'Could not cancel.'); } });
    });
    var fails = 0;
    (function tick() {
      call('/add/jobs/' + row).then(function (rj) {
        var r = rj[0], j = rj[1];
        if (!r || r.status >= 500) { fails++; setTimeout(tick, Math.min(15000, 1500 * Math.pow(2, fails))); return; }
        fails = 0;
        if (r.status === 404) { big.textContent = 'That download is gone'; return; }
        if (j.state === 'queued') {
          m.className = 'meter'; f.style.width = '0'; big.textContent = 'Waiting to get the DSD copy';
          cur.textContent = j.position > 0 ? j.position + ' download' + (j.position === 1 ? '' : 's') + ' ahead in line' : 'Starting next';
          setTimeout(tick, 1500); return;
        }
        if (j.state === 'running') {
          var frac = j.total ? Math.min(1, j.done / j.total) : null;
          m.className = 'meter' + (frac === null ? ' indet' : ' run'); f.style.width = frac === null ? '' : Math.round(100 * frac) + '%';
          big.textContent = 'Getting the DSD copy'; cur.textContent = j.stage || '';
          setTimeout(tick, 1500); return;
        }
        watching = null; cancel.hidden = true; m.className = 'meter';
        w.className = 'getprog notch bevel' + (j.state === 'done' ? ' ok' : ' failed');
        big.textContent = j.state === 'done' ? 'DSD copy done' : j.state === 'cancelled' ? 'Cancelled' : 'The download stopped';
        if (j.state === 'done') f.style.width = '100%';
        cur.textContent = j.error || j.stage || '';
        load();
      });
    })();
  }

  run.addEventListener('click', function () {
    run.disabled = true; say(''); run.textContent = 'Looking… (up to a couple of minutes)';
    call('/add/dsd/' + rid + '/run', {}).then(function (rj) {
      if (!rj[0] || !rj[0].ok) say(rj[1].error || 'The DSD search failed.');
      else if (!rj[1].results) say('Soulseek has no DSD copy of these tracks right now.' + (rj[1].errors && rj[1].errors.length ? ' (' + rj[1].errors.join('; ') + ')' : ''));
      load();
    });
  });
  box.addEventListener('toggle', function () { if (box.open && !loaded) { loaded = true; load(); } });
  if (box.open) { loaded = true; load(); }
})();
