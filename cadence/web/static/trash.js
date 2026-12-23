// Deleted music. On the Trash every album is its cover coming loose: the part you deleted hangs in loose squares, the part that
// is still in your library stays solid. Pointing at one pulls it together, putting it back closes it up, and emptying the Trash
// lets everything fall. On Held as lossy this is the choosing of what to delete: whole albums or single songs, with a warning for
// the ones you have no lossless copy of. Nothing is gone before the Trash is emptied.
(function () {
  if (!window.Look) return;
  const { still, N } = Look, $ = (s, r) => (r || document).querySelector(s), $$ = (s, r) => [...(r || document).querySelectorAll(s)];
  const LOST = 'Could not reach Cadence. Is it running?', wait = ms => new Promise(r => setTimeout(r, ms));
  const songs = Look.songs, plural = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's');
  const size = b => b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB', sum = l => l.reduce((n, s) => n + s[2], 0);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
  const button = (cls, text, go) => { const b = el('button', cls, text); b.type = 'button'; b.onclick = go; return b; };
  const post = (path, body) => fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    .then(r => r.json().catch(() => ({})).then(j => ({ ok: r.ok, j }))).catch(() => ({ ok: false, j: { error: LOST } }));

  // ---- the line at the bottom that says what happened, with at most one thing to do about it ------------------------------
  let line = null, lineT = 0;
  function say(text, act, go) {
    if (!line) { line = el('div', 'tbar'); line.setAttribute('role', 'status'); document.body.append(line); }
    clearTimeout(lineT); line.hidden = !text; line.replaceChildren(el('p', '', text)); if (act) line.append(button('btn ghost', act, go));
    if (text && !/\u2026$/.test(text)) lineT = setTimeout(() => { line.hidden = true; }, act ? 20000 : 7000);
  }
  async function putBack(bodies) {                                          // each body is a batch, or up to 2,000 single songs
    let back = 0, why = ''; const skipped = [];
    for (const b of bodies) { const { ok, j } = await post('/trash/restore', { ...b, confirm: true }); if (ok) { back += j.restored || 0; skipped.push(...j.skipped || []); } else { why = j.error || 'It could not be put back.'; break; } }
    const taken = skipped.filter(s => s.reason === 'path taken').length, lost = skipped.filter(s => /missing/.test(s.reason)).length, other = skipped.length - taken - lost;
    return { back, text: [back ? songs(back) + (back === 1 ? ' is' : ' are') + ' back in your library.' : why || skipped.length ? '' : 'Nothing was put back.',
      taken ? songs(taken) + ' stayed here, because there is a file in ' + (taken === 1 ? 'its' : 'their') + ' place already.' : '', lost ? songs(lost) + (lost === 1 ? ' is' : ' are') + ' no longer in the Trash folder.' : '',
      other ? songs(other) + ' could not be moved.' : '', why].filter(Boolean).join(' ') };
  }

  // ---- covers coming loose ---------------------------------------------------------------------------------------------
  const C = 12, S = N / C, R = Array.from({ length: C * C * 3 }, (_, i) => { const v = Math.sin(i * 127.1 + 11) * 43758.5453; return v - Math.floor(v); });
  const RANK = []; Array.from({ length: C * C }, (_, i) => i).sort((a, b) => (Math.floor(b / C) + R[b] * 2.6) - (Math.floor(a / C) + R[a] * 2.6)).forEach((cell, i) => { RANK[cell] = i; });   // which square comes loose first: from the bottom up
  function draw(t, now) {
    const x = Look.sharp(t.cv), c = t.cv.clientWidth / C, img = Look.print(t.tex, 0), n = Math.max(1, Math.round(t.share * C * C)); if (!c) return;
    for (let i = 0; i < C * C; i++) {
      const col = i % C, row = (i - col) / C, a = R[i], b = R[i + C * C], d = R[i + 2 * C * C], g = RANK[i] < n ? t.loose : 0;
      const k = 1 - .3 * g, bob = still ? 0 : Math.sin(now * (.7 + a * .6) + d * 6.3) * .13;
      let px = col + g * ((a - .5) * .26 + bob * .3) + (1 - k) / 2, py = row + g * ((b - .4) * .7 + row * .12 + bob) + (1 - k) / 2;
      if (t.fall) { const f = Math.max(0, t.fall - d * .3 - (C - row) * .012); py += f * f * 46; if (py > C * 1.3) continue; }
      x.drawImage(img, col * S, row * S, S, S, px * c, py * c, k * c + (g ? 0 : .6), k * c + (g ? 0 : .6));
    }
  }

  // ---- the Trash -------------------------------------------------------------------------------------------------------
  const page = $('[data-trash]');
  if (page) {
    const reach = page.dataset.serve === '1', days = $('[data-t-days]'), empty = $('[data-t-empty]'), list = $('#tr-songs'), sure = $('#tr-empty'), gone = $('[data-t-gone]'), back = $('[data-t-back]');
    let D = JSON.parse($('#tr-data').textContent), tiles = [], open = null, busy = false, again = () => {};
    const eye = new IntersectionObserver(l => { for (const e of l) { const t = e.target._t; if (t) { t.near = e.isIntersecting; t.dirty = true; } } again(); }, { rootMargin: '200px' });
    const dayOf = at => { const d = new Date(at); d.setHours(0, 0, 0, 0); return d; };
    function dayName(d) {
      const ago = Math.round((dayOf(Date.now()) - d) / 864e5); if (ago <= 0) return 'Today'; if (ago === 1) return 'Yesterday';
      return d.toLocaleDateString('en-GB', d.getFullYear() === new Date().getFullYear() ? { day: 'numeric', month: 'long' } : { day: 'numeric', month: 'short', year: 'numeric' });
    }
    const every = n => n === 2 ? 'both' : 'all ' + n.toLocaleString('en');
    const many = a => a.songs.length + a.left;
    const count = a => (a.left ? a.songs.length + ' of ' + songs(many(a)) : songs(a.songs.length)) + ', ' + size(sum(a.songs));
    function build() {
      $('[data-t-sum]').textContent = D.files ? songs(D.files) + ', ' + size(D.bytes) + '. ' + (D.files === 1 ? 'It stays' : 'They stay') + ' here until you put ' + (D.files === 1 ? 'it' : 'them') + ' back or empty the Trash.' : '';
      $('[data-t-none]').hidden = !!D.files; if (empty) empty.hidden = !D.files;
      const foot = $('[data-t-foot]'), say2 = [D.more ? songs(D.more) + ' deleted before these ' + (D.more === 1 ? 'is' : 'are') + ' not shown yet.' : '', D.files && !reach ? 'Nothing can be put back from here right now, because this page is not connected to cadence serve.' : ''].filter(Boolean);
      foot.hidden = !say2.length; foot.textContent = say2.join(' ');
      eye.disconnect(); tiles = []; const by = new Map();
      for (const a of D.albums) {                                             // the same album deleted twice in a day is one tile
        const d = dayOf(a.at), k = +d, one = a.id || a.artist + '/' + a.title; if (!by.has(k)) by.set(k, { d, all: new Map() });
        const had = by.get(k).all.get(one); if (had) had.songs = had.songs.concat(a.songs); else by.get(k).all.set(one, { ...a });
      }
      days.replaceChildren(...[...by.values()].map(({ d, all }) => {
        const box = el('section', 'tr-day'), h = el('div', 'tr-h'), ul = el('ul', 'sq'), mine = [...all.values()]; h.append(el('h2', '', dayName(d)));
        for (const a of mine) {
          const li = el('li'), b = button('', '', () => show(t)), cv = el('canvas'), t = { a, cv, li, share: a.songs.length / many(a), loose: 1, to: 1, fall: 0, near: false, dirty: true, tex: null };
          cv.setAttribute('aria-hidden', 'true'); cv._t = t; b.append(cv, el('b', '', a.title), el('span', '', a.artist), el('span', 'sq-n', count(a))); li.append(b); ul.append(li); tiles.push(t); eye.observe(cv);
          b.onpointerenter = b.onfocus = () => { if (!t.done) t.to = 0; if (t.tex) Plain.tint(t.tex); again(); }; b.onpointerleave = b.onblur = () => { if (!t.done) t.to = 1; again(); };
        }
        if (reach && mine.length > 1) h.append(button('chip', 'Put ' + every(mine.reduce((n, a) => n + a.songs.length, 0)) + ' back', () => restore(tiles.filter(t => mine.includes(t.a)))));
        box.append(h, ul); return box;
      })); again();
    }
    const load = () => fetch('/api/trash', { cache: 'no-store' }).then(r => r.json()).then(d => { D = d; build(); }).catch(() => say(LOST));
    async function restore(ts, only) {
      if (busy) return; busy = true; list.close(); const ids = only || ts.flatMap(t => t.a.songs.map(s => s[0])), parts = []; for (let i = 0; i < ids.length; i += 2000) parts.push({ items: ids.slice(i, i + 2000) });
      say('Putting ' + (ids.length === 1 ? 'it' : 'them') + ' back\u2026'); if (!only) ts.forEach(t => { t.done = true; t.to = 0; }); again();
      const r = await putBack(parts); if (r.back && !only && !still) { ts.forEach(t => t.li.classList.add('tr-up')); await wait(420); }
      await load(); busy = false; say(r.text);
    }
    function show(t) {
      const a = t.a, ul = $('ul', list); open = t; $('h2', list).textContent = a.title;
      $('[data-t-when]').textContent = (a.artist ? a.artist + '. ' : '') + 'Deleted ' + dayName(dayOf(a.at)).replace(/^[TY]/, c => c.toLowerCase()) + ' at ' + new Date(a.at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) + '.' + (a.left ? ' ' + songs(a.left) + ' of this album ' + (a.left === 1 ? 'is' : 'are') + ' still in your library.' : '');
      ul.replaceChildren(...a.songs.map(s => { const li = el('li'), w = el('span', '', s[1]); w.append(el('small', '', size(s[2]))); li.append(w); if (reach && a.songs.length > 1) { const b = button('chip', 'Put back', () => restore([t], [s[0]])); b.setAttribute('aria-label', 'Put back ' + s[1]); li.append(b); } return li; }));
      if (back) back.textContent = 'Put ' + (a.songs.length === 1 ? 'this song' : every(a.songs.length) + ' songs') + ' back'; list.showModal(); list.scrollTop = 0; if (back) back.focus({ preventScroll: true });
    }
    if (back) back.onclick = () => restore([open]);
    if (empty) empty.onclick = () => {
      $('h2', sure).textContent = 'Delete ' + songs(D.files) + ' for good?'; $('[data-t-warn]').textContent = 'This frees ' + size(D.bytes) + '. ' + (D.files === 1 ? 'It' : 'They') + ' can\u2019t be put back afterwards.' + (D.more ? ' That includes ' + songs(D.more) + ' not shown on this page.' : ''); sure.showModal();
    };
    gone.onclick = async () => {
      if (busy) return; busy = true; sure.close(); say('Emptying the Trash\u2026'); const { ok, j } = await post('/trash/empty', { confirm: true, files: D.files });
      if (ok && j.files && !still) { tiles.forEach(t => { t.done = true; t.to = 1; t.fall = .001; }); await wait(1100); }
      await load(); busy = false; say(!ok ? j.error || 'The Trash could not be emptied.' : songs(j.files || 0) + (j.files === 1 ? ' is' : ' are') + ' gone for good. ' + (j.files ? size(j.bytes || 0) + ' is free again.' : '') + (D.files ? ' ' + songs(D.files) + ' could not be deleted, because the file is not in the Trash folder.' : ''));
    };
    build(); Look.onCover(id => { for (const t of tiles) if (!id || t.a.id === id) t.dirty = true; });
    again = Look.run((now, dt, sky) => {
      for (const t of tiles) {
        if (!t.near) continue; const was = t.loose; t.loose += (t.to - t.loose) * (still ? 1 : 1 - Math.exp(-dt * 9)); if (Math.abs(t.to - t.loose) < .002) t.loose = t.to; if (t.fall) t.fall += dt;
        if (!(sky || t.dirty || t.fall || was !== t.loose) || (!t.dirty && was === t.loose && !t.loose && !t.fall)) continue;
        t.tex = Look.cover(t.a.id, t.a.id || 1 + [...t.a.title].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 9973, 7)); t.dirty = false; draw(t, now);
      }
    });
    addEventListener('resize', () => { tiles.forEach(t => { t.dirty = true; }); again(); });
  }

  // ---- Held as lossy: choosing what to delete ------------------------------------------------------------------------------
  const KEEP = 'cadence.lossy.said', keep = o => { try { sessionStorage.setItem(KEEP, JSON.stringify(o)); } catch (e) {} location.replace('/lossy'); };   // the page comes back with what is left, and says it
  try { const o = JSON.parse(sessionStorage.getItem(KEEP) || 'null'); sessionStorage.removeItem(KEEP); if (o) say(o.text, o.batches && o.batches.length ? 'Undo' : '', async () => { say('Putting them back\u2026'); keep({ text: (await putBack(o.batches.map(batch => ({ batch })))).text }); }); } catch (e) {}
  const bar = $('[data-c-bar]'); if (!bar) return;                         // nothing lossy (any more)
  const start = $('[data-c-open]'), top = $('[data-c-top]'), find = $('[data-c-find]'), twins = $('[data-c-twins]'), go = $('[data-c-go]'), box = $('#ch-songs'), rows = $$('.sq > li');
  const sel = new Map();                                                    // file id -> [id, folder, title, bytes, 1 = also lossless]
  let on = false, busy = false, cut = false;
  const shown = () => rows.filter(li => !li.hidden && li._s), dupes = () => shown().flatMap(li => li._s).filter(s => s[4]);
  function count() {
    const l = [...sel.values()], alone = l.filter(s => !s[4]).length, warn = $('[data-c-warn]'), albums = new Set(l.map(s => s[1])).size, both = dupes(), all = both.length && both.every(s => sel.has(s[0]));
    for (const li of rows) if (li._s) { const n = li._s.filter(s => sel.has(s[0])).length, c = li._c; c.checked = n > 0 && n === li._s.length; c.indeterminate = n > 0 && !c.checked; li.classList.toggle('ch-on', n > 0); li._b.textContent = n && n < li._s.length ? n + ' of ' + songs(li._s.length) : songs(li._s.length); }
    $('[data-c-n]').textContent = l.length ? songs(l.length) + ' on ' + plural(albums, 'album') + ', ' + size(l.reduce((n, s) => n + s[3], 0)) : 'Tick the albums to delete, or open their songs.';
    warn.textContent = !l.length ? (cut ? 'Only the first 20,000 lossy songs are listed.' : '') : !alone ? (l.length === 1 ? 'You have it lossless too.' : 'You have all of them lossless too.') : alone === l.length ? (l.length === 1 ? 'It is the only copy you have.' : 'You have no lossless copy of any of them.') : 'You have no lossless copy of ' + alone.toLocaleString('en') + ' of them.';
    warn.dataset.alone = alone ? 1 : 0; go.disabled = busy || !l.length; go.textContent = l.length ? 'Delete ' + songs(l.length) : 'Delete';
    twins.hidden = !both.length; twins.textContent = (all ? 'Untick the ' : 'Tick the ') + (both.length === 1 ? 'one' : both.length.toLocaleString('en')) + ' you also have lossless';
  }
  const pick = (l, yes) => { for (const s of l) if (yes) sel.set(s[0], s); else sel.delete(s[0]); count(); };
  function open(li) {
    $('h2', box).textContent = $('b', li).textContent;
    $('ul', box).replaceChildren(...li._s.map(s => { const r = el('li'), l = el('label'), c = el('input'), w = el('span', '', s[2]); c.type = 'checkbox'; c.checked = sel.has(s[0]); c.onchange = () => pick([s], c.checked); w.append(el('small', s[4] ? '' : 'alone', size(s[3]) + (s[4] ? ', you have it lossless too' : ', no lossless copy'))); l.append(c, w); r.append(l); return r; }));
    box.showModal(); box.scrollTop = 0;
  }
  function leave() { on = false; sel.clear(); find.value = ''; rows.forEach(li => { li.hidden = false; li.classList.remove('ch-on'); const a = $('a', li); if (a) a.removeAttribute('tabindex'); $$('.ch-box, .ch-songs', li).forEach(e => e.remove()); li._s = null; }); document.body.classList.remove('choosing'); bar.hidden = top.hidden = true; }
  async function begin() {
    if (on || busy) return; busy = true; const menu = start.closest('details'); if (menu) menu.open = false; say('Looking which of them you also have lossless\u2026');
    const { ok, j } = await fetch('/lossy/songs', { cache: 'no-store' }).then(r => r.json().then(j => ({ ok: r.ok, j }))).catch(() => ({ ok: false, j: { error: LOST } })); busy = false;
    if (!ok) return say(j.error || 'The songs could not be read.'); say(''); on = true; cut = j.truncated; const by = new Map(); for (const s of j.songs) { if (!by.has(s[1])) by.set(s[1], []); by.get(s[1]).push(s); }
    for (const li of rows) {
      li._s = by.get(li.dataset.key) || null; const a = $('a', li); if (a) a.tabIndex = -1; if (!li._s) { li.hidden = true; continue; }
      const c = li._c = el('input'), l = el('label', 'ch-box'); c.type = 'checkbox'; c.setAttribute('aria-label', $('b', li).textContent + ', ' + $('span', li).textContent); c.onchange = () => pick(li._s, c.checked); l.append(c); li._b = button('chip ch-songs', '', () => open(li)); li.append(l, li._b);
    }
    document.body.classList.add('choosing'); bar.hidden = top.hidden = false; count(); if (matchMedia('(hover: hover)').matches) find.focus({ preventScroll: true });
  }
  async function remove() {
    const l = [...sel.values()], batches = []; if (busy || !l.length) return; busy = true; let moved = 0, forgot = 0, bad = 0, why = ''; go.disabled = true;
    for (let i = 0; i < l.length; i += 300) {
      $('[data-c-n]').textContent = 'Moving ' + (l.length > 300 ? moved + ' of ' : '') + songs(l.length) + ' to the Trash\u2026'; const { ok, j } = await post('/trash/delete', { ids: l.slice(i, i + 300).map(s => s[0]) });
      if (!ok) { why = j.error || 'It could not be deleted.'; break; } if (j.batch) batches.push(j.batch); moved += j.moved || 0; forgot += j.forgotten || 0; bad += (j.failed || []).length + (j.skipped || []).length;
    }
    busy = false; if (!moved && !forgot) { count(); return say(why || 'Nothing was deleted.'); }
    const text = [moved ? songs(moved) + (moved === 1 ? ' is' : ' are') + ' in the Trash.' : '', forgot ? songs(forgot) + (forgot === 1 ? ' was' : ' were') + ' already gone.' : '', bad ? songs(bad) + ' could not be moved.' : '', why].filter(Boolean).join(' ');
    if (moved && !still && !why && !bad) await drop(rows.filter(li => li._s && li._s.every(s => sel.has(s[0]))));
    keep({ text, batches });
  }
  function drop(lis) {                                                      // whole albums that go: their squares fall out of the frame
    const l = lis.filter(li => { const r = li.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; }).map(li => { const c = $('canvas', li), n = +c.dataset.blocks; return { c, x: c.getContext('2d'), n, s: N / n, img: Look.print(Look.cover(+c.dataset.cover, +c.dataset.seed), n) }; }); if (!l.length) return Promise.resolve();
    return new Promise(done => { const t0 = performance.now(); (function step() { const t = (performance.now() - t0) / 1000; for (const o of l) { o.x.clearRect(0, 0, N, N); for (let i = 0; i < o.n * o.n; i++) { const c = i % o.n, r = (i - c) / o.n, f = Math.max(0, t - R[i % R.length] * .25 - (1 - r / o.n) * .15), y = r * o.s + f * f * 620; if (y < N) o.x.drawImage(o.img, c * o.s, r * o.s, o.s, o.s, c * o.s, y, o.s, o.s); } } if (t < .85) requestAnimationFrame(step); else done(); })(); });
  }
  if (start) start.onclick = begin;
  $('[data-c-no]').onclick = () => { if (!busy) { leave(); if (start) start.closest('details').querySelector('summary').focus(); } }; go.onclick = remove;
  twins.onclick = () => { const l = dupes(); pick(l, !l.every(s => sel.has(s[0]))); };
  find.oninput = () => { const q = find.value.trim().toLowerCase(); rows.forEach(li => { li.hidden = !li._s || !li.dataset.az.toLowerCase().includes(q); }); count(); };
  $('.sq').addEventListener('click', e => { const li = e.target.closest('li'); if (!on || !li || e.target.closest('.ch-box, .ch-songs')) return; e.preventDefault(); e.stopPropagation(); if (li._s && !busy) pick(li._s, !li._s.every(s => sel.has(s[0]))); }, true);
  addEventListener('keydown', e => { if (e.key === 'Escape' && on && !busy && !document.querySelector('dialog[open]')) $('[data-c-no]').click(); });
  if (start && new URLSearchParams(location.search).get('delete') === '1') begin();
})();
