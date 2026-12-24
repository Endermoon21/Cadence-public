// Add: the orbit, a map you can zoom. Everything has what belongs to it going round it: the search has its answers, an artist
// their albums, an album every copy people are sharing. What is yours rides the inner ring, what is new to you the outer one,
// and the rings are painted from the covers that ride them. Choosing something flies you to it, Back flies you out again.
// An album's copies are rings: thick is higher quality, a gap is a song that person lacks, and the ring turns as fast as they
// send. While it comes in, each song that has really landed in the library leaves the ring and drops into the cover.
(function () {
  const root = document.querySelector('[data-orbit]'); if (!root || !window.Look) return;
  const { N, BAYER, clamp, still } = Look, $ = s => root.querySelector(s), el = {};
  for (const k of ['stage', 'ask', 'say', 'tabs', 'back', 'plate', 't', 'k', 'a', 'why', 'warn', 'which', 'songs', 'large', 'tick', 'copies', 'go', 'more', 'dsd', 'no', 'stop', 'open', 'list', 'jobs', 'note', 'foot', 'aslist']) el[k] = $('[data-' + k + ']');
  const input = $('#q'), fg = $('.orb-fg'), phone = matchMedia('(max-width: 760px)'), TAU = Math.PI * 2, FONT = '"Atkinson Hyperlegible", sans-serif';
  const SRC = { tidal: 'Tidal', musicbrainz: 'MusicBrainz', ytm: 'YouTube Music' }, SERVE = root.dataset.serve === '1';
  const ease = k => k < .5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2, lerp = (a, b, k) => a + (b - a) * k, hash = s => { let h = 7; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 999983; return h + 1; };
  const some = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's'), and = l => l.length > 1 ? l.slice(0, -1).join(', ') + ' and ' + l[l.length - 1] : l[0] || '';
  const put = (e, text) => { if (e.textContent !== text) e.textContent = text; }, size = b => b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB';
  const url = (p, o) => { const s = Object.entries(o).filter(([, v]) => v).map(([k, v]) => k + '=' + encodeURIComponent(v)).join('&'); return p + (s ? '?' + s : ''); };
  // [status, answer]; status 0 when Cadence itself cannot be reached
  const call = (path, body) => fetch(path, body === undefined ? { headers: { Accept: 'application/json' } } : { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body) })
    .then(r => r.json().catch(() => ({ error: 'The server gave an answer Cadence could not read.' })).then(j => [r.status, j])).catch(() => [0, { error: 'Could not reach Cadence.' }]);
  const wait = ms => new Promise(f => setTimeout(f, ms));

  // ---- things: one object per artist or album, however often it turns up -------------------------------------------
  const things = new Map();
  function thing(r) {
    let it = things.get(r.kind + r.key); if (!it) things.set(r.kind + r.key, it = { kind: r.kind, key: r.key, seed: hash(r.key), id: 0, art: [], discs: [], have: '', owned: 0, total: 0, al: null });
    if (it.id && !r.id) { for (const k of ['pick', 'why', 'from', 'start', 'plays']) if (r[k] !== undefined) it[k] = r[k]; return it; }   // the library knows it better
    Object.assign(it, r); it.n = r.kind === 'album' ? r.title : r.name; it.a = r.artist || ''; if (r.kind === 'album') count(it); return it;
  }
  function count(it) { it.total = it.have.length; it.owned = it.total - it.have.split('b').length + 1; }
  // 0: all of it is here, 1: some of it, 2: nothing
  const state = it => it.owned ? it.owned >= it.total ? 0 : 1 : 2, mine = it => it.kind === 'artist' ? it.id > 0 : it.owned > 0;
  const arts = it => it.kind === 'album' ? (it.id ? [it.id] : []).concat(it.art || []) : it.id ? [] : (it.art || []);

  // ---- where everything goes ---------------------------------------------------------------------------------------
  const G = { W: 0, H: 0 };
  function measure() {
    const small = phone.matches, shell = document.querySelector('.shell'), z = shell.getBoundingClientRect().width / (shell.offsetWidth || 1) || 1, W = root.clientWidth, top = (root.getBoundingClientRect().top + scrollY) / z, H = Math.round(Math.max(small ? 470 : 540, innerHeight / z - top - (small ? 66 : 0)));
    if (!W || (W === G.W && H === G.H && small === G.small)) return false;
    Object.assign(G, { W, H, small, z }); root.style.height = H + 'px';
    if (small) {
      const k = clamp(H / 722, .7, 1.25), s = Math.round(clamp(90 * k, 62, 96)), cap = Math.max(3, Math.floor(W / 128)), ring = (r, w) => ({ r: r * k, s: w, cap, lw: 124 });
      Object.assign(G, { C: [[W / 2, 36], [W / 2, 60], [W / 2, 60 + 116 * k]], size: [60, 90 * Math.min(1, k + .1), 105 * k], hub: 0, R: [[ring(172, s * .74), ring(332, s), ring(496, s)], [ring(146, s * .74), ring(286, s)]], r0: 83 * k, th: [9 * k, 15 * k, 20 * k], gap: 6 * k, block: 4, band: 10, lines: 2, base: Math.PI, dir: -1 });
    } else {
      const side = Math.min(320, W * .34), cx = Math.min(W / 2, (W - side) / 2), s = clamp(H * .108, 60, 100), r = cc => Math.min(H / 2 - 26 - s / 2, cc - 78), rings = R => { const q = R * .6, w = s * .7; return [{ r: q, s: w, cap: clamp(Math.floor(TAU * q / 116), 5, 9), lw: 118 }, { r: R, s, cap: clamp(Math.floor(TAU * R / 138), 7, 14), lw: 134 }]; };
      const A = rings(r(W / 2)), B = rings(r(cx)), y = H / 2 - 18, k = B[1].r / 340, w = 210 * k;
      Object.assign(G, { side, C: [[W / 2, y], [cx, y], [cx, y]], size: [0, clamp((B[0].r - B[0].s / 2 - 46) * 1.7, 90, 190), w], hub: A[0].r - A[0].s / 2 - 13, R: [A, B], r0: w * .76, th: [15 * k, 28 * k, 38 * k], gap: 9 * k, block: 6 * Math.max(.8, k), band: 12, lines: 1, base: 0, dir: 1 });
    }
    strips.clear(); labels.clear(); air.W = 0; air.size(); for (const p of stack) for (const b of p.all.values()) b.s = 0;
    const h = small ? 0 : clamp(G.R[0][0].r - 66, 96, 140), st = el.ask.style; if (small) st.cssText = ''; else st.cssText = `left:${W / 2 - h}px;top:${G.C[0][1] - 50}px;width:${2 * h}px`;      // clear of the names on the inner ring
    el.say.style.cssText = small ? '' : `left:${W / 2 - h * .9}px;top:${G.C[0][1] + 12}px;width:${h * 1.8}px`;
    el.plate.style.cssText = small ? '' : `width:${side() - 28}px;top:${clamp(H * .12, 66, 150)}px;--room:${H - clamp(H * .12, 66, 150)}px`; return true;
  }
  const side = () => G.side || 300;

  // ---- places: the search at the bottom, then whatever you have flown to -------------------------------------------
  const place = (kind, it) => ({ kind, it, d: kind === 'search' ? 0 : kind === 'artist' ? 1 : 2, all: new Map(), rot: [0, 0, 0], vel: [0, 0, 0], to: [null, null, null], n: [0, 0, 0], k: kind === 'search' ? 1 : 0, on: true, rings: [] });
  const stack = [place('search', null)], top = () => { for (let i = stack.length - 1; i > 0; i--) if (stack[i].on) return stack[i]; return stack[0]; };
  const S = { q: '', res: [], i: 0, over: null, tab: 'you', start: null, asking: [], silent: [], off: !SERVE, error: '', all: true, ci: 0, co: -1, jobs: [], gone: null };
  const ringsOf = p => G.R[p.d] || [], limits = n => n <= 3 ? [(n - 1) / 2, (n - 1) / 2] : [1, n - 2];
  function arrange(p, list) {
    const keep = new Set(), R = ringsOf(p), by = R.map(() => []); if (!R.length) return;
    list.forEach(it => { let r = (S.you && !p.d ? it.plays !== undefined && !it.pick : mine(it)) ? 0 : 1; if (r && R[2] && by[1].length > by[2].length) r = 2; by[r].push(it); });
    by.forEach((l, r) => { p.n[r] = l.length; l.forEach((it, j) => { const key = it.kind + it.key; keep.add(key); let b = p.all.get(key); if (!b) p.all.set(key, b = { it, r: R[r].r + (still ? 0 : 240), a: null, s: 0, o: 0 }); Object.assign(b, { it, ring: r, j, gone: false }); }); });
    for (const [k, b] of p.all) if (!keep.has(k)) b.gone = true;
    // each artist you play sits in the middle of the picks they led to, so the lines are short and never cross
    if (tied(p)) by[0].forEach(a => { const at = by[1].map((it, j) => (it.from || [])[0] === a.key ? j : -1).filter(j => j >= 0); if (at.length) p.all.get(a.kind + a.key).j = at.reduce((x, y) => x + y, 0) / at.length * by[0].length / by[1].length; });
    if (G.small) by.forEach((l, r) => { p.rot[r] = clamp(p.rot[r], ...limits(l.length)); });
  }

  // ---- asking: your library answers at once, the catalogues when they can ------------------------------------------
  let turn = 0, typing = 0;                                // answers to an older question are dropped
  const you = () => S.tab === 'you' && !S.q && !!S.start && S.start.picks.length > 0;
  function merge(list, more) { const have = new Set(list); for (const r of more) { const it = thing(r); if (!have.has(it)) { have.add(it); list.push(it); } } return list; }
  function rest() {                                        // nothing typed: the picks, or albums you miss
    S.res = []; if (!S.start) return;
    if (S.tab === 'you') {                                 // as many picks as fit the ring at once, beside the artist they come from
      const P = S.start.played.map(thing), at = it => { const i = P.findIndex(a => (it.from || [])[0] === a.key); return i < 0 ? 99 : i; }, room = G.small ? 99 : G.R[0][1].cap; P.forEach(a => { delete a.pick; });
      const L = S.start.picks.map(thing).slice(0, room).sort((a, b) => at(a) - at(b)); S.res = [...P.filter((a, i) => L.some(b => at(b) === i)), ...L];
    }
    else S.res = S.start.gaps.map(thing).filter(it => state(it));
  }
  function show(fresh) { S.you = you(); const p = stack[0]; if (fresh) { p.rot = G.small ? [1, 1, 1] : [0, 0, 0]; p.vel = [0, 0, 0]; S.i = 0; } arrange(p, S.res); words(); }
  async function search(q, now) {
    const my = ++turn; clearTimeout(typing); S.q = q; S.over = null; S.asking = []; S.silent = []; S.error = ''; address();
    if (!q) { rest(); show(true); return; }
    S.res = []; if (SERVE) S.asking = ['tidal', 'musicbrainz', 'ytm']; S.fresh = true;
    call(url('/api/orbit/find', { q })).then(([, j]) => { if (my !== turn) return; merge(S.res, j.results || []); S.res.sort((a, b) => a.id && !b.id ? -1 : b.id && !a.id ? 1 : 0); show(S.fresh); S.fresh = false; });
    words(); if (!SERVE || q.length < 2) { S.asking = []; return; }
    await wait(now ? 0 : 320); if (my !== turn) return; const list = [];
    await ask({ kind: 'all', q }, () => my === turn, rows => { merge(S.res, rows); show(S.fresh); S.fresh = false; }, list);
  }
  // asks until every catalogue has answered or three tries are up; `S.silent` is who never did
  async function ask(params, still_on, got) {
    for (let n = 0; n < 4; n++) {
      const [code, j] = await call(url('/api/orbit/ask', { ...params, quick: n ? '' : 1 })); if (!still_on()) return;
      if (code !== 200 || j.off || j.error) { S.asking = []; S.silent = []; S.error = j.error || (j.off ? '' : 'Could not reach Cadence.'); words(); return; }
      const s = j.sources || {}, late = Object.keys(s).filter(k => s[k] !== 'ok'), again = late.filter(k => s[k] !== 'error'); S.asking = again; S.silent = late; got(j.results || []); words();
      if (!again.length || n === 3) { S.asking = []; words(); return; }
      await wait(n ? 1200 : again.includes('tidal') ? 1500 : 150); if (!still_on()) return;
    }
  }

  // ---- flying ------------------------------------------------------------------------------------------------------
  const where = () => { const p = top(); return p.d === 2 ? url('/add', { artist: p.it.a, album: p.it.n }) : p.d ? url('/add', { artist: p.it.n }) : url('/add', { q: S.q }); };
  const depth = () => stack.filter(p => p.on).length;
  function address(push) { const u = where(); if (push) history.pushState({ d: depth() }, '', u); else history.replaceState({ d: depth() }, '', u); el.aslist.href = u + (u.includes('?') ? '&' : '?') + 'view=list'; }
  function fly(it, quiet) {
    if (!it) return; turn++; clearTimeout(typing); S.asking = []; S.silent = []; S.over = null; S.co = -1; S.error = '';
    const from = top(); while (stack[stack.length - 1] !== from) stack.pop();
    const p = place(it.kind, it); if (still || quiet) p.k = 1; if (G.small) p.rot = [1, 1, 1]; stack.push(p); if (!quiet) address(true); else el.aslist.href = where() + '&view=list';
    if (it.kind === 'artist') openArtist(p); else openAlbum(p);
    if (!quiet && (document.activeElement === input || document.activeElement === document.body)) { input.blur(); el.stage.focus({ preventScroll: true }); } words();
  }
  function back() {
    const p = top(); if (!p.d) { if (input.value) { input.value = ''; search(''); } return; }
    turn++; p.on = false; S.over = null; S.co = -1; S.asking = []; S.silent = []; S.error = ''; const q = top();
    if (q.d) arrange(q, shelf(q.it)); else if (!S.q) { rest(); show(); } else show(); if (q.d === 1 && !q.it.done) openArtist(q); address(); words();
  }
  const leave = () => { if (depth() > 1 && history.state && history.state.d === depth() && walked) history.back(); else back(); };
  let walked = 0;
  addEventListener('popstate', e => { const d = e.state && e.state.d || 1; if (d < depth()) while (depth() > d) back(); else arrive(new URLSearchParams(location.search)); });
  async function arrive(q) {                                // opened at an address
    const artist = q.get('artist'), album = q.get('album'), text = q.get('q') || '', p = top(), stay = p.d === 1 && album && p.it.n === artist;      // forward, from an artist into one of their albums
    if (!stay) while (depth() > 1) { stack[stack.length - 1].on = false; stack.pop(); }
    if (artist && album) { const [, j] = await call(url('/api/orbit/album', { artist, album })); fly(thing(j.key ? j : { kind: 'album', key: (artist + '|' + album).toLowerCase(), title: album, artist, year: '', type: '' }), true); }
    else if (artist) { const [, j] = await call(url('/api/orbit/artist', { name: artist })); fly(thing(j.artist || { kind: 'artist', key: artist.toLowerCase(), name: artist }), true); }
    else { input.value = text; search(text, true); }
  }

  // ---- an artist ---------------------------------------------------------------------------------------------------
  const full = b => b.type === 'album' || b.type === 'ep' || b.type === 'live';
  const shelf = it => { const l = it.al || [], f = l.filter(full); return f.length ? f : l; };
  async function openArtist(p) {
    const it = p.it, my = turn, on = () => my === turn && top() === p; arrange(p, shelf(it));
    if (it.id || !it.done) { const [, j] = await call(url('/api/orbit/artist', { name: it.n })); if (!on()) return; if (j.artist) { thing(j.artist); it.al = merge([], j.albums); it.done = !it.partial || !SERVE; arrange(p, shelf(it)); if (it.done) { words(); return; } } }
    if (it.done || !SERVE) { words(); return; }
    it.al = it.al || []; S.asking = ['tidal']; words();
    await ask({ kind: 'releases', q: it.n, ref: it.tidal_id || '' }, on, rows => { merge(it.al, rows); if (!it.id) it.al.sort((a, b) => (a.year || '9') < (b.year || '9') ? -1 : 1); arrange(p, shelf(it)); }); if (on()) { it.done = !S.silent.length && !S.error; words(); }
  }
  async function addArtist(it, as) {
    const job = it.job = { text: 'Asking Tidal who that is', busy: true }; words(); let id = as || it.tidal_id;
    const fail = (text, names) => { it.job = { text, bad: true, names }; words(); };
    for (let n = 0, j, code; ; n++) {                       // the server only adds an artist it has just been shown
      [code, j] = await call('/add/artist/find', { q: it.n }); if (code === 429 && n < 4) { await wait(2100); continue; }
      if (code !== 200) return fail(j.error || 'Tidal did not answer. Try again in a moment.');
      const same = j.results.filter(r => id ? r.tidal_id === id : r.name.toLowerCase() === it.n.toLowerCase());
      if (same.length !== 1) return fail(same.length ? 'Tidal knows several artists by that name. Choose the right one.' : 'Tidal does not list them, and that is where Cadence starts.', same.length > 1 ? same : null);
      id = same[0].tidal_id; if (same[0].artist_id && !same[0].needs_sync) { const [, k] = await call(url('/api/orbit/artist', { name: it.n })); if (k.artist) thing(k.artist); it.job = null; words(); return; } break;
    }
    const body = { tidal_id: id }; if (S.all) { body.discography = true; body.types = ['album', 'ep']; } const [code, j] = await call('/add/artist/start', body); if (code !== 202) return fail(j.error || 'They could not be added.');
    job.text = 'Listing everything they made'; words();
    for (let miss = 0; miss < 8;) {
      await wait(1200); const [c, s] = await call('/add/artist/job/' + j.job); if (!c || c >= 500) { miss++; continue; } miss = 0;
      const busy = Object.entries(s.lanes || {}).filter(([, l]) => l.state === 'running' || l.state === 'waiting').map(([k]) => ({ mb: 'MusicBrainz', tidal: 'Tidal', ytm: 'YouTube Music' })[k]).filter(Boolean); if (busy.length) { job.text = 'Listing everything they made. ' + and(busy) + (busy.length > 1 ? ' are' : ' is') + ' still to come.'; words(); }
      if (s.state === 'starting' || s.state === 'running') continue; if (s.state === 'failed') return fail('That did not finish: ' + (s.error || 'unknown error') + '.');
      const [, k] = await call(url('/api/orbit/artist', { name: it.n })); if (k.artist) { thing(k.artist); it.al = merge([], k.albums); }
      const d = s.discography || {}; it.job = { ok: true, text: s.state === 'paused' ? 'Tidal is resting. They are in your library, and the rest follows by itself.' : d.state === 'queued' ? (d.releases ? some(d.releases, 'album') + ', ' + some(d.tracks || 0, 'song') : 'Their albums') + ' joined the download line.' : d.state === 'not_queued' ? 'They are in, but the downloads were not queued: ' + (d.reason || 'unknown reason') : 'Their new releases will show up on Home.', bad: d.state === 'not_queued' };
      const p = top(); if (p.it === it) arrange(p, shelf(it)); words(); feed(); return;
    }
    fail('Lost touch with Cadence. They may still be on their way in: look at Activity.');
  }
  async function getRest(it) {                              // an artist of yours: what is missing, then the download line
    const types = ['album', 'ep'];
    if (it.job && it.job.sure) { it.job = { text: 'Joining the download line', busy: true }; words(); const [c, j] = await call('/add/artist/queue', { artist_id: it.id, types, confirm: true }); it.job = c === 202 ? { ok: true, text: some(j.releases || 0, 'album') + ' joined the download line.' } : { bad: true, text: j.error || 'They could not be queued.' }; words(); feed(); return; }
    it.job = { text: 'Counting what is missing', busy: true }; words(); const [c, j] = await call('/add/artist/preview', { artist_id: it.id, types });
    it.job = c !== 200 ? { bad: true, text: j.error || 'Could not check.' } : j.reason ? { bad: true, text: j.reason } : j.already_queued ? { ok: true, text: 'They are in the download line already.' } : !(j.tracks > 0) ? { ok: true, text: 'Nothing is missing.' }
      : { sure: j.tracks, text: some(j.tracks, 'song') + ' missing from ' + some(j.releases, 'album') + '.' + (j.per_run_cap > 0 && j.releases > j.per_run_cap ? ' ' + j.per_run_cap + ' come in at a time.' : '') }; words();
  }

  // ---- an album: who has it ----------------------------------------------------------------------------------------
  const unusable = (f, sl) => sl.state !== 'ok' ? 'off' : !f.lossless ? 'only lossy files' : f.flac === false ? 'not FLAC' : f.total == null ? 'not checked' : f.total && f.matched / f.total < .5 ? 'too few of the songs' : '';
  function openAlbum(p) { const it = p.it; if (!it.id && !it.asked) { it.asked = true; call(url('/api/orbit/album', { artist: it.a, album: it.n })).then(([, j]) => { if (j.key) { thing(j); words(); } }); } if (state(it) && SERVE && !jobOf(it) && !(it.find && it.find.done)) find(p); }
  async function find(p, fresh) {
    const it = p.it, my = turn, on = () => my === turn && top() === p, F = it.find = { copies: [], i: 0, wait: 'Asking around on Soulseek', done: false, job: 0 }; words();
    let id = 0; for (let n = 0; ; n++) {
      const [c, j] = await call('/add/find/search', { artist: it.a, album: it.n, ...(fresh ? { fresh: true } : {}) }); if (!on()) { if (it.find === F && !F.done) it.find = null; return; }
      if (c === 202) { id = j.job; break; } if (c === 409 && n < 40) { F.wait = 'Another search is still going. This one is next'; words(); await wait(3000); if (!on()) { it.find = null; return; } continue; } F.done = true; F.error = j.error || 'The search could not start.'; words(); return;
    }
    F.wait = 'Asking around on Soulseek';
    for (let miss = 0; ;) {
      const [c, j] = await call('/add/find/job/' + id); if (!on()) { if (!F.done) it.find = null; return; }
      if (!c || c >= 500) { if (++miss > 8) { F.done = true; F.error = 'Lost touch with Cadence.'; words(); return; } await wait(Math.min(9000, 700 * 2 ** miss)); continue; } miss = 0;
      if (j.state === 'starting' || j.state === 'running') { if (j.partial) read(it, F, j.partial); words(); await wait(700); continue; }
      F.done = true; if (j.state === 'done') { F.job = id; read(it, F, j.result, true); if (F.copies.length) check(it, F); else if (F.tidal) check(it, F); } else F.error = c === 404 ? 'That search is gone. Ask again.' : 'The search failed: ' + (j.error || 'unknown error') + '.'; words(); return;
    }
  }
  function read(it, F, res, final) {                        // the server's folders as rings, the one to take first
    const sl = res.soulseek, cat = res.catalog, was = F.copies[F.i], old = new Map(F.copies.map(c => [c.who + c.f, c])); F.bad = [];
    const l = sl.folders.map((f, i) => {
      const why = unusable(f, sl); if (why) { F.bad.push(why); return null; } const s = new Array(f.total).fill(0); f.links.forEach(x => { if (x[1] < s.length) s[x[1]] = 1; });
      const c = old.get(f.peer + f.folder) || { who: f.peer, f: f.folder }; return Object.assign(c, { i, s, n: f.matched, t: f.total, hi: f.bit_depth > 16 || f.sample_rate > 48000 ? 1 : 0, bits: f.bit_depth, rate: f.sample_rate, sp: f.speed / 1e6, w: f.free_slot ? 0 : f.queue || 1, cand: f.candidate });
    }).filter(Boolean), best = l.findIndex(c => c.n === c.t); if (best > 0) l.unshift(...l.splice(best, 1));
    F.copies = l; F.i = Math.max(0, l.indexOf(was)); F.off = sl.state !== 'ok' && final ? sl.message || 'Soulseek is off right now.' : ''; F.partial = sl.partial; F.cat = final ? cat.candidates : [];
    if (final) { const t = (cat.eligible || []).map(i => cat.candidates[i]).filter(c => c && c.source === 'tidal' && c.dto && c.tracks.length).sort((a, b) => b.score - a.score)[0]; F.tidal = !l.length && t ? { idx: t.idx, t: t.tracks.length } : null; }
    const c = l[F.i] || null, k = c && cat.candidates[c.cand]; if (k && !it.id) it.songs = k.tracks.length; else if (F.tidal && !it.id) it.songs = F.tidal.t;
  }
  // what getting this copy would do, asked before the button works: where it goes, how big it is, and anything odd about it
  async function check(it, F, cand) {
    const c = F.copies[F.i]; if (c && c.dsd) { words(); return; } const n = F.seq = (F.seq || 0) + 1; F.pv = null; F.pvErr = ''; words();
    const [code, j] = await (c ? call('/add/find/preview', { job: F.job, folder: c.i, candidate: cand == null ? null : cand, override: !!F.over }) : call('/add/find/tidal-preview', { job: F.job, candidate: cand == null ? F.tidal.idx : cand })); if (F.seq !== n) return;
    if (code === 200) F.pv = j; else F.pvErr = j.error || 'Could not check this copy.'; words();
  }
  const pick = i => { const p = top(), F = p.it && p.it.find; if (!F || !F.copies[i]) return; F.i = i; F.over = false; if (F.done) check(p.it, F); words(); };
  // the copies held against another release than the one Cadence thought of: how many of its songs does each have?
  async function compare(it, F, idx) {
    F.seq = (F.seq || 0) + 1; F.pv = null; F.pvErr = ''; F.pin = true; words(); const [c, j] = await call('/add/find/candidate', { job: F.job, candidate: idx }); if (it.find !== F) return; F.pin = false;
    if (c !== 200) { F.pvErr = j.error || 'Could not compare with that release.'; words(); return; } F.pinned = idx; read(it, F, j.result, true); if (F.copies.length || F.tidal) check(it, F, F.copies.length || F.cat[idx].source === 'tidal' ? idx : null); else words();
  }
  async function get(it) {
    const F = it.find, c = F.copies[F.i]; F.going = true; words();
    if (c && c.dsd) { const [code, j] = await call('/add/grab/' + c.dsd.id, {}); F.going = false; if (code === 202) { it.dsd = 'The DSD copy joined the download line. It goes to the DSD folder for the HiBy, next to your library.'; F.copies = F.copies.filter(k => !k.dsd); F.i = 0; feed(); } else it.dsd = j.error || 'The download could not start.'; words(); return; }
    const who = F.pv.identity.idx, [code, j] = await (c ? call('/add/find/get', { job: F.job, folder: c.i, candidate: who, override: !!F.over, confirm: true }) : call('/add/find/tidal-get', { job: F.job, candidate: who, confirm: true })); F.going = false;
    if (code !== 202) { F.pvErr = j.error || 'The download could not start.'; words(); return; }
    const need = F.pv.tracks.map((t, i) => t.status === 'download' ? i : -1).filter(i => i >= 0); it.get = { id: j.job, need, t: F.pv.tracks.length, got: 0, row: 0, st: 'queued', c: c || { who: '', hi: 0, sp: 1.4, tidal: true, s: new Array(F.pv.tracks.length).fill(1), t: F.pv.tracks.length } }; S.gets.push(it); words(); follow(it); feed();
  }
  async function follow(it) {                               // the download this page started, until it ends
    const g = it.get; for (let miss = 0; miss < 12;) {
      const [c, j] = await call('/add/find/job/' + g.id); if (!c || c >= 500) { miss++; await wait(3000); continue; } if (c === 404) break; miss = 0;
      const p = j.progress || {}, m = j.summary || {}; g.row = j.job_row || g.row; g.st = j.state; g.ahead = j.position || 0; g.got = Math.max(g.got, Math.min(g.need.length, p.done || 0));
      if (j.state === 'queued' || j.state === 'starting' || j.state === 'running') { words(); await wait(1500); continue; }
      const n = m.placed || 0; g.end = j.state === 'done' && n >= g.need.length ? 'ok' : j.state === 'done' && n ? 'part' : 'bad';
      g.text = j.state === 'cancelled' ? 'Cancelled.' + (j.kept ? ' ' + some(j.kept, 'song') + ' already here stay.' : '') : j.state === 'failed' ? 'It stopped: ' + (j.error || 'unknown error') + '.' : g.end === 'ok' ? '' : n ? n + ' of ' + some(m.to_download || g.need.length, 'song') + ' came in. ' + (m.held_lossy ? m.held_lossy + ' were only lossy.' : 'The rest could not be had from them.') : m.held_lossy ? 'Tidal only has it lossy, so nothing was added.' : 'Nothing came through.';
      break;
    }
    S.gets = S.gets.filter(x => x !== it); if (!g.end) { g.end = 'bad'; g.text = 'Lost touch with that download. Look at Activity.'; }
    const [, j] = await call(url('/api/orbit/album', { artist: it.a, album: it.n })); if (j.key) landed(it, j); if (g.end === 'ok' && top().it === it) flash = 1; if (g.end !== 'ok') it.find = null; words(); feed();
  }
  function landed(it, r) {                                  // songs that are in the library now and were not a moment ago
    const old = it.have; thing({ ...r, key: it.key }); if (top().it !== it) return; const fresh = []; [...it.have].forEach((c, i) => { if (c !== 'b' && old[i] !== c && (old.length === it.have.length ? old[i] === 'b' : old.length === 0)) fresh.push(i); }); if (jobOf(it)) fresh.slice(0, 30).forEach((i, k) => setTimeout(() => drop(it, i), k * 120));
  }
  // every download there is, also the ones started elsewhere
  S.gets = []; let feedTag = '', feedTimer = 0;
  async function feed() {
    clearTimeout(feedTimer); let busy = false;
    if (!document.hidden) try {
      const r = await fetch('/api/activity', { headers: feedTag ? { 'If-None-Match': feedTag } : {}, cache: 'no-store' });
      if (r.status === 200) { feedTag = r.headers.get('ETag') || ''; const d = await r.json(); S.jobs = d.items.filter(i => i.st === 'run' || i.st === 'wait'); for (const i of S.jobs) { const it = i.release && [...things.values()].find(t => t.kind === 'album' && (t.id === i.release || (t.get && t.get.row === i.job))); if (it && i.have) { if (it.have !== i.have) landed(it, { ...it, kind: 'album', title: it.n, artist: it.a, id: i.release, have: i.have }); it.feed = i; } } words(); }
      busy = S.jobs.length > 0;
    } catch (e) {} clearTimeout(feedTimer); feedTimer = setTimeout(feed, busy || S.gets.length ? 3000 : 20000);
  }
  const jobOf = it => it.get && !it.get.end ? it.get : it.id ? S.jobs.find(j => j.release === it.id) || null : null;
  async function dsd(it) {
    if (it.dsd) return; it.dsd = 'Asking for a DSD copy. This takes a minute or two.'; words(); const [c, j] = await call('/add/dsd/' + it.id + '/run', {}); if (c !== 200) { it.dsd = j.error || 'The DSD search failed.'; words(); return; }
    const [, d] = await call('/add/dsd/' + it.id), l = (d.results || []).filter(r => r.grabbable && r.tracks.length).slice(0, 3); it.dsd = l.length ? '' : d.dsd && !d.dsd.wanted ? 'Every song already has a DSD copy.' : 'Nobody has a DSD copy right now.'; const F = it.find || (it.find = { copies: [], i: 0, done: true, bad: [] });
    F.copies = F.copies.filter(k => !k.dsd).concat(l.map(r => { const t = it.total || r.missing, s = new Array(t).fill(0); r.tracks.forEach((x, k) => { const at = x.disc > 1 ? k : (x.number || k + 1) - 1; if (at < t) s[at] = 1; }); return { who: r.label, f: 'dsd' + r.id, hi: 2, s, n: r.covers, t, sp: 1, w: 0, dsd: r, q: r.quality }; })); if (l.length) F.i = F.copies.findIndex(k => k.dsd); words();
  }

  // ---- words -------------------------------------------------------------------------------------------------------
  function sub(it) {
    const p = top(); if (S.you && !p.d) { if (it.pick) return it.kind === 'album' ? 'By ' + it.a : 'Like ' + it.why[0]; return it.plays ? some(it.plays, 'play') : it.id ? 'Artist, yours' : 'Artist'; }
    if (it.kind === 'artist') return it.id ? 'Artist, yours' : 'Artist, new to you'; const s = state(it); return s === 0 ? 'You have it' : s === 1 ? 'You have ' + it.owned + ' of ' + it.total : p.d === 1 ? [it.year, it.type === 'ep' ? 'EP' : ''].filter(Boolean).join(', ') || 'Album' : it.a;
  }
  const quality = c => c.dsd ? c.q : (c.bits || 16) + '-bit' + (c.rate > 48000 ? ', ' + +(c.rate / 1000).toFixed(1) + ' kHz' : '');
  let listed = null, listedKey = '';
  function words() {
    const p = top(), it = p.it, n = S.res.length, o = S.over, w = S.asking[0], st = S.start; root.dataset.at = p.kind; root.dataset.empty = !p.d && !n ? 1 : 0;
    let a = '', b = '';
    if (!p.d) {
      const h = S.res[S.i]; if (o) { a = o.n; b = S.you && o.pick ? (o.kind === 'album' ? o.a + '. ' : o.start ? 'Start with ' + o.start + '. ' : '') + 'Because you play ' + (o.kind === 'album' ? 'them a lot.' : and(o.why.slice(0, 2)) + '.') : o.kind === 'artist' ? sub(o) + '.' + (o.albums ? ' ' + some(o.albums, 'album') + '.' : o.detail ? ' ' + o.detail + '.' : '') : o.a + '. ' + (o.total ? state(o) === 0 ? 'You have it.' : state(o) === 1 ? 'You have ' + o.owned + ' of ' + o.total + '.' : some(o.total, 'song') + ', not yours yet.' : o.year ? 'From ' + o.year + '.' : 'Not yours yet.'); }
      else if (!S.q) b = !st ? 'Fetching what is around' : S.you ? 'Picked for you, from what you\u2019ve been playing.' : S.tab === 'you' ? '' : n ? 'Albums with songs missing, and ones you don\u2019t have.' : 'Nothing is missing. Search for something new.';
      else if (!n) { a = w ? '' : 'Nothing by that name'; b = w ? 'Asking ' + SRC[w] : S.off ? 'Only your own library can answer until the download server is connected.' : 'Check the spelling, or try fewer letters.'; }
      else { a = h && !G.small ? h.n : ''; b = w ? 'Still asking ' + SRC[w] : G.small ? 'Tap anything to go there.' : 'Press Enter to go there.'; }
    }
    put(el.say.firstElementChild, a); put(el.say.lastElementChild, b);
    let t = '', k = '', go = '', dis = false, warn = '', open = '', openText = ''; a = ''; const j = it && p.d === 2 ? jobOf(it) : null;
    if (p.d === 1) {
      const l = shelf(it), J = it.job, miss = it.total - it.owned; t = it.n; k = it.id ? 'Artist, in your library' : 'Artist, new to you'; if (it.id) { open = '/artist/' + it.id; openText = 'Open artist page'; }
      const ys = l.map(x => x.year).filter(Boolean).sort(), span = ys.length > 1 && ys[0] !== ys[ys.length - 1] ? ', ' + ys[0] + ' to ' + ys[ys.length - 1] : '';
      a = J ? J.text : it.id ? (it.owned ? 'You have ' + it.owned + ' of ' + some(it.total, 'song') + '.' : some(l.length, 'album') + ', none of them yours yet.') + (S.asking.length ? ' Asking ' + SRC[S.asking[0]] + ' what else they made.' : '') : S.asking.length ? 'Asking ' + SRC[S.asking[0]] + ' what they made' : l.length ? some(l.length, 'album') + span + '.' : S.off ? '' : 'No albums found.';
      if (J && J.bad) { warn = J.text; a = ''; } if (J && J.busy) { go = 'One moment'; dis = true; } else if (S.off) go = ''; else if (it.id) go = J && J.ok ? '' : J && J.sure ? 'Get ' + some(J.sure, 'song') : miss && it.done ? 'Get what is missing' : ''; else go = J && J.names ? '' : 'Add ' + (it.n.length > 16 ? 'this artist' : it.n); 
    } else if (p.d === 2) {
      const F = it.find, c = F && F.copies[F.i], g = it.get, s = state(it); t = it.n; k = it.a + (it.year ? ', ' + it.year : ''); if (it.id) { open = '/album/' + it.id; openText = 'Open album page'; }
      if (j) {
        const wt = j.st === 'wait' || j.st === 'queued'; if (g && !g.end) { const got = Math.max(g.got, 0); a = wt ? g.ahead > 0 ? 'Waiting for ' + some(g.ahead, 'download') + ' before it.' : 'It starts in a moment.' : got ? got + ' of ' + some(g.need.length, 'song') + ' here.' : 'Waiting for the first song.'; }
        else a = wt ? 'It is in the download line.' : j.total ? (j.done || 0) + ' of ' + some(j.total, 'song') + ' here.' : 'It is on its way.'; go = 'Add something else';
      } else if (s === 0) { a = g && g.end === 'ok' ? (g.need.length === 1 ? 'The song is' : 'All ' + g.need.length + ' songs are') + ' in your library.' : 'You have all ' + some(it.total, 'song') + '.'; go = 'Add something else'; }
      else if (S.off) { a = it.owned ? 'You have ' + it.owned + ' of ' + it.total + '.' : ''; }
      else if (!F) { warn = g && g.text || ''; a = it.owned ? 'You have ' + it.owned + ' of ' + it.total + '.' : ''; go = 'Look for copies'; }
      else if (!F.done) { a = F.wait; go = 'Looking'; dis = true; }
      else if (F.error) { warn = F.error; go = 'Ask again'; }
      else if (c && c.dsd) { a = 'A DSD copy with ' + (c.n >= c.t ? 'every song' : c.n + ' of ' + c.t + ' songs') + '. It goes to the DSD folder for the HiBy, not your library.'; go = 'Get the DSD copy'; dis = F.going; }
      else if (c || F.tidal) {
        const pv = F.pv, get = pv ? pv.tracks.filter(x => x.status === 'download').length : 0; a = c ? (it.owned ? 'You have ' + it.owned + ' of ' + it.total + '. ' : '') + (c.n === c.t ? 'This copy has every song' : 'This copy has ' + c.n + ' of ' + c.t + ' songs') + (c.w ? ', with ' + (c.w === 1 ? '1 person' : c.w + ' people') + ' ahead of you.' : ' and is ready now.') : (F.off ? 'Soulseek is off right now, but Tidal has it.' : F.bad.length ? 'No copy on Soulseek can be used, but Tidal has it.' : 'Nobody on Soulseek has it right now, but Tidal does.');
        if (pv) { a += ' ' + some(get, 'song') + ', ' + size(pv.size) + ', into ' + pv.destination + '.'; warn = pv.refusals.concat(pv.warnings).slice(0, 3).join(' ').replace(/: confirm the override to take it anyway/, ''); } if (F.pvErr) warn = F.pvErr; if (F.pin) a = 'Comparing the copies with that release.';
        go = F.going ? 'One moment' : F.pvErr ? 'Check again' : !pv ? 'Checking' : !pv.can_execute ? '' : !c ? 'Get it from Tidal' : it.owned && get < c.t ? 'Get the ' + (get === 1 ? 'missing song' : get + ' missing') : get < c.t ? 'Get these ' + some(get, 'song') : 'Get this copy'; dis = F.going || !F.pvErr && !pv;
      } else { a = F.pin ? 'Comparing the copies with that release.' : F.off || (F.bad.length ? some(F.bad.length, 'copy').replace('copys', 'copies') + ' turned up, but none can be used: ' + and([...new Set(F.bad)]) + '.' : 'Nobody on Soulseek has it right now.'); go = 'Ask again'; }
    }
    el.plate.hidden = !p.d; put(el.t, t); el.t.title = t; put(el.k, k); put(el.a, a); put(el.warn, warn && warn[0].toUpperCase() + warn.slice(1)); el.warn.hidden = !warn; el.go.hidden = !go; el.go.disabled = !!dis; put(el.go, go);
    el.tick.hidden = !(p.d === 1 && !it.id && !it.job && shelf(it).length && !S.off); if (p.d === 1) put(el.tick.lastElementChild, 'Get ' + (shelf(it).length === 1 ? 'their album' : 'their ' + shelf(it).length + ' albums') + ' too');
    const pk = it && it.pick && !it.id | (it && it.pick && !mine(it)) && !j; el.why.hidden = !(pk && it.why); if (pk && it.why) put(el.why, 'Because you play ' + and(it.why.slice(0, 2)) + '.' + (it.start && p.d === 1 ? ' Start with ' + it.start + '.' : '')); el.no.hidden = !pk;
    el.open.hidden = !open; if (open) { el.open.href = open; put(el.open, openText); } songs(p, it, j);
    const F = it && p.d === 2 && it.find, cs = !!(F && !j && state(it) && F.copies.length && !S.off); const names = p.d === 1 && it.job && it.job.names || null; el.copies.hidden = !cs && !names; el.copies.setAttribute('aria-label', names ? 'Artists' : 'Copies'); el.stop.hidden = !(j && (it.get && !it.get.end ? it.get.row : j.can_cancel)); el.stop.disabled = !!(j && j.stopping); put(el.stop, j && j.stopping ? 'Stopping' : 'Cancel download');
    el.dsd.hidden = !(p.d === 2 && it.id && !S.off && !j && !(F && !F.done) && !(F && F.copies.some(c => c.dsd))); put(el.dsd, it && it.dsd || 'Look for a DSD copy for the HiBy'); el.dsd.disabled = !!(it && it.dsd);
    const key = names ? 'who' + names.map(r => r.tidal_id).join() : cs ? it.key + F.copies.map(c => c.who + c.f + c.n + c.w).join('|') : ''; if (key !== listedKey || (cs && listed !== F)) {
      listedKey = key; listed = F; if (names) el.copies.replaceChildren(...names.map(r => who(it, r))); else el.copies.replaceChildren(...(cs ? F.copies : []).map((c, i) => { const e = document.createElement('button'), [x, y, z] = ['b', 'span', 'span'].map(q => document.createElement(q)); e.type = 'button'; x.textContent = c.who; y.textContent = c.dsd ? 'DSD' : c.w ? c.w + ' ahead of you' : c.sp >= .1 ? c.sp.toFixed(1) + ' MB/s' : 'Slow'; z.textContent = quality(c) + ', ' + (c.n >= c.t ? 'all ' + c.t : c.n + ' of ' + c.t); e.append(x, y, z); e.title = c.f; e.addEventListener('click', () => pick(i)); e.addEventListener('pointerenter', () => { S.co = i; kick(); }); e.addEventListener('pointerleave', () => { S.co = -1; kick(); }); return e; }));
    }
    if (cs) [...el.copies.children].forEach((e, i) => e.setAttribute('aria-pressed', i === F.i));
    const pv = F && F.pv, live = F && F.done && !j && state(it) && !S.off, ids = live && pv ? pv.identities : [], rest = live && (p.list || !F.copies.length && !F.tidal) ? F.cat.filter(k => !ids.some(x => x.idx === k.idx)) : [], opts = [...ids.map(x => [x.idx, x, x.tracks]), ...rest.map(x => ['c' + x.idx, x, x.tracks.length])];
    el.which.hidden = opts.length < (ids.length ? 2 : 1); if (!el.which.hidden) {
      const s = el.which.lastElementChild, l = opts.map(([v, x, n]) => [x.title + (x.year ? ' (' + x.year + ')' : '') + (n ? ', ' + some(n, 'song') : ''), v]), q = JSON.stringify(l); if (s.dataset.q !== q) { s.dataset.q = q; s.replaceChildren(...(ids.length ? [] : [new Option('Compare with a release', '')]), ...l.map(([t, v]) => new Option(t, v))); } s.value = pv ? pv.identity.idx : F.pinned == null ? '' : 'c' + F.pinned; s.disabled = !!F.pin;
    }
    const u = stack[stack.indexOf(p) - 1]; el.back.hidden = !p.d; put(el.back, '< ' + (!u || !u.d ? S.q ? 'All results' : 'Back' : u.it.n)); el.tabs.hidden = !!p.d || !!S.q; for (const e of el.tabs.children) e.setAttribute('aria-pressed', e.dataset.tab === S.tab);
    if (G.small && p.d === 2) G.mid = clamp(el.plate.offsetTop / 2, 118, G.H * .4);      // the album sits in the middle of what the panel leaves free
    const more = p.d < 2 && p.n.some((v, r) => ringsOf(p)[r] && v > ringsOf(p)[r].cap);
    put(el.foot.firstElementChild, p.d === 2 ? j ? 'Each song that lands leaves the ring.' : cs ? 'Each ring is a copy, best on the inside. Thick is higher quality, a gap is a song they lack.' : '' : !p.d && !n ? '' : S.you && !p.d ? 'Inside is what you play most. The lines show what led to what.' : 'Inside is yours. Outside is new to you.' + (more ? ' Scroll or drag to turn the rings.' : ''));
    notes(p); jobs(p); kick();
  }
  // the songs of the chosen copy, one by one: which come in, which you have, which this person lacks
  function songs(p, it, j) {
    const F = p.d === 2 && it.find, pv = F && !j && state(it) && F.done && F.pv; el.list.hidden = !pv; put(el.list, p.list ? 'Hide the songs' : 'Show the songs'); el.list.setAttribute('aria-expanded', !!p.list); el.songs.hidden = !(pv && p.list);
    const big = !!F && !j && F.done && (!!F.over || !!(pv && pv.refusals.some(r => /override/.test(r)))); el.large.hidden = !big; el.large.firstElementChild.checked = !!(F && F.over); if (!pv || !p.list || el.songs._pv === pv) return; el.songs._pv = pv; const discs = pv.tracks.some(t => t.disc > 1);
    el.songs.replaceChildren(...pv.tracks.map(t => { const li = document.createElement('li'), [n, b, s] = ['i', 'b', 'span'].map(k => document.createElement(k)); n.textContent = (discs ? t.disc + '-' : '') + t.number; b.textContent = t.title; s.textContent = { download: 'Comes in', exists: 'Yours', owned: 'Yours', missing: 'Not in this copy' }[t.status] || t.status; li.dataset.st = t.status; if (t.file) li.title = t.file; li.append(n, b, s); return li; }));
    const more = (pv.unmatched_files || []).length; if (more) { const li = document.createElement('li'); li.className = 'orb-rest'; li.textContent = some(more, 'other file') + ' in this folder ' + (more === 1 ? 'stays' : 'stay') + ' behind.'; li.title = pv.unmatched_files.join('\n'); el.songs.append(li); }
  }
  function who(it, r) {                                     // one of several artists with the same name
    const e = document.createElement('div'), b = document.createElement('button'), n = document.createElement('b'), a = document.createElement('a'); e.className = 'orb-who'; b.type = 'button'; n.textContent = r.name; b.append(n); if (r.artist_id) { const s = document.createElement('span'); s.textContent = 'Yours'; b.append(s); } b.addEventListener('click', () => addArtist(it, r.tidal_id));
    a.href = 'https://tidal.com/artist/' + r.tidal_id; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.textContent = 'See them on Tidal'; e.append(b, a); return e;
  }
  function notes(p) {                                       // at most one thing to say about the state of things
    const st = S.start, e = el.note, btn = e.lastElementChild; let m = null; if (S.gone && !p.d) m = ['You won\u2019t see ' + S.gone.label + ' again.', '', 'Undo', undo, 1];
    else if (S.off) m = p.d === 2 || (!p.d) ? ['The download server isn\u2019t connected.', 'You can look through your own library, but nothing new can come in.', '', null] : null;
    else if (S.error && p.d < 2) m = ['The catalogues didn\u2019t answer.', S.error[0].toUpperCase() + S.error.slice(1).replace(/\.?$/, '.'), 'Ask again', again]; else if (!S.asking.length && S.silent.length && p.d < 2) m = [and(S.silent.map(k => SRC[k])) + ' didn\u2019t answer.', 'Some albums may not be showing.', 'Ask again', again];
    else if (!p.d && !S.q && S.tab === 'you' && st) m = st.state === 'off' ? ['Nothing to go on yet.', 'Picks come from what you play, through ListenBrainz, and that isn\u2019t set up on the server.', 'Show missing albums', () => tab('gaps')] : st.state === 'old' ? ['ListenBrainz didn\u2019t answer.', 'These are the picks from before.', '', null] : st.state === 'none' ? ['You\u2019ve been through them all.', 'New picks come every morning.', 'Show missing albums', () => tab('gaps')] : null;
    e.hidden = !m; if (!m) return; e.dataset.plain = m[4] ? 1 : ''; put(e.children[0], m[0]); put(e.children[1], m[1]); btn.hidden = !m[2]; put(btn, m[2]); btn.onclick = m[3];
  }
  function jobs(p) { const l = S.jobs, j = l[0], here = p.d === 2 && jobOf(p.it); el.jobs.hidden = !j || !!here || !!(G.small && p.d); if (!j) return; put(el.jobs.children[1], j.title); put(el.jobs.children[2], (j.st === 'wait' ? 'Starts in a moment' : j.total ? (j.done || 0) + ' of ' + some(j.total, 'song') : 'Getting ready') + (l.length > 1 ? ', then ' + some(l.length - 1, 'more') .replace('mores', 'more') : '')); el.jobs.lastElementChild.firstElementChild.style.width = j.total ? (j.done || 0) / j.total * 100 + '%' : '0'; }
  function again() { const p = top(); if (p.d === 1) openArtist(p); else search(S.q, true); }
  function tab(t) { S.tab = t; S.gone = null; try { localStorage.setItem('cadence.orbit.tab', t); } catch (e) {} rest(); show(true); }
  async function no() { const it = top().it, [c, j] = await call('/for-you/dismiss', { pick: it.pick }); if (c !== 200) { it.job = { bad: true, text: j.error }; words(); return; } S.gone = { label: j.label, it, at: S.start.picks.findIndex(x => x.pick === it.pick) }; S.gone.row = S.start.picks.splice(S.gone.at, 1)[0]; const g = S.gone; setTimeout(() => { if (S.gone === g) { S.gone = null; words(); } }, 9000); leave(); }
  async function undo() { const g = S.gone; if (!g) return; const [c] = await call('/for-you/restore', { label: g.label }); if (c === 200) S.start.picks.splice(g.at, 0, g.row); S.gone = null; rest(); show(); }
  function go() {
    const p = top(), it = p.it; if (!p.d) { walked++; fly(S.over || S.res[S.i]); return; } if (el.go.disabled) return;
    if (p.d === 1) { it.id ? getRest(it) : addArtist(it); return; } const F = it.find, j = jobOf(it);
    if (j || state(it) === 0) { while (depth() > 1) { const q = top(); q.on = false; } turn++; input.value = ''; search(''); input.focus({ preventScroll: true }); return; }
    if (!F || F.error || (F.done && !F.copies.length && !F.tidal)) { it.get = null; find(p, !!F); return; } if (F.pvErr) { check(it, F); return; } if (F.done && (F.pv || (F.copies[F.i] || {}).dsd)) get(it);
  }
  async function stop(it) { const j = jobOf(it); if (!j) return; j.stopping = true; words(); const [c, r] = await call('/add/jobs/cancel', { job: it.get && it.get.row || j.job }); if (c !== 200 && c !== 404 && c !== 202) { j.stopping = false; put(el.warn, r.error || 'Could not cancel.'); el.warn.hidden = false; } feed(); }

  // ---- hands -------------------------------------------------------------------------------------------------------
  const seen = () => { const p = top(); return p.d === 0 ? S.res : p.d === 1 ? shelf(p.it) : []; };
  const enter = it => { if (it) { walked++; fly(it); } };
  function step(d) {
    const p = top(); if (p.d === 2) { const F = p.it.find; if (F && !jobOf(p.it)) pick(clamp(F.i + d, 0, F.copies.length - 1)); return; } const l = seen(); if (!l.length) return;
    const i = S.over ? l.indexOf(S.over) : p.d ? -1 : S.i, k = (i + d + l.length) % l.length; S.over = l[k]; if (!p.d) S.i = k; const b = p.all.get(l[k].kind + l[k].key), R = ringsOf(p); if (b && p.n[b.ring] > R[b.ring].cap) p.to[b.ring] = G.small ? clamp(b.j, ...limits(p.n[b.ring])) : b.j; held = performance.now(); words();
  }
  input.addEventListener('input', () => { S.gone = null; const v = input.value.replace(/\s+/g, ' ').trim(); if (v !== S.q) search(v); }); el.ask.addEventListener('submit', e => { e.preventDefault(); const v = input.value.trim(); if (S.res.length) go(); else if (v) search(v, true); });
  el.go.addEventListener('click', go); el.back.addEventListener('click', leave); el.dsd.addEventListener('click', () => dsd(top().it)); el.no.addEventListener('click', no); el.stop.addEventListener('click', () => stop(top().it)); el.tick.firstElementChild.addEventListener('change', e => { S.all = e.target.checked; });
  el.which.lastElementChild.addEventListener('change', e => { const v = e.target.value, it = top().it; if (v[0] === 'c') compare(it, it.find, +v.slice(1)); else if (v) check(it, it.find, +v); }); el.list.addEventListener('click', () => { const p = top(); p.list = !p.list; words(); if (p.list) el.songs.scrollIntoView({ block: 'start', behavior: still ? 'auto' : 'smooth' }); }); el.large.firstElementChild.addEventListener('change', e => { const it = top().it, F = it.find; F.over = e.target.checked; check(it, F, F.pv ? F.pv.identity.idx : null); }); for (const b of el.tabs.children) b.addEventListener('click', () => tab(b.dataset.tab));
  el.jobs.addEventListener('click', e => { const j = S.jobs[0], it = j && [...things.values()].find(t => t.kind === 'album' && t.id && t.id === j.release); if (it) { e.preventDefault(); enter(it); } });
  let held = -1e9;
  document.addEventListener('keydown', e => {
    const a = document.activeElement, box = a === input; if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]') || (!box && a && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName))) return;
    if (e.key === 'Escape') { if (top().d || input.value) { e.preventDefault(); if (top().d) leave(); else back(); } return; } const d = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (d && !(box && /Left|Right/.test(e.key))) { e.preventDefault(); step(d); return; } if (e.key === 'Enter' && (box || a === el.stage || a === document.body)) { if (top().d < 2 && S.over) { e.preventDefault(); enter(S.over); } else if (!box && top().d === 2 && !el.go.hidden) { e.preventDefault(); go(); } }
  });
  let drag = null, inside = false, mx = 0, my = 0; const at = e => { const b = fg.getBoundingClientRect(), z = b.width / G.W; return [(e.clientX - b.left) / z, (e.clientY - b.top) / z]; };
  function under(x, y) {
    const p = top(); if (p.d === 2) { if (jobOf(p.it)) return -1; const r = Math.hypot(x - G.C[2][0], y - G.C[2][1]), k = p.rings.find(k => !k.out && r > k.r - G.gap / 2 && r < k.r + k.h + G.gap / 2), F = p.it.find; return k && F ? F.copies.indexOf(k.c) : -1; }
    let k = null; for (const b of p.all.values()) if (!b.gone && b.f > .4 && Math.abs(b.X - x) < b.s / 2 + 8 && y > b.Y - b.s / 2 - 6 && y < b.Y + b.s / 2 + 38) k = b; return k;
  }
  const ringAt = (x, y) => { const p = top(), R = ringsOf(p), r = Math.hypot(x - G.C[p.d][0], y - G.C[p.d][1]); let k = 0, m = 1e9; R.forEach((q, i) => { const d = Math.abs(q.r - r); if (p.n[i] && d < m) { m = d; k = i; } }); return k; };
  const stepOf = (p, r) => { const R = ringsOf(p)[r]; return G.small ? 2 * Math.asin(Math.min(1, 64 / R.r)) : TAU / Math.min(Math.max(p.n[r], 1), R.cap); };
  function hover() { const p = top(), u = under(mx, my), s = el.stage.style; if (p.d === 2) { if (S.co !== u) { S.co = u; kick(); } s.cursor = u >= 0 ? 'pointer' : 'default'; return; } s.cursor = drag && drag.far ? 'grabbing' : u ? 'pointer' : p.n.some((v, r) => ringsOf(p)[r] && v > ringsOf(p)[r].cap) ? 'grab' : 'default'; const o = u ? u.it : null; if (o !== S.over && !(drag && drag.far) && (o || performance.now() - held > 1200)) { S.over = o; if (o && !p.d) S.i = S.res.indexOf(o); words(); } }
  const tied = p => !p.d && S.you && !G.small;
  el.stage.addEventListener('pointermove', e => {
    [mx, my] = at(e); inside = e.pointerType !== 'touch'; if (drag) {
      const p = top(), c = G.C[p.d], R = ringsOf(p)[drag.r]; if (!R) return; let da; if (!G.small) { const a = Math.atan2(mx - c[0], c[1] - my); da = a - drag.a; da = Math.atan2(Math.sin(da), Math.cos(da)); drag.a = a; } else { da = -(mx - drag.x) / R.r; drag.x = mx; }
      if (!drag.far && Math.hypot(mx - drag.sx, my - drag.sy) > 7) { drag.far = true; try { el.stage.setPointerCapture(e.pointerId); } catch (x) {} }
      if (drag.far) { const m = -G.dir * da / stepOf(p, drag.r), n = performance.now(); p.rot[drag.r] += m; if (tied(p)) p.rot[1 - drag.r] += m * p.n[1 - drag.r] / Math.max(1, p.n[drag.r]); p.to[drag.r] = null; drag.v = lerp(drag.v, m / Math.max(.004, (n - drag.t) / 1000), .4); drag.t = n; kick(); }
    } if (e.pointerType !== 'touch') hover();
  });
  el.stage.addEventListener('pointerdown', e => { if (e.button) return; [mx, my] = at(e); const c = G.C[top().d]; drag = { r: ringAt(mx, my), a: Math.atan2(mx - c[0], c[1] - my), x: mx, sx: mx, sy: my, v: 0, t: performance.now(), far: false }; });
  el.stage.addEventListener('pointerup', () => { const d = drag; drag = null; if (!d) return; if (d.far) { if (performance.now() - d.t < 80 && !still) top().vel[d.r] = clamp(d.v, -14, 14); return; } const p = top(), u = under(mx, my); if (p.d === 2) { if (u >= 0) pick(u); } else if (u) enter(u.it); });
  el.stage.addEventListener('pointercancel', () => { drag = null; }); el.stage.addEventListener('pointerleave', () => { inside = false; if (!drag) { S.co = -1; if (S.over) { S.over = null; words(); } } });
  el.stage.addEventListener('wheel', e => { const p = top(); if (p.d === 2) return; const r = ringAt(...at(e)), R = ringsOf(p)[r]; if (!R || p.n[r] <= R.cap || e.ctrlKey) return; e.preventDefault(); p.to[r] = null; const m = (e.deltaY + e.deltaX) * .012; if (still) { p.rot[r] += m; kick(); } else p.vel[r] = clamp(p.vel[r] + m, -14, 14); }, { passive: false });

  // ---- pictures, made once -----------------------------------------------------------------------------------------
  const plain = c => c.sh[1], flat = new WeakMap(), dpr = () => Math.min(2, Math.max(1, Math.ceil(devicePixelRatio || 1)));
  const tex = it => { const a = arts(it), c = a.length && Look.first(a); return c || Look.cover(0, it.seed); };
  const discsOf = it => it.id && it.discs.length ? it.discs.map(([id, o, t]) => ({ tex: Look.art(id) || Look.cover(0, id), share: t ? o / t : 0, real: !!Look.art(id) })) : (it.art || []).length ? it.art.slice(0, 1).map(a => ({ tex: Look.first([a]) || Look.cover(0, it.seed), share: 1 })).concat((it.pick ? it.art.slice(1, 5) : (it.al || []).filter(full).slice(-4).map(arts).flat().slice(0, 4)).map(a => ({ tex: Look.first([a]), share: 1 })).filter(d => d.tex)) : [{ tex: Look.cover(0, it.seed), share: 1 }];
  function bitmap(T) { let v = flat.get(T); if (v) return v; v = document.createElement('canvas'); v.width = v.height = N * 2; const s = document.createElement('canvas'); s.width = s.height = N; const y = s.getContext('2d'), im = y.createImageData(N, N), p = new Uint32Array(im.data.buffer), c = plain(T); for (let i = 0; i < p.length; i++) p[i] = c[T.ix[i]]; y.putImageData(im, 0, 0); const x = v.getContext('2d'); x.imageSmoothingEnabled = false; x.drawImage(s, 0, 0, N * 2, N * 2); flat.set(T, v); return v; }
  // the colour of a piece of a cover: the average, and never so dark that a ring disappears
  function piece(T, u0, u1, v0, v1) {
    const P = plain(T), x0 = clamp(u0 * N | 0, 0, N - 1), x1 = Math.max(x0 + 1, Math.min(N, Math.round(u1 * N))), y0 = clamp(v0 * N | 0, 0, N - 1), y1 = Math.max(y0 + 1, Math.min(N, Math.round(v1 * N))); let r = 0, g = 0, b = 0, n = 0;
    for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) { const k = P[T.ix[y * N + x]]; r += k & 255; g += k >> 8 & 255; b += k >> 16 & 255; n++; } r /= n; g /= n; b /= n; const l = (r * .3 + g * .59 + b * .11) / 255, m = clamp((.3 - l) / .3, 0, 1) * .8; return `rgb(${r + (104 - r) * m | 0},${g + (116 - g) * m | 0},${b + (132 - b) * m | 0})`;
  }
  // an artist: the cover you have most of in the middle and their other albums as bands round it, each lit as far as you own it
  function disk(it) {
    const l = discsOf(it), P = it.pressed; if (P && P.l.length === l.length && l.every((d, i) => d.tex === P.l[i].tex && d.share === P.l[i].share)) return P.v;
    const v = P ? P.v : document.createElement('canvas'); v.width = v.height = 240; const x = v.getContext('2d'), o = l.slice(1, 5), R0 = o.length ? 62 + (4 - o.length) * 7 : 118, bh = o.length ? (118 - R0) / o.length : 0;
    x.fillStyle = '#05090E'; x.beginPath(); x.arc(120, 120, 120, 0, TAU); x.fill(); x.save(); x.beginPath(); x.arc(120, 120, R0, 0, TAU); x.clip(); x.imageSmoothingEnabled = false; x.drawImage(bitmap(l[0].tex), 120 - R0, 120 - R0, R0 * 2, R0 * 2); x.restore();
    o.forEach((b, i) => { const r = R0 + i * bh + 3, h = bh - 3, n = Math.round(TAU * r / 8), rows = h > 13 ? 2 : 1; for (let q = 0; q < n; q++) for (let y = 0; y < rows; y++) { x.fillStyle = (q + .5) / n <= b.share ? piece(b.tex, q / n, (q + 1) / n, .3 + y * .25, .5 + y * .25) : '#1b2632'; x.beginPath(); x.arc(120, 120, r + (y + 1) * h / rows, -Math.PI / 2 + q / n * TAU, -Math.PI / 2 + (q + 1) / n * TAU + .01); x.arc(120, 120, r + y * h / rows, -Math.PI / 2 + (q + 1) / n * TAU + .01, -Math.PI / 2 + q / n * TAU, true); x.fill(); } });
    it.pressed = { l, v }; return v;
  }
  const picture = it => it.kind === 'artist' ? disk(it) : bitmap(tex(it));
  // the ring itself, painted under each thing that rides it with that thing's own covers, fading into the next one
  const strips = new Map();
  function strip(it, r, half) {
    const l = it.kind === 'artist' ? discsOf(it).map(d => d.tex) : [tex(it)], key = it.kind + it.key + '|' + (r | 0) + '|' + half.toFixed(3); let v = strips.get(key); if (v && v.l.length === l.length && v.l.every((t, i) => t === l[i])) return v; if (strips.size > 160) strips.clear();
    const z = dpr(), H = G.band, h = Math.min(Math.PI, half * 1.22), R = r + H / 2 + 1; v = document.createElement('canvas'); v.width = v.height = Math.ceil(R * 2 * z); if (h < 1) { v.width = Math.ceil((2 * R * Math.sin(h) + 4) * z); v.height = Math.ceil((R - (r - H / 2) * Math.cos(h) + 3) * z); } v.ox = v.width / 2; v.R = R; v.l = l;
    const x = v.getContext('2d'); x.setTransform(z, 0, 0, z, v.width / 2, R * z); const n = Math.max(4, Math.round(2 * h * r / 5)), q = H / 3;
    for (let i = 0; i < n; i++) { const u = (i + .5) / n, e = Math.min(u, 1 - u) * 2 * h / (half * .5), T = l[Math.min(l.length - 1, Math.floor(u * l.length))], f = u * l.length % 1; for (let y = 0; y < 3; y++) { if (h < Math.PI && e < 1 && BAYER[(i & 7) * 8 + (y * 3 & 7)] > e) continue; x.fillStyle = piece(T, f * .94, f * .94 + .06, .25 + (2 - y) * .2, .45 + (2 - y) * .2); const a0 = -Math.PI / 2 - h + i / n * 2 * h, a1 = a0 + 2 * h / n + .3 / r; x.beginPath(); x.arc(0, 0, r - H / 2 + (y + 1) * q + .2, a0, a1); x.arc(0, 0, r - H / 2 + y * q, a1, a0, true); x.fill(); } }
    strips.set(key, v); return v;
  }
  const labels = new Map();
  function label(a, b, hot, LW) {
    const k = a + '|' + b + '|' + hot + LW; let v = labels.get(k); if (v) return v; if (labels.size > 300) labels.clear(); const z = dpr(); v = document.createElement('canvas'); v.width = LW * z; v.height = 62 * z; const x = v.getContext('2d'); x.scale(z, z); x.textAlign = 'center'; x.lineJoin = 'round';
    const cut = (s, f) => { x.font = f; if (x.measureText(s).width <= LW - 6) return s; while (s && x.measureText(s + '\u2026').width > LW - 6) s = s.slice(0, -1); return s.trimEnd() + '\u2026'; }, f1 = '700 16px ' + FONT, f2 = '400 15px ' + FONT, rows = [];
    if (G.lines > 1) { x.font = f1; const w = a.split(' '); let l = ''; while (w.length && (!l || x.measureText(l + ' ' + w[0]).width <= LW - 6)) l = (l ? l + ' ' : '') + w.shift(); rows.push(cut(l, f1)); if (w.length) rows.push(cut(w.join(' '), f1)); } else rows.push(cut(a, f1));
    [...rows.map((s, i) => [s, f1, 15 + i * 18, '#fff']), [cut(b, f2), f2, 15 + rows.length * 18, hot ? '#fff' : '#D5E0E6']].forEach(([s, f, y, c]) => { x.font = f; x.strokeStyle = 'rgba(4,8,14,.82)'; x.lineWidth = 5; x.strokeText(s, LW / 2, y); x.fillStyle = c; x.fillText(s, LW / 2, y); }); labels.set(k, v); return v;
  }
  // how a cover is cut into its songs: rows of [first song, how many], the same number of pieces as there are songs
  const grids = new Map(); function grid(n) { let g = grids.get(n); if (!g) { const rows = Math.max(1, Math.round(Math.sqrt(n))); g = []; for (let r = 0, k = 0; r < rows; r++) { const m = Math.round((r + 1) * n / rows) - k; g.push([k, m]); k += m; } grids.set(n, g); } return g; }
  // a copy as a ring: one length for each song, cut from that song's part of the cover. It is painted once, as short arcs
  // packed into one small picture, and turned arc by arc. One square picture of the whole ring is mostly empty middle, and
  // blending a couple of dozen of those on every frame made the page crawl.
  const ARC = 80;    // the longest arc in one piece, in CSS pixels
  function ringPic(k, T, s, r, h) {
    const z = dpr(), key = (r | 0) + '|' + h + '|' + G.block + '|' + z + '|' + s.join(''); let v = k.pic; if (v && v.T === T && v.key === key) return v;
    const n = s.length, g = grid(n), rows = Math.max(2, Math.round(h / G.block)), q = h / rows, span = ARC / (r + h), parts = [];      // [from, to, paint], round the ring
    g.forEach(([k0, m], gy) => { for (let gx = 0; gx < m; gx++) {
      const j = k0 + gx, pad = (n > 1 ? n > 60 ? 1 : 3 : 0) / r, a0 = j / n * TAU + pad, a1 = (j + 1) / n * TAU - pad;
      if (!s[j]) { const c = Math.ceil((a1 - a0) / span); for (let i = 0; i < c; i++) { const from = a0 + (a1 - a0) * i / c, to = a0 + (a1 - a0) * (i + 1) / c; parts.push([from, to, x => { x.strokeStyle = 'rgba(255,255,255,.34)'; x.lineWidth = 1.5; x.setLineDash([3, 5]); x.lineDashOffset = (from - a0) * (r + h / 2); x.beginPath(); x.arc(0, 0, r + h / 2, from, to); x.stroke(); x.setLineDash([]); }]); } continue; }
      const cn = Math.max(n > 60 ? 1 : 3, Math.round((a1 - a0) * (r + h / 2) / G.block)), w = (a1 - a0) / cn; for (let i = 0; i < cn; i++) parts.push([a0 + i * w, a0 + (i + 1) * w, x => { for (let y = 0; y < rows; y++) { x.fillStyle = piece(T, (gx + i / cn) / m, (gx + (i + 1) / cn) / m, (gy + 1 - (y + 1) / rows) / g.length, (gy + 1 - y / rows) / g.length); const e = i < cn - 1 ? .6 / r : 0; x.beginPath(); x.arc(0, 0, r + y * q + q + (y < rows - 1 ? .4 : 0), a0 + i * w, a0 + (i + 1) * w + e); x.arc(0, 0, r + y * q, a0 + (i + 1) * w + e, a0 + i * w, true); x.fill(); } }]);
    } });
    // the parts into pieces no longer than the span, each with the smallest box that holds it when its middle points up
    const pieces = [], Ro = r + h + 1.5; let W = 1, H = 0;
    for (let i = 0; i < parts.length;) {
      let e = i + 1; while (e < parts.length && parts[e][1] - parts[i][0] <= span) e++;
      const mid = (parts[i][0] + parts[e - 1][1]) / 2, half = Math.min(Math.PI / 2, (parts[e - 1][1] - parts[i][0]) / 2 + 1.5 / r), w = Math.ceil(2 * Ro * Math.sin(half) * z) + 2, ht = Math.ceil((Ro - (r - 1.5) * Math.cos(half)) * z) + 2;
      pieces.push({ a: mid, sy: H, w, h: ht, dx: -w / 2 / z, dy: -(Ro + 1 / z), from: i, to: e }); W = Math.max(W, w); H += ht; i = e;
    }
    const c = v ? v.c : document.createElement('canvas'); c.width = W; c.height = H; const x = c.getContext('2d');
    for (const p of pieces) { x.setTransform(z, 0, 0, z, p.w / 2, p.sy + Ro * z + 1); x.rotate(-Math.PI / 2 - p.a); for (let i = p.from; i < p.to; i++) parts[i][2](x); }
    return k.pic = { T, key, c, z, pieces };
  }
  function turnRing(v, f) { for (const p of v.pieces) { x.save(); x.rotate(p.a); x.drawImage(v.c, 0, p.sy, p.w, p.h, p.dx * f, p.dy * f, p.w / v.z * f, p.h / v.z * f); x.restore(); } }

  // ---- the sky: rings of light round the middle; flying in pulls them past you -------------------------------------
  let rush = 0; const air = new Look.Sky(document.querySelector('.sky'), (w, h, base, phase, swing, cell) => {
    if (!G.W) return; const k = 2 / cell, off = root.getBoundingClientRect().top + scrollY, cx = w / 2, cy = (off + G.C[0][1]) / cell, glow = (G.small ? 150 : 122) * k;
    for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) { const d = Math.hypot(x - cx, y - cy), g = Math.exp(-(((d - glow) / (84 * k)) ** 2)); base[i] = .06 + .3 * g; swing[i] = base[i] * .5; phase[i] = d / k * 9 + 60 * Math.sin(Math.atan2(y - cy, x - cx) * 4); }
  }, 90);

  // ---- a frame -----------------------------------------------------------------------------------------------------
  let x = null, bits = [], flash = 0, lit = [[6, 16, 24], [12, 40, 52], [24, 84, 98], [60, 150, 150], [190, 235, 222]], kick = () => {};
  const disc = (X, Y, r, c) => { x.fillStyle = c; x.beginPath(); x.arc(X, Y, Math.max(0, r), 0, TAU); x.fill(); };
  function gaps(it, L, T, w, a) { if (!it.total) return; const g = grid(it.total); x.fillStyle = `rgba(26,36,48,${a})`; g.forEach(([k, n], r) => { for (let q = 0; q < n; q++) if (it.have[k + q] === 'b') x.fillRect(L + q * w / n, T + r * w / g.length, w / n + .3, w / g.length + .3); }); }
  function sleeve(it, X, Y, w, hot, dark) { const round = it.kind === 'artist', e = hot ? 4 : 3; if (round) disc(X, Y, w / 2 + e, hot ? '#fff' : 'rgba(4,8,14,.92)'); else { x.fillStyle = hot ? '#fff' : 'rgba(4,8,14,.92)'; x.fillRect(X - w / 2 - e, Y - w / 2 - e, w + e * 2, w + e * 2); } x.imageSmoothingEnabled = true; x.drawImage(picture(it), X - w / 2, Y - w / 2, w, w); if (!round && dark && state(it) === 1) gaps(it, X - w / 2, Y - w / 2, w, .82); }
  function bodies(p, dt, M, sc, al, skip) {
    const ez = k => still ? 1 : 1 - Math.exp(-dt * k), c = G.C[p.d], R = ringsOf(p), act = p === top() && p.k > .99, busy = inside || performance.now() - held < 4000, T = tied(p), was = p.rot.slice(), moved = [0, 0, 0], z = dpr();
    R.forEach((q, r) => {
      const n = p.n[r]; if (act) {
        p.rot[r] += p.vel[r] * dt; p.vel[r] *= Math.exp(-dt * 4); if (p.to[r] != null) { let d = p.to[r] - p.rot[r]; if (!G.small && n) d = ((d + n / 2) % n + n) % n - n / 2; p.rot[r] += d * ez(7); if (Math.abs(d) < .01) p.to[r] = null; }
        if (G.small && !(drag && drag.far)) { const [a, b] = limits(n), to = clamp(Math.abs(p.vel[r]) < 1 ? Math.round(p.rot[r] * (n <= 3 ? 2 : 1)) / (n <= 3 ? 2 : 1) : p.rot[r], a, b); p.rot[r] += (to - p.rot[r]) * ez(9); } else if (!G.small && !still && !busy && !drag && !T && p.to[r] == null) p.rot[r] += dt * (r ? .034 : -.03);
      } if (T) moved[r] = p.rot[r] - was[r];
      if (al > .02 && (!n || G.small)) { const [X, Y] = M(...c); x.globalAlpha = al * (n ? .3 : .16); x.strokeStyle = '#fff'; x.lineWidth = 1.5; x.setLineDash([3, 7]); x.beginPath(); x.arc(X, Y, q.r * sc, 0, TAU); x.stroke(); x.setLineDash([]); }
    });
    if (T && act) { const e = !still && !busy && !drag ? dt * .017 : 0; p.rot[0] += moved[1] * p.n[0] / Math.max(1, p.n[1]) + e; p.rot[1] += moved[0] * p.n[1] / Math.max(1, p.n[0]) + e * p.n[1] / Math.max(1, p.n[0]); }
    if (al > .02) {
      const [X, Y] = M(...c); for (const b of p.all.values()) { if (b.a == null || b.gone || !R[b.ring] || !b.f) continue; const v = strip(b.it, R[b.ring].r, Math.min(Math.PI, stepOf(p, b.ring) / 2)); x.globalAlpha = al * b.o * b.f * (b.it === S.over ? 1 : .62); x.save(); x.translate(X, Y); x.rotate(b.a); x.scale(sc / z, sc / z); x.imageSmoothingEnabled = true; x.drawImage(v, -v.ox, -v.R * z); x.restore(); } x.globalAlpha = 1;
      if (T) { for (const b of p.all.values()) { if (b.gone || !b.it.pick || b.X == null || b.f < .3) continue; (b.it.from || []).forEach((key, i) => { const s = p.all.get('artist' + key); if (!s || s.gone || s.X == null) return; const on = S.over === b.it || S.over === s.it; if (i && !on) return; const [x0, y0] = M(s.X, s.Y), [x1, y1] = M(b.X, b.Y), n = Math.floor(Math.hypot(x1 - x0, y1 - y0) / 9), w = on ? 4 : 3; x.globalAlpha = al * b.o * b.f * (on ? 1 : S.over ? .25 : .85); x.fillStyle = '#fff'; for (let k = 4; k < n - 4; k++) x.fillRect(x0 + (x1 - x0) * k / n - w / 2, y0 + (y1 - y0) * k / n - w / 2, w, w); }); } x.globalAlpha = 1; }
    }
    for (const b of [...p.all.values()].sort((a, b) => (a.it === S.over ? 1 : 0) - (b.it === S.over ? 1 : 0))) {
      const q = R[b.ring]; if (!q) continue; const n = p.n[b.ring], st = stepOf(p, b.ring); let o = b.j - p.rot[b.ring], f = 1; if (!G.small) { if (n > q.cap) { o = ((o + n / 2) % n + n) % n - n / 2; f = clamp(q.cap / 2 - Math.abs(o), 0, 1); } } else f = clamp(q.cap / 2 + .8 - Math.abs(o), 0, 1);
      const ta = G.base + G.dir * o * st; if (b.a == null || !b.f) b.a = ta; let d = ta - b.a; d = Math.atan2(Math.sin(d), Math.cos(d)); b.a += drag && drag.far ? d : d * ez(9); b.f = f; const hot = !b.gone && p === top() && (b.it === S.over || (!p.d && !S.over && !!S.q && !G.small && b.it === S.res[S.i])); if (!b.s) b.s = q.s;
      b.r += ((b.gone ? q.r + 260 : q.r) - b.r) * ez(b.gone ? 4 : 6); b.o += ((b.gone ? 0 : 1) - b.o) * ez(b.gone ? 9 : 7); b.s += (q.s * (hot && b.it === S.over ? 1.16 : 1) - b.s) * ez(14); if (b.gone && b.o < .03) { p.all.delete(b.it.kind + b.it.key); continue; }
      b.X = c[0] + Math.sin(b.a) * b.r; b.Y = c[1] - Math.cos(b.a) * b.r; const A = al * b.o * f; if (A < .02 || b.it === skip) continue; const [X, Y] = M(b.X, b.Y), w = b.s * sc * (.6 + .4 * f); if (X < -w || X > G.W + w || Y > G.H + w || Y < -w) continue; x.globalAlpha = A; sleeve(b.it, X, Y, w, hot, 1);
      if (sc > .7 && sc < 1.5) { x.globalAlpha = A * clamp(1 - Math.abs(sc - 1) * 2.4, 0, 1); x.drawImage(label(b.it.n, sub(b.it), hot, q.lw), X - q.lw / 2, Y + w / 2 + 4, q.lw, 62); }
    } x.globalAlpha = 1;
  }
  const comes = (it, j) => { const g = it.get && !it.get.end ? it.get : null, t = it.total || (g ? g.t : 0); if (!j.vc) j.vc = g ? g.c : { who: '', hi: 0, sp: 1.4, t }; const s = g && g.t === t ? new Array(t).fill(0) : new Array(t).fill(1); if (g && g.t === t) g.need.forEach(i => { s[i] = 1; }); for (let i = 0; i < t; i++) if (it.have[i] && it.have[i] !== 'b') s[i] = 0; return s; };
  function copies(p, t, dt, X, Y, sc, al) {
    const ez = k => still ? 1 : 1 - Math.exp(-dt * k), it = p.it, j = jobOf(it), F = it.find, T = tex(it), left = j && comes(it, j), room = (G.small ? Math.min(G.W / 2 - 4, G.C[2][1] - 8) : G.R[1][1].r + G.R[1][1].s / 2 + 34);
    let want = j ? left.some(Boolean) ? [j.vc] : [] : F && state(it) && !S.off ? F.copies : [], r = G.r0; if (want.length > 1) { const sum = want.reduce((a, c) => a + G.th[c.hi] + G.gap, 0); p.fit = clamp((room - r) / sum, .34, 1); } else p.fit = 1;
    want.forEach(c => { let k = p.rings.find(q => q.c === c); if (!k) p.rings.push(k = { c, r: r + (still ? 0 : 90), a: hash(c.who + 'r') % 6, o: 0, b: 1, h: G.th[c.hi] * p.fit }); k.h = Math.round(G.th[c.hi] * p.fit * 2) / 2; k.t = r; k.out = false; r += k.h + G.gap * p.fit; }); p.rings.forEach(k => { if (!want.includes(k.c)) k.out = true; });
    if (F && !F.done && !j && p === top() && !still) { for (let i = 0; i < 3; i++) { const u = (t * .45 + i / 3) % 1; x.globalAlpha = al * (1 - u) * .6; x.strokeStyle = '#fff'; x.lineWidth = 2; x.setLineDash([3, 7]); x.beginPath(); x.arc(X, Y, (G.r0 + u * (G.small ? 85 : G.r0)) * sc, 0, TAU); x.stroke(); x.setLineDash([]); } }
    p.rings = p.rings.filter(k => {
      const sel = !!j || (F && F.copies[F.i] === k.c), hot = F && F.copies[S.co] === k.c; k.o += ((k.out ? 0 : 1) - k.o) * ez(k.out ? 6 : 7); k.r += (k.t - k.r) * ez(6); k.b += ((sel ? 1 : hot ? .9 : .58) - k.b) * ez(12); if (!still) k.a += dt * (.03 + Math.min(k.c.sp, 6) * .075); if (k.out && k.o < .03) return false; if (k.r > room + 40) return true;
      const s = j && !k.out ? left : k.c.s || left || [1], v = ringPic(k, T, s, k.t, k.h); x.save(); x.translate(X, Y); x.rotate(k.a); x.globalAlpha = al * k.o; x.strokeStyle = 'rgba(4,8,14,.8)'; x.lineWidth = (k.h + 5) * sc; x.beginPath(); x.arc(0, 0, (k.r + k.h / 2) * sc, 0, TAU); x.stroke(); const f = sc * k.r / k.t; x.globalAlpha = al * k.o; x.imageSmoothingEnabled = true; turnRing(v, f);
      if (k.b < .995) { x.globalAlpha = al * k.o * (1 - k.b); x.strokeStyle = '#04080E'; x.lineWidth = k.h * f + 1; x.beginPath(); x.arc(0, 0, (k.t + k.h / 2) * f, 0, TAU); x.stroke(); }      // a ring that is not the chosen one is dimmed on top: drawn see-through, the joins between its arcs would show
      if (j && !k.out && (j.st === 'run' || j.st === 'running') && !still) { const i = s.indexOf(1), n = s.length; if (i >= 0) { x.globalAlpha = al * (.25 + .25 * Math.sin(t * 4)); x.strokeStyle = '#fff'; x.lineWidth = k.h * sc; x.beginPath(); x.arc(0, 0, (k.r + k.h / 2) * sc, i / n * TAU - Math.PI / 2 + 3 / k.t, (i + 1) / n * TAU - Math.PI / 2 - 3 / k.t); x.stroke(); } }
      x.restore(); if (sel) { x.globalAlpha = al * k.o; x.strokeStyle = '#fff'; x.lineWidth = 2.5; const e = Math.min(4, G.gap * p.fit * .45); for (const q of [k.r - e, k.r + k.h + e]) { x.beginPath(); x.arc(X, Y, q * sc, 0, TAU); x.stroke(); } } return true;
    }); x.globalAlpha = 1;
  }
  function middle(p, X, Y, sc, al) { const it = p.it, w = G.size[p.d] * sc; sleeve(it, X, Y, w, false, 0); if (it.kind !== 'album') return; if (state(it) === 1 || (jobOf(it) && it.total)) { x.globalAlpha = al; gaps(it, X - w / 2, Y - w / 2, w, .84); x.globalAlpha = 1; } if (flash > 0 && p === top()) { x.globalAlpha = flash; x.strokeStyle = '#fff'; x.lineWidth = 6; x.strokeRect(X - w / 2 - 6, Y - w / 2 - 6, w + 12, w + 12); x.globalAlpha = 1; } }
  function drop(it, i) {                                    // a song has landed: its blocks leave the ring for the cover
    const p = top(); if (p.it !== it || still || !it.total) return; const k = p.rings.find(q => !q.out); if (!k) return; const [X, Y] = G.C[2], w = G.size[2], g = grid(it.total), T = tex(it); let gy = 0, gx = 0; g.forEach(([a, m], r) => { if (i >= a && i < a + m) { gy = r; gx = i - a; } });
    const m = g[gy][1], cw = w / m, ch = w / g.length, nx = Math.max(3, Math.round(cw / 11)), ny = Math.max(3, Math.round(ch / 11)); for (let y = 0; y < ny; y++) for (let q = 0; q < nx; q++) { const a = (i + (q + .5) / nx) / it.total * TAU + k.a, r = k.r + k.h * (1 - (y + .5) / ny); bits.push({ x0: X + Math.sin(a) * r, y0: Y - Math.cos(a) * r, x1: X - w / 2 + gx * cw + (q + .5) * cw / nx, y1: Y - w / 2 + gy * ch + (y + .5) * ch / ny, w: cw / nx + .5, h: ch / ny + .5, c: piece(T, (gx + q / nx) / m, (gx + (q + 1) / nx) / m, (gy + y / ny) / g.length, (gy + (y + 1) / ny) / g.length), t: -(q + y) * .018 }); }
  }
  let odd = 0;
  function draw(t, dt, sky) {
    if (!G.W) return; const p0 = top(), focus = p0.it || S.over || S.res[S.i]; const zoom = stack.reduce((a, q) => a + (q.d ? ease(q.k) : 0), 0); rush += (zoom - rush) * (still ? 1 : 1 - Math.exp(-dt * 5));
    if (focus) lit = (focus.kind === 'artist' ? discsOf(focus)[0].tex : tex(focus)).sky; air.c.style.transform = `translateX(${Math.round((G.C[1][0] - G.C[0][0]) * G.z * Math.min(1, rush))}px)`; if (sky) air.paint((still ? 0 : t) - rush * 2.9, dt * 2, lit, 1);
    if (G.small && G.mid) G.C[2][1] += (G.mid - G.C[2][1]) * (still ? 1 : 1 - Math.exp(-dt * 8));
    x = Look.sharp(fg); flash = still ? 0 : Math.max(0, flash - dt * 1.4); for (const p of stack) if (p.d) p.k = clamp(p.k + (p.on ? dt : -dt) / (still ? .01 : .62), 0, 1); while (stack.length > 1 && !stack[stack.length - 1].on && stack[stack.length - 1].k <= 0) stack.pop();
    let O = null; const V = stack.map((p, i) => {             // where each place sits, seen through the zoom into the next
      let M = (a, b) => [a, b], s = 1, e = 1; if (i) { e = ease(p.k); const q = stack[i - 1], b = q.all.get(p.it.kind + p.it.key), c = G.C[p.d], l = b && !b.gone && b.f > 0 && b.X != null ? O.M(b.X, b.Y) : O.M(...G.C[q.d]), Z = G.size[p.d] / ((b && b.s || 30) * O.s), cx = l[0] + (c[0] - l[0]) * e, cy = l[1] + (c[1] - l[1]) * e; s = Math.pow(Z, e - 1); const k = s; M = (a, b) => [cx + (a - c[0]) * k, cy + (b - c[1]) * k]; O.z = { l, cx, cy, k: Math.pow(Z, e), e }; }
      return O = { p, M, s, e, z: null };
    });
    V.forEach((v, i) => {
      let { M, s, p } = v, al = p.d ? clamp(v.e * 1.5 - .5, 0, 1) : 1, skip = null; if (v.z) { const q = v.z, m = M; al *= clamp(1 - q.e * 1.7, 0, 1); M = (a, b) => { const c = m(a, b); return [q.cx + (c[0] - q.l[0]) * q.k, q.cy + (c[1] - q.l[1]) * q.k]; }; s *= q.k; skip = stack[i + 1].it; }
      const [X, Y] = M(...G.C[p.d]); if (!p.d && G.hub && al > .02) { x.globalAlpha = al; disc(X, Y, G.hub * s, 'rgba(5,10,16,.86)'); x.globalAlpha = 1; } if (p.d === 2) copies(p, t, dt, X, Y, s, al); else if (al > .01 || p === top()) bodies(p, dt, M, s, al, skip); if (p.d && !v.z) middle(p, X, Y, s, al);
    });
    if (bits.length) bits = bits.filter(b => { b.t += dt / .55; if (b.t >= 1) return false; const e = ease(clamp(b.t, 0, 1)); x.fillStyle = b.c; x.fillRect(lerp(b.x0, b.x1, e) - b.w / 2, lerp(b.y0, b.y1, e) - b.h / 2, b.w, b.h); return true; });
    if (inside && !drag && (odd ^= 1)) hover();
  }

  // ---- start -------------------------------------------------------------------------------------------------------
  let sizing = 0; const resized = () => { cancelAnimationFrame(sizing); sizing = requestAnimationFrame(() => { if (measure()) { const p = top(); if (p.d < 2) arrange(p, seen()); words(); } }); }; new ResizeObserver(resized).observe(root); addEventListener('resize', resized);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) feed(); });
  try { for (const f of ['700 16px "Atkinson Hyperlegible"', '16px "Atkinson Hyperlegible"']) document.fonts.load(f).then(() => { labels.clear(); kick(); }); } catch (e) {}
  measure(); let kept = ''; try { kept = localStorage.getItem('cadence.orbit.tab') || ''; } catch (e) {} if (kept === 'gaps') S.tab = kept; kick = Look.run(draw); words();
  if (S.off) S.tab = 'gaps';
  call('/api/orbit/start').then(([c, j]) => { S.start = c === 200 ? j : { played: [], picks: [], gaps: [], state: 'off' }; if (S.tab === 'you' && !S.start.picks.length && S.start.state === 'off' && !kept && S.start.gaps.length) S.tab = 'gaps'; if (!S.q) { rest(); show(true); } });
  arrive(new URLSearchParams(location.search)); feed();
  if (!phone.matches && !location.search && !document.querySelector('dialog[open]')) input.focus({ preventScroll: true });
})();
