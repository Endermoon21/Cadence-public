// The Library wall: a tile for every artist, its cover cut into one square per song. The gaps are the songs you do not
// have. Searching also finds albums: each is a tile after the artists. Opening a tile unfolds it into the artist and their
// albums (fold.js, over the wall); going back folds it up into the tile again. The page itself does the scrolling; one canvas
// over the wall draws only the tiles you can see, so 1,500 artists move as smoothly as 15.
(function () {
  const root = document.querySelector('[data-wall]'); if (!root || !window.Look || !window.Fold) return;
  const { clamp, still, cover, songs } = Look, $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
  const stage = $('.wall-stage'), cv = $('.wall-cv'), letters = $('.wall-letters'), search = $('#q'), order = $('[data-ws]'), foot = $('#count');
  const phone = matchMedia('(max-width: 760px)'), params = new URLSearchParams(location.search);
  const HAVE = 'a', MISSING = 'b', LOSSY = 'c';
  history.scrollRestoration = 'manual';

  let all = [], byId = new Map(), list = [], rects = [], stageH = 0, scrolls = false;
  const S = { filter: params.get('filter') || '', sort: order.value, q: search.value, chosen: null };   // chosen: the key of a tile
  let found = [], foundFor = '';                    // albums the search came up with, and the words they are for
  const folding = () => Fold.on;

  // ---- what is on the wall --------------------------------------------------------------------------------------
  const unroll = runs => runs.replace(/([abc])(\d+)/g, (_, s, n) => s.repeat(+n));
  function item(a) { return { key: 'a' + a[0], id: a[0], name: a[1], letter: a[2], releases: a[3], total: a[4], owned: a[5], lossy: a[6], runs: a[7], art: a[8], added: a[9], plays: a[10], which: a[11], seed: a[0] * 7 + 3, artist: a[0] }; }
  function release(r) {
    const states = unroll(r.runs), count = c => states.split(c).length - 1, lossy = count(LOSSY);
    return { key: 'r' + r.id, id: r.id, name: r.title, by: r.artist, artist: r.artist_id, year: r.year, type: r.type, total: states.length, owned: states.length - count(MISSING), lossy, states, art: r.id, seed: r.id, letter: '' };
  }
  const statesOf = it => it.states || (it.states = unroll(it.runs));
  const hues = (() => { try { return JSON.parse(localStorage.getItem('cadence.hues')) || {}; } catch (e) { return {}; } })();
  let huesDue = 0;
  function hueOf(sky) {                             // 0-360, greys last
    const [r, g, b] = sky[2], a = Math.max(r, g, b), d = a - Math.min(r, g, b); if (d < a * .16) return 400;
    return Math.round(60 * (a === r ? ((g - b) / d + 6) % 6 : a === g ? (b - r) / d + 2 : (r - g) / d + 4));
  }
  function artists() {
    const q = S.q.trim().toLowerCase();
    const l = all.filter(a => (!q || a.name.toLowerCase().includes(q)) && (S.filter === 'missing' ? a.owned < a.total : S.filter === 'lossy' ? a.lossy : true));
    if (S.sort === 'missing') l.sort((a, b) => (b.total - b.owned) - (a.total - a.owned));
    if (S.sort === 'owned') l.sort((a, b) => b.owned - a.owned);
    if (S.sort === 'added') l.sort((a, b) => b.added - a.added);
    if (S.sort === 'played') l.sort((a, b) => b.plays - a.plays);
    if (S.sort === 'colour') { const h = a => hues[a.art] ?? 500; l.sort((a, b) => h(a) - h(b)); }
    return q && foundFor === q ? l.concat(found.filter(r => S.filter === 'missing' ? r.owned < r.total : S.filter === 'lossy' ? r.lossy : true)) : l;
  }

  // first-fit packing: whoever has the most songs gets a tile of four. A short list fills the space there is; a long one
  // keeps its tiles at a size you can hit and the page scrolls
  function pack(l, W, H) {
    const n = l.length; if (!n) return { out: [], h: 0, scrolls: false };
    const small = phone.matches ? 64 : 62; let c = 1, s, r;
    for (;; c++) { s = Math.floor(Math.min(W / c, 460) / 2) * 2; r = Math.floor(H / s); if (s < small) break; if (c * r >= (n > 12 ? n * 1.45 : n)) break; }
    const long = s < small;
    if (long) { c = Math.max(3, Math.floor(W / (small + 2))); s = Math.floor(W / c / 2) * 2; r = Math.ceil(n * 1.45 / c); }
    const big = new Set(l.map((a, i) => [a.total, i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).slice(0, Math.floor((c * r - n) / 3)).map(a => a[1]));
    const rows = long ? r + 8 + Math.ceil(n / c) : r, used = new Uint8Array(c * rows), out = []; let from = 0, low = 0;
    l.forEach((a, i) => {
      while (used[from]) from++;
      for (const w of big.has(i) ? [2, 1] : [1]) for (let k = from; k < used.length; k++) {
        const x = k % c, y = (k / c) | 0; if (x + w > c || y + w > rows) continue;
        if (used[k] || (w === 2 && (used[k + 1] || used[k + c] || used[k + c + 1]))) continue;
        for (let p = 0; p < w; p++) for (let q = 0; q < w; q++) used[k + q * c + p] = 1;
        low = Math.max(low, y + w); out.push({ x: x * s, y: y * s, w: w * s }); return;
      }
    });
    return { out, h: low * s, scrolls: long };
  }

  // ---- cutting a cover into songs -------------------------------------------------------------------------------
  // [first square, squares] for each row of an as-good-as-square grid of n
  const gridOf = n => { const r = Math.max(1, Math.round(Math.sqrt(n))), o = []; let k = 0; for (let y = 0; y < r; y++) { const m = Math.floor((n - k) / (r - y)); o.push([k, m]); k += m; } return o; };
  // squares stay at least three art pixels wide: past that, one square stands for a few songs
  const squares = (total, art) => Math.min(total, Math.floor(art / 3) ** 2) || 1;
  function cells(it, n) {
    const s = statesOf(it), t = s.length; if (!t) return '-'; if (n === t) return s;
    let o = ''; for (let i = 0; i < n; i++) { const p = s.slice(Math.floor(i * t / n), Math.floor((i + 1) * t / n)); let m = 0, l = 0; for (const c of p) { if (c === MISSING) m++; if (c === LOSSY) l++; } o += m * 2 > p.length ? MISSING : l * 2 >= p.length ? LOSSY : HAVE; } return o;
  }
  const sprites = new Map();
  function sprite(it, w) {
    const m = Math.max(8, Math.round(w / 2)), key = it.key + '|' + m + S.filter, tex = cover(it.art, it.seed), old = sprites.get(key);
    if (old && old.tex === tex) return old;
    const c = document.createElement('canvas'); c.width = c.height = m;
    const x = c.getContext('2d'), im = x.createImageData(m, m), p = new Uint32Array(im.data.buffer), n = squares(it.total, m), g = gridOf(n), st = cells(it, n);
    const lines = m >= 56 && m / g.length >= 6, [, plain, , line] = tex.sh, N = Look.N, ghost = !it.owned && it.total && tex.sh[4];
    for (let y = 0; y < m; y++) {
      const ry = Math.floor(y / m * g.length), row = g[ry], ey = lines && y < m - 1 && Math.floor((y + 1) / m * g.length) !== ry, ty = Math.floor((y + .5) / m * N) * N;
      for (let i = 0; i < m; i++) {
        const q = Math.floor(i / m * row[1]), s = st[row[0] + q], edge = ey || (lines && i < m - 1 && Math.floor((i + 1) / m * row[1]) !== q), k = tex.ix[ty + Math.floor((i + .5) / m * N)];
        p[y * m + i] = ghost ? ghost[k] : s === MISSING ? (edge ? 0x9a05080c : 0xb80e0a06) : s === '-' ? line[k] : edge ? line[k] : s === LOSSY && S.filter === 'lossy' && (i + y) & 1 ? 0xff53c6ff : plain[k];
      }
    }
    x.putImageData(im, 0, 0);
    if (sprites.size > 1500) sprites.clear();
    const o = { c, tex, was: old && old.c, at: performance.now(), n }; sprites.set(key, o); return o;
  }

  // ---- moving ---------------------------------------------------------------------------------------------------
  const tiles = new Map(); let shown = null, dirty = true, lastY = NaN, W = 0, H = 0, bleed = 30, chosenI = 0;
  const now = () => list[chosenI] || null;
  function rebuild() { const w = stage.clientWidth; if (!w) return; const p = pack(list, w, fit()); rects = p.out; stageH = p.h; scrolls = p.scrolls; stage.style.height = scrolls || p.h > fit() ? p.h + 24 + 'px' : ''; drawLetters(); dirty = true; }
  const fit = () => phone.matches ? Math.max(260, innerHeight / zoom() - 400) : stage.parentElement.clientWidth ? innerHeight / zoom() - 144 : 600;
  const zoom = () => { const w = stage.offsetWidth; return w ? stage.getBoundingClientRect().width / w : 1; };
  function place() {
    const z = zoom(), r = stage.getBoundingClientRect(), head = $('.top'), hr = head.getBoundingClientRect(), sticky = getComputedStyle(head).position === 'sticky';
    bleed = phone.matches ? 14 : 30; const top = sticky ? hr.height / z : 0;
    W = stage.clientWidth; H = innerHeight / z - top - (phone.matches ? 58 : 44);
    cv.style.cssText = `left:${r.left / z - bleed}px;top:${top}px;width:${W + bleed * 2}px;height:${H}px`; cv._top = top; dirty = true;
  }
  function draw(t, dt, sky) {
    // the artist over the wall lends the sky its colours; the wall itself rests until it comes back
    light += ((folding() ? .62 : 1) - light) * (still ? 1 : 1 - Math.exp(-dt * 5));
    if (sky) { const it = now(); if (folding() && Fold.lit) lit = Fold.lit; else if (it) lit = cover(it.art, it.seed).sky; air.paint(t, dt, lit, light); }
    if (folding()) return;
    const z = zoom(), oy = stage.getBoundingClientRect().top / z - cv._top; const moved = shown === list && !isNaN(lastY); let moving = false;
    if (oy !== lastY) { lastY = oy; dirty = true; lightLetter(); putAway(); }
    const ez = l => still ? 1 : 1 - Math.exp(-dt * l), lo = -oy - 90, hi = -oy + H + 90, si = phone.matches && !touched ? -1 : chosenI, near = j => rects[j] && rects[j].y + rects[j].w > lo && rects[j].y < hi;
    if (shown !== list) {                             // a new wall: whoever stays glides to their new place, the rest come and go
      for (const b of tiles.values()) b.gone = true;
      let k = 0;
      list.forEach((it, j) => {
        if (!near(j)) return; const q = rects[j]; let b = tiles.get(it.key);
        if (!b || b.o < .05) { b = { x: q.x + q.w / 2, y: q.y + q.w / 2, w: q.w * .2, o: 0, wait: Math.min(.4, k * .004), vx: 0, vy: 0, vw: 0 }; tiles.set(it.key, b); }
        b.gone = false; b.it = it; b.j = j; k++;
      });
      shown = list;
    } else for (let j = 0; j < list.length; j++) {    // scrolled into view: already in place
      if (near(j)) { if (!tiles.has(list[j].key)) { const q = rects[j]; tiles.set(list[j].key, { x: q.x + q.w / 2, y: q.y + q.w / 2, w: q.w - 6, o: 1, wait: 0, vx: 0, vy: 0, vw: 0, gone: false, it: list[j], j }); dirty = true; } }
    }
    const r0 = rects[si], C = r0 && { x: r0.x + r0.w / 2, y: r0.y + r0.w / 2, w: r0.w }, grow = C ? Math.max(C.w + 36, Math.min(196, C.w * 2.3)) : 0, push = C ? (grow - C.w) / 2 : 0;
    // springs: every tile chases its place, and the chosen one pushes its neighbours aside
    for (const [k, b] of tiles) {
      if (!b.gone && !near(b.j) && moved) { tiles.delete(k); continue; }
      if (b.wait > 0 && !still) { b.wait -= dt; moving = true; continue; }
      const on = !b.gone && b.j === si; let tx = b.x, ty = b.y, tw = b.w * .6;
      if (!b.gone) {
        const q = rects[b.j]; tx = q.x + q.w / 2; ty = q.y + q.w / 2; tw = on ? grow : q.w - 6;
        if (on) { tx = clamp(tx, grow / 2, Math.max(grow / 2, W - grow / 2)); ty = Math.max(ty, grow / 2); }
        else if (push) { const dx = tx - C.x, dy = ty - C.y, d = Math.hypot(dx, dy) || 1; if (d < 400) { const far = Math.max(0, d - C.w * .7) / (C.w * 1.3 + 30), f = push * .62 * Math.exp(-far * far); tx += dx / d * f; ty += dy / d * f; tw -= f * .14; } }
      }
      const to = b.gone ? 0 : 1; if (Math.abs(to - b.o) > .01) moving = true; b.o += (to - b.o) * ez(b.gone ? 14 : 10);
      if (still) { b.x = tx; b.y = ty; b.w = tw; }
      else {
        if (Math.abs(tx - b.x) + Math.abs(ty - b.y) + Math.abs(tw - b.w) > .08 || Math.abs(b.vx) + Math.abs(b.vy) + Math.abs(b.vw) > .8) {
          moving = true; const h = dt / 2;
          for (let s = 0; s < 2; s++) { b.vx += ((tx - b.x) * 170 - b.vx * 24) * h; b.x += b.vx * h; b.vy += ((ty - b.y) * 170 - b.vy * 24) * h; b.y += b.vy * h; b.vw += ((tw - b.w) * 260 - b.vw * 24) * h; b.w += b.vw * h; }
        } else { b.x = tx; b.y = ty; b.w = tw; b.vx = b.vy = b.vw = 0; }
      }
      if (b.gone && b.o < .02) tiles.delete(k);
    }
    if (!moving && !dirty) return;
    dirty = false;
    const x = Look.sharp(cv), time = performance.now(); x.translate(bleed, oy);
    const seq = [...tiles.values()].filter(b => b.o > .02 && b.w > 2 && !(b.wait > 0 && !still)).sort((a, b) => (a.gone ? 0 : a.j === si ? 2 : 1) - (b.gone ? 0 : b.j === si ? 2 : 1));
    for (const b of seq) {
      const on = !b.gone && b.j === si, w = b.w, q = !b.gone && rects[b.j]; if (q) b.size = on ? grow : q.w - 6;
      const sp = sprite(b.it, b.size || w), snap = v => Math.round(v * x.z) / x.z, X = snap(b.x - w / 2), Y = snap(b.y - w / 2), even = Math.round(w / 2) * 2, Q = Math.abs(w - even) < .6 ? even : w;
      x.globalAlpha = b.o;
      if (on) { x.fillStyle = 'rgba(4,8,14,.85)'; x.fillRect(X - 7, Y - 7, Q + 14, Q + 14); x.fillStyle = '#fff'; x.fillRect(X - 4, Y - 4, Q + 8, Q + 8); x.fillStyle = '#0B1420'; x.fillRect(X, Y, Q, Q); }
      const age = sp.was && !still ? (time - sp.at) / 260 : 1;    // the stand-in dissolves into the real cover
      if (age < 1) { x.drawImage(sp.was, X, Y, Q, Q); x.globalAlpha = b.o * age; dirty = true; } else sp.was = null;
      x.drawImage(sp.c, X, Y, Q, Q); x.globalAlpha = b.o;
    }
    x.globalAlpha = 1;
  }
  let lit = [[6, 16, 24], [12, 40, 52], [24, 84, 98], [60, 150, 150], [190, 235, 222]];
  let light = 1; const air = new Look.Sky($('.sky'), Look.drift, 110);

  // ---- words ----------------------------------------------------------------------------------------------------
  const plate = $('[data-plate]'), rows = $('[data-rows]'), none = $('[data-none]'), at = k => plate.querySelector('[data-' + k + ']'), KIND = { ep: 'EP', single: 'Single', compilation: 'Compilation' };
  function put(el, text) { if (el.textContent !== text) el.textContent = text; }
  const plural = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's'), isAlbum = it => it.key[0] === 'r';
  let rowsFor = null, touched = false;
  function words() {
    const it = now(); plate.hidden = !it || (phone.matches && !touched); none.hidden = !!it || !all.length || asking2;
    if (!it) { rows.hidden = true; if (!asking2) empty(); }
    else {
      const miss = it.total - it.owned, rel = isAlbum(it), go = at('go'); put(at('t'), it.name);
      put(at('k'), rel ? ['By ' + it.by, it.year].filter(Boolean).join(', ') + '. ' + (KIND[it.type] || 'Album') + (it.total ? ', ' + songs(it.total) : '') : it.releases ? plural(it.releases, 'release') + (it.total ? ', ' + songs(it.total) : '') : 'No releases yet');
      put(at('a'), !it.total ? rel ? 'No track list yet' : it.releases ? 'No track lists yet' : '' : miss ? it.owned ? 'You own ' + it.owned.toLocaleString('en') + ', missing ' + miss.toLocaleString('en') : 'You have none of it yet' : 'You own all of it');
      put(at('fl'), it.which === 1 ? 'More than one Tidal artist has this name' : it.which === 2 && !it.releases ? 'Not found on Tidal yet' : it.lossy ? plural(it.lossy, 'song') + (it.lossy === 1 ? ' is lossy' : ' are lossy') : '');
      put(go, rel ? 'Open ' + ({ ep: 'EP', single: 'single' }[it.type] || 'album') : it.releases ? 'See albums' : 'Open artist'); go.href = rel ? '/album/' + it.id : '/artist/' + it.id; fill(it);
    }
    const many = list.some(a => a.total > 100), n = list.filter(a => !isAlbum(a)).length, m = list.length - n;
    if (all.length) put(foot, (S.q.trim() ? [n || !m ? plural(n, 'artist') : '', m ? plural(m, 'album') : ''].filter(Boolean).join(' and ') : plural(n, 'artist')) + '. ' + (phone.matches ? 'The gaps are songs you don\u2019t have.' : S.sort === 'colour' ? 'In the colours of the covers you have come across so far.' : many ? 'Every square is a song, or a few when there are hundreds. The gaps are the ones you don\u2019t have.' : 'Every square is a song. The gaps are the ones you don\u2019t have.'));
    root.classList.toggle('has-letters', !letters.hidden); dirty = true;
  }
  function empty() {
    const h = none.querySelector('h2'), p = none.querySelector('p'), a = none.querySelector('a');
    if (S.q.trim()) { put(h, 'Nothing by that name'); put(p, S.filter ? 'Try All, or look beyond your library.' : 'No artist or album in your library is called that.'); put(a, 'Look beyond your library'); a.href = '/add?q=' + encodeURIComponent(S.q.trim()); a.hidden = false; }
    else { put(h, S.filter === 'missing' ? 'Nothing is missing' : 'Nothing is lossy'); put(p, S.filter === 'missing' ? 'You have every song by everyone here.' : 'Every file you own is lossless.'); a.hidden = true; }
  }
  // the list under the plate: an artist's releases, newest first; one of them opens the artist at that album
  const MAX = 60; let art = [];
  function fill(it) {
    const d = isAlbum(it) ? null : Fold.kept.get(it.id), key = it.key + (d ? d.owned + '/' + d.total : '?');
    if (rowsFor !== key) {
      rowsFor = key; rows.replaceChildren(); rows.scrollTop = 0; art = [];
      const add = (name, note, cls, go, rel) => { const li = document.createElement('li'), b = document.createElement('button'), n = document.createElement('b'), s = document.createElement('span'); b.type = 'button'; b.className = cls; n.textContent = name; s.textContent = note; if (rel) { const c = document.createElement('canvas'); c.width = c.height = 32; b.append(c); art.push([c, rel]); } b.append(n, s); b.onclick = go; li.append(b); rows.append(li); };
      if (d) {
        const l = d.releases.slice().reverse(); l.slice(0, MAX).forEach(r => { const n = r.songs.length, h = r.songs.filter(s => s[3] !== MISSING).length; add(r.title, !n ? 'No songs yet' : h === n ? 'All ' + n : h + ' of ' + n, h ? '' : 'gap', () => enter(it, r.id), { art: r.id, seed: r.id, owned: h }); });
        if (l.length > MAX) add('And ' + (l.length - MAX) + ' more', '', '', () => enter(it)); paintRows();
      } else if (!isAlbum(it) && it.releases) ask(it.id);
    }
    rows.hidden = !rows.children.length || phone.matches;
  }
  function paintRows() { for (const [c, r] of art) { const t = cover(r.art, r.seed), x = c.getContext('2d'), im = x.createImageData(32, 32), p = new Uint32Array(im.data.buffer); for (let i = 0; i < 1024; i++) p[i] = t.sh[r.owned ? 1 : 3][t.ix[Math.floor(((i >> 5) + .5) * 3.75) * Look.N + Math.floor(((i & 31) + .5) * 3.75)]]; x.putImageData(im, 0, 0); } }
  let asking = 0;
  function ask(id) { clearTimeout(asking); asking = setTimeout(() => { if (!Fold.kept.has(id)) Fold.load(id).then(() => { const it = now(); if (it && it.key === 'a' + id) words(); }).catch(() => {}); }, 110); }
  // albums by name, from the ledger: they join the wall behind the artists
  let finding = 0, asking2 = false;
  function findAlbums() {
    const q = S.q.trim().toLowerCase(); clearTimeout(finding); if (q === foundFor) { asking2 = false; return; } asking2 = q.length > 1; if (!asking2) { found = []; foundFor = ''; return; }
    finding = setTimeout(() => fetch('/api/wall/find?q=' + encodeURIComponent(q)).then(r => r.ok ? r.json() : []).catch(() => []).then(l => { if (S.q.trim().toLowerCase() !== q) return; asking2 = false; found = l.map(release); foundFor = q; relist(false); }), 140);
  }

  // ---- choosing -------------------------------------------------------------------------------------------------
  let redraw = () => {};
  function choose(i) {
    if (!list[i]) return; const same = i === chosenI; touched = true; chosenI = i; S.chosen = list[i].key; if (!same || phone.matches) words(); redraw(); if (phone.matches) uncover();
  }
  // on a phone the sheet must not cover the tile it is about
  function uncover() { const q = rects[chosenI], z = zoom(), sheet = plate.getBoundingClientRect(), low = stage.getBoundingClientRect().top + (q.y + q.w + 50) * z - sheet.top; if (sheet.height && low > 0) scrollBy({ top: low, behavior: still ? 'auto' : 'smooth' }); }
  function relist(top) {                              // the filter, the order or the search changed
    list = artists(); chosenI = Math.max(0, list.findIndex(a => a.key === S.chosen)); if (list[chosenI]) S.chosen = list[chosenI].key;
    rebuild(); if (top) scrollTo(0, 0); words(); redraw();
    const u = new URLSearchParams(); if (S.q.trim()) u.set('q', S.q.trim()); if (S.filter) u.set('filter', S.filter); if (S.sort !== 'name') u.set('sort', S.sort); const s = u.toString();
    here = '/library' + (s ? '?' + s : ''); if (!folding()) try { history.replaceState(history.state, '', here); } catch (e) {}
    const link = $('[data-wall-list]'), csv = $('[data-wall-csv]'), keep = S.sort === 'colour' ? s.replace(/&?sort=colour/, '') : s;
    link.href = '/library?view=table' + (keep ? '&' + keep : ''); csv.href = '/library.csv' + (keep ? '?' + keep : ''); document.dispatchEvent(new Event('cadence:view'));
  }
  let here = location.pathname + location.search;     // the wall's own address
  // a tile unfolds into its artist, or into the album it is; Back folds it up again, with the wall where it was
  let back = 0;
  const placeOf = i => { const q = rects[i]; if (!q) return null; const b = tiles.get(list[i].key), z = zoom(), r = stage.getBoundingClientRect(), w = b ? b.w : q.w, x = b ? b.x : q.x + q.w / 2, y = b ? b.y : q.y + q.w / 2; return { left: r.left + (x - w / 2) * z, top: r.top + (y - w / 2) * z, width: w * z, height: w * z }; };
  function enter(it, album) {
    Fold.open(it.artist, album || (isAlbum(it) ? it.id : 0)).catch(() => { location.reload(); });
  }
  Fold.from = id => { back = scrollY; const it = now(), q = it && it.artist === id && (!phone.matches || touched) ? placeOf(chosenI) : null; if (innerWidth > document.documentElement.clientWidth) document.documentElement.classList.add('fold-gutter'); return q; };
  Fold.host = (id, d) => {
    document.documentElement.classList.remove('fold-gutter'); count(d); if (list.length && (!now() || now().artist !== id)) { const i = list.findIndex(a => a.key === 'a' + id); if (i >= 0) { chosenI = i; S.chosen = list[i].key; } }
    rowsFor = null; words(); place(); scrollTo(0, back); if (!now() || now().artist !== id) return null; reveal(chosenI); dirty = true; const q = placeOf(chosenI); return q && q.top > -q.height && q.top < innerHeight ? q : null;
  };
  Fold.left = () => { stage.focus({ preventScroll: true }); redraw(); };
  // what was got or deleted while the artist was open shows on their tile
  function count(d) {
    const a = byId.get(d.id); if (!a || (a.total === d.total && a.owned === d.owned)) return;
    fetch('/api/wall').then(r => r.json()).then(l => { const n = l.find(v => v[0] === d.id); if (!n) return; for (const k of Object.keys(a)) delete a[k]; Object.assign(a, item(n)); for (const k of sprites.keys()) if (k.startsWith(a.key + '|')) sprites.delete(k); rowsFor = null; words(); redraw(); }).catch(() => {});
  }
  Fold.changed = count; Fold.again = () => redraw();
  function go() { const it = now(); if (it) enter(it); }

  // ---- pointer, keys, controls ----------------------------------------------------------------------------------
  function under(e) {
    const r = stage.getBoundingClientRect(), z = zoom(), x = (e.clientX - r.left) / z, y = (e.clientY - r.top) / z;
    return rects.findIndex(q => x >= q.x && x < q.x + q.w && y >= q.y && y < q.y + q.w);
  }
  // hover picks what you rest on, not what you cross on the way to a button
  let wait = 0, over = -1, hx = 0, hy = 0, ht = 0;
  const calm = () => { clearTimeout(wait); wait = 0; over = -1; };
  stage.addEventListener('pointermove', e => {
    if (e.pointerType === 'touch') return; const i = under(e), t = performance.now(), v = Math.hypot(e.clientX - hx, e.clientY - hy) / Math.max(1, t - ht); hx = e.clientX; hy = e.clientY; ht = t;
    if (i === over && wait) return; clearTimeout(wait); wait = 0; over = i; if (i < 0 || i === chosenI) return;
    wait = setTimeout(() => { wait = 0; choose(i); }, v > .9 ? 150 : 45);
  });
  stage.addEventListener('pointerleave', calm);
  let touch = false; stage.addEventListener('pointerdown', e => { touch = e.pointerType !== 'mouse'; });
  stage.addEventListener('click', e => {
    const i = under(e); calm(); if (i < 0) return;
    if (touch && !(touched && i === chosenI)) choose(i); else { choose(i); enter(list[i]); }
  });
  function step(dx, dy) {
    const a = rects[chosenI]; if (!a) return; let b = -1, m = 1e9;
    rects.forEach((q, j) => { const x = q.x + q.w / 2 - a.x - a.w / 2, y = q.y + q.w / 2 - a.y - a.w / 2, f = x * dx + y * dy; if (j === chosenI || f <= 1) return; const d = f + (Math.abs(x * dy) + Math.abs(y * dx)) * 2.2; if (d < m) { m = d; b = j; } });
    if (b >= 0) { choose(b); reveal(b); }
  }
  function reveal(i) { const q = rects[i], z = zoom(), t = stage.getBoundingClientRect().top + scrollY + q.y * z, head = (cv._top + 40) * z, low = innerHeight - (phone.matches ? 260 : 110) * z; if (t - scrollY < head) scrollTo(0, t - head); else if (t + q.w * z - scrollY > low) scrollTo(0, t + q.w * z - low); }
  function jump(letter) { const i = list.findIndex(a => a.letter === letter); if (i < 0) return; const z = zoom(), t = stage.getBoundingClientRect().top + scrollY + rects[i].y * z; scrollTo(0, Math.max(0, t - (cv._top + 26) * z)); chosenI = i; S.chosen = list[i].key; words(); redraw(); }
  document.addEventListener('keydown', e => {
    if (folding()) return;
    const el = document.activeElement, free = !el || el === document.body || el === stage || el.id === 'main'; if (document.querySelector('dialog[open]') || e.ctrlKey || e.metaKey || e.altKey) return;
    const d = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key];
    if (free && d) { e.preventDefault(); step(...d); }
    else if (free && e.key === 'Enter') { e.preventDefault(); go(); }
  });
  at('go').addEventListener('click', e => { if (!e.ctrlKey && !e.metaKey) { e.preventDefault(); go(); } });
  $$('[data-wf]').forEach(b => b.addEventListener('click', () => { S.filter = b.dataset.wf; $$('[data-wf]').forEach(x => x.setAttribute('aria-pressed', x === b)); relist(true); }));
  order.addEventListener('change', () => { S.sort = order.value; relist(true); });
  search.addEventListener('input', () => { S.q = search.value; if (folding()) { history.pushState(null, '', here); document.documentElement.classList.remove('fold-gutter'); Fold.shut(); } touched = false; findAlbums(); relist(true); });
  search.form.addEventListener('submit', e => { e.preventDefault(); if (list.length) { search.blur(); touched = true; go(); } });

  function drawLetters() {
    letters.hidden = !(scrolls && S.sort === 'name' && !S.q.trim()); if (letters.hidden) return;
    const l = [...new Set(list.map(a => a.letter))]; if (letters.dataset.is === l.join('')) return; letters.dataset.is = l.join('');
    letters.replaceChildren(...l.map(c => { const s = document.createElement('span'); s.textContent = c; return s; }));
  }
  function scrub(e) { const r = letters.getBoundingClientRect(), k = letters.children, i = clamp(Math.floor((e.clientY - r.top) / r.height * k.length), 0, k.length - 1); if (k[i] && k[i].textContent !== letters._at) { letters._at = k[i].textContent; jump(letters._at); } }
  letters.addEventListener('pointerdown', e => { letters.setPointerCapture(e.pointerId); letters._at = null; scrub(e); });
  letters.addEventListener('pointermove', e => { if (letters.hasPointerCapture(e.pointerId)) scrub(e); });
  function lightLetter() { if (letters.hidden || !rects.length) return; const top = -lastY + 20, i = rects.findIndex(q => q.y + q.w > top), c = list[i] && list[i].letter; if (c === letters._on) return; letters._on = c; for (const s of letters.children) s.className = s.textContent === c ? 'on' : ''; }
  // on a phone the sheet goes away once its artist has been scrolled off the screen
  function putAway() { const q = rects[chosenI]; if (phone.matches && touched && q && (q.y + q.w < -lastY - 60 || q.y > -lastY + H + 60)) { touched = false; words(); } }
  addEventListener('scroll', () => redraw(), { passive: true });

  let sized = 0;
  new ResizeObserver(() => { cancelAnimationFrame(sized); sized = requestAnimationFrame(() => { air.size(); rebuild(); place(); if (all.length) words(); redraw(); }); }).observe(stage.parentElement);
  addEventListener('resize', () => { air.size(); rebuild(); place(); redraw(); });
  Look.onCover(id => {
    dirty = true; if (art.some(a => a[1].art === id)) paintRows();
    const t = cover(id, id), h = hueOf(t.sky); if (hues[id] !== h) { hues[id] = h; clearTimeout(huesDue); huesDue = setTimeout(() => { try { localStorage.setItem('cadence.hues', JSON.stringify(hues)); } catch (e) {} }, 1500); }
  });
  const KEEP = 'cadence.wall';
  addEventListener('pagehide', () => { try { sessionStorage.setItem(KEEP, JSON.stringify({ y: folding() ? back : scrollY, chosen: S.chosen, url: here })); } catch (e) {} });

  fetch('/api/wall').then(r => { if (!r.ok) throw 0; return r.json(); }).then(d => {
    all = d.map(item); byId = new Map(all.map(a => [a.id, a]));
    if (!all.length) { put(foot, ''); none.hidden = false; none.querySelector('h2').textContent = 'No artists yet'; none.querySelector('p').textContent = 'Import your library, or add someone you like.'; none.querySelector('a').textContent = 'Add an artist'; return; }
    let was = null; const nav = performance.getEntriesByType('navigation')[0]; if (nav && nav.type !== 'navigate') try { was = JSON.parse(sessionStorage.getItem(KEEP)); } catch (e) {}
    const m = /^#a(\d+)$/.exec(location.hash); if (m && byId.has(+m[1])) { S.chosen = 'a' + m[1]; was = null; }          // "< Library" from an artist's own page
    if (was && was.url !== location.pathname + location.search) was = null; if (was) { S.chosen = was.chosen; back = was.y; }
    air.size(); place(); if (S.q.trim()) findAlbums(); relist(false); place(); if (was) scrollTo(0, was.y); else if (m) { touched = true; words(); reveal(chosenI); } place(); redraw = Look.run((t, dt, sky) => { Fold.tick(t, dt, sky); draw(t, dt, sky); }); lightLetter();
  }).catch(() => { put(foot, 'Cadence could not read your library. Reload the page to try again.'); });
})();
