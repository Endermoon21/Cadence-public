// New releases: into focus. A release that is still far away is a handful of big blocks; they split into smaller ones as the
// day comes closer, and on the day the cover is whole. The strip below holds every release of the last 90 days and the next
// 60 in the order they come out, wide around the chosen one and thin further away; drag along it, turn the wheel or use the
// arrow keys. A white tick is one you have, a clock one Cadence gets on its day, a gold mark one it could not get.
(function () {
  const root = document.querySelector('[data-focus]'); if (!root || !window.Look) return;
  const { N, clamp, still } = Look, f = k => root.querySelector('[data-n="' + k + '"]'), pic = f('pic'), line = f('line'), tip = f('tip'), box = line.parentNode;
  const LEVELS = [4, 6, 10, 15, 24, 40, N], DAY = 864e5, phone = matchMedia('(max-width: 760px)');
  const KIND = { album: 'Album', ep: 'EP', single: 'Single', compilation: 'Compilation' };
  const put = (e, t) => { if (e.textContent !== t) e.textContent = t; }, plural = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's');
  const S = { show: root.dataset.show, scope: root.dataset.scope, sel: null, over: null, fell: false, say: '', busy: false };
  let ALL = [], RL = [], today = 0, loaded = false, awake = 1, again = () => {};

  // ---- the releases --------------------------------------------------------------------------------------------------
  const dayOf = r => new Date(r.date + 'T12:00:00'), short = r => dayOf(r).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  const full = r => dayOf(r).toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });
  const when = d => d === 0 ? 'Out today' : d === 1 ? 'Out tomorrow' : d > 0 ? 'Out in ' + d + ' days' : d === -1 ? 'Came out yesterday' : 'Came out ' + -d + ' days ago';
  const mine = r => r.own > 0 && r.own >= r.songs, fits = r => S.show === 'missing' ? !mine(r) && r.d <= 0 : S.show === 'upcoming' ? r.d > 0 : true;
  // how sharp a release is, as a place in LEVELS
  const level = r => r.d <= 0 ? 6 : r.d <= 3 ? 5 : r.d <= 7 ? 4 : r.d <= 14 ? 3 : r.d <= 24 ? 2 : r.d <= 38 ? 1 : 0;
  function take(d) {
    const was = new Map(ALL.map(r => [r.id, r])), at = S.sel && S.sel.id; today = Date.parse(d.today + 'T00:00:00Z'); S.fell = d.fell_back;
    ALL = d.releases.map(r => { const o = was.get(r.id); return Object.assign({ d: Math.round((Date.parse(r.date + 'T00:00:00Z') - today) / DAY), x: o ? o.x : null, w: o ? o.w : 0, tex: o ? o.tex : null }, r); });
    S.sel = ALL.find(r => r.id === at) || null; S.over = null; loaded = true; filter();
  }
  function filter() {
    RL = ALL.filter(fits);
    if (!RL.includes(S.sel)) { const past = RL.filter(r => r.d <= 0); S.sel = past.filter(r => !mine(r)).pop() || past.pop() || RL[0] || null; keep(); }
    near(); lay(); words();
  }
  function pick(r) { if (!r || r === S.sel) return; S.sel = r; S.say = ''; near(); lay(); words(); keep(); }
  const step = n => { if (RL.length) pick(RL[clamp(RL.indexOf(S.sel) + n, 0, RL.length - 1)]); };
  // the address remembers the choice, so Refresh and Back come back to it
  let keepT = 0; function keep() { clearTimeout(keepT); keepT = setTimeout(() => { const q = new URLSearchParams(); if (S.scope === 'all') q.set('scope', 'all'); if (S.show !== 'all') q.set('show', S.show); const s = q.toString(); history.replaceState(history.state, '', '/new' + (s ? '?' + s : '') + (S.sel ? '#' + S.sel.id : '')); }, 250); }
  function load(want) {
    const asked = S.scope;
    return fetch('/api/new?scope=' + S.scope).then(r => { if (!r.ok) throw 0; return r.json(); }).then(d => {
      if (want && !d.releases.some(r => r.id === want) && S.scope !== 'all' && !d.fell_back) { S.scope = 'all'; return load(want); }      // a link to a release by somebody you do not follow
      if (want && root.dataset.scope !== asked && !d.releases.some(r => r.id === want)) { S.scope = root.dataset.scope; return load(); }      // nobody's: an old link
      if (want) { const r = d.releases.find(r => r.id === want); if (r) { S.sel = { id: want }; if (!fits(Object.assign({ d: r.date > d.today ? 1 : 0 }, r))) S.show = 'all'; } } take(d);
    });
  }
  let askT = 0; function ask() { clearTimeout(askT); askT = setTimeout(() => { if (document.hidden) return ask(); load().catch(() => {}).then(ask); }, ALL.some(r => r.job) ? 3000 : 60000); }

  // ---- words ---------------------------------------------------------------------------------------------------------
  const ON = 'Cadence gets it that day.', reasons = t => /no lossless/i.test(t) ? 'No lossless copy was found.' : /pause/i.test(t) ? 'Tidal asked Cadence to wait a while.' : 'It did not come in: ' + t.replace(/\.$/, '') + '.';
  function state(r) {
    const w = r.wait, j = r.job;
    if (j) return j.running ? 'Coming in now' + (j.total ? ', ' + j.done + ' of ' + j.total : '') + '.' : j.place > 1 ? 'Number ' + j.place + ' in line.' : 'Next in line.';
    if (r.d > 0) return w ? ON : r.own ? 'You have ' + r.own + ' already.' : '';
    if (mine(r)) return (r.songs === 1 ? 'It is yours' : r.songs === 2 ? 'Both yours' : 'All yours') + (r.q ? ', ' + r.q : '') + '.';
    const have = r.own ? 'You have ' + r.own + '. ' : '';
    if (w && w.gave_up) return have + 'Cadence tried for two days and could not get ' + (r.own ? 'the rest.' : 'it.');
    if (w) return have + (w.tries ? 'Nothing to get yet. Cadence keeps trying today and tomorrow.' : 'Cadence is about to get it.');
    return r.why ? have + reasons(r.why) : have || 'Not yours yet.';
  }
  function words() {
    if (!loaded) return; const out = ALL.filter(r => r.d <= 0 && r.d > -15), yours = out.filter(mine).length, soon = ALL.filter(r => r.d > 0).length, r = S.sel;
    put(f('sum'), (out.length ? plural(out.length, 'release') + ' in the last two weeks, ' + (yours === out.length ? 'all yours' : yours ? yours + ' yours' : 'none yours yet') : 'Nothing in the last two weeks') + '. ' + (soon ? soon + ' on the way.' : 'Nothing announced.'));
    for (const b of root.querySelectorAll('.tri [data-show]')) b.setAttribute('aria-pressed', b.dataset.show === S.show);
    const sc = f('scope'); put(sc, S.scope === 'all' ? 'Every artist' : 'Artists you follow'); sc.hidden = f('scope2').hidden = S.fell; put(f('scope2'), S.scope === 'all' ? 'Only artists you follow' : 'Every artist'); f('list').href = '/new?view=list&scope=' + S.scope + '&show=' + S.show; f('today').hidden = !RL.length;
    f('plate').hidden = !r; root.toggleAttribute('data-none', !r); nothing(); if (!r) { put(f('hint'), ''); return; }
    const t = f('t'); put(t, r.title); t.dataset.long = r.title.length > 60 ? 2 : r.title.length > 26 ? 1 : 0; put(f('by'), r.artist); f('by').href = '/artist/' + r.artist_id; put(f('k'), when(r.d) + ', ' + full(r) + '.');
    put(f('a'), S.say || (KIND[r.type] || 'Release') + (r.songs ? ', ' + plural(r.songs, 'song') : '') + '. ' + state(r));
    const go = f('go'), find = f('find'), drop = f('drop'), w = r.wait, left = r.songs - r.own, stuck = r.d <= 0 && !mine(r) && !r.job && (!r.tidal || !!r.why || !!(w && w.gave_up));
    go.hidden = !!r.job || r.d <= 0 && (mine(r) || stuck) || r.d > 0 && (!!w || mine(r)); go.disabled = S.busy; put(go, r.d > 0 ? 'Get it that day' : w && !w.gave_up ? 'Get it now' : r.own ? 'Get the other ' + (left === 1 ? 'song' : left) : 'Get it');
    find.hidden = !stuck; put(find, r.why || w ? 'Find a copy' : 'Look for it'); find.href = '/add?artist=' + encodeURIComponent(r.artist) + '&album=' + encodeURIComponent(r.title);
    drop.hidden = !w || !!r.job || w.gave_up; drop.disabled = S.busy; put(drop, r.d > 0 ? 'Do not get it' : 'Stop trying'); f('see').href = '/album/' + r.id; f('job').hidden = !r.job;
    const i = RL.indexOf(r); f('prev').disabled = !i; f('next').disabled = i === RL.length - 1;
    put(f('hint'), r.d > 0 ? 'The blocks split as the day comes closer. On ' + short(r) + ' it is whole.' : soon && S.show !== 'missing' ? 'The bigger the blocks, the further away it still is.' : '');
  }
  function nothing() {
    const e = f('none'), [h, p, acts] = e.children, b = acts.firstElementChild; e.hidden = !!S.sel; if (S.sel) return; const all = S.scope === 'all' || S.fell;
    if (ALL.length) { put(h, S.show === 'upcoming' ? 'Nothing announced yet' : 'You have it all'); put(p, S.show === 'upcoming' ? 'New dates appear here by themselves.' : 'Everything that came out in the last three months is yours.'); put(b, 'Show everything'); b.onclick = () => { S.show = 'all'; filter(); }; b.hidden = false; }
    else { put(h, 'Nothing new'); put(p, all ? 'No artist in your library brought anything out in the last three months.' : 'The artists you follow brought nothing out in the last three months.'); put(b, 'Look at every artist'); b.onclick = () => f('scope').click(); b.hidden = all; }
  }

  // ---- doing things --------------------------------------------------------------------------------------------------
  function send(path, body, now) {
    const r = S.sel; if (!r || S.busy) return; S.busy = true; S.say = ''; const was = [r.wait, r.job, r.why]; now(r); awake = 1; words();
    fetch('/new/' + r.id + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(a => a.json().catch(() => ({})).then(j => {
      if (a.ok || a.status === 409) return load(); [r.wait, r.job, r.why] = was; if (S.sel === r) S.say = 'That did not work: ' + String(j.error || 'Cadence said no').replace(/\.$/, '') + '.';
    }), () => { [r.wait, r.job, r.why] = was; if (S.sel === r) S.say = 'Could not reach Cadence. Is it running?'; }).catch(() => {}).then(() => { S.busy = false; awake = 1; words(); again(); ask(); });
  }
  const wait = on => send('/wait', { on }, r => { r.wait = on ? { tries: 0, note: null, gave_up: false } : null; });
  f('go').onclick = () => { if (S.sel.d > 0) return wait(true); send('/get', {}, r => { r.job = { running: false, place: null }; r.why = null; }); }; f('drop').onclick = () => wait(false);
  f('prev').onclick = () => step(-1); f('next').onclick = () => step(1); f('today').onclick = e => { e.target.closest('details').open = false; const p = RL.filter(r => r.d <= 0); pick(p[p.length - 1] || RL[0]); };
  f('scope').onclick = () => { S.scope = S.scope === 'all' ? 'followed' : 'all'; words(); load().then(keep).catch(lost); };
  f('scope2').onclick = e => { e.target.closest('details').open = false; f('scope').click(); };
  for (const b of root.querySelectorAll('.tri [data-show]')) b.onclick = () => { S.show = b.dataset.show; filter(); keep(); };
  addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest('input, textarea, select, dialog, [role="listbox"]') || document.querySelector('dialog[open]')) return;
    const n = { ArrowRight: 1, ArrowLeft: -1, PageDown: 5, PageUp: -5, Home: -1e4, End: 1e4 }[e.key]; if (n) { e.preventDefault(); step(n); }
  });
  let turn = 0; const wheel = e => { const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY; if (e.ctrlKey || phone.matches) return; e.preventDefault(); turn += e.deltaMode ? d * 30 : d; if (Math.abs(turn) > 50) { step(Math.sign(turn)); turn = 0; } };
  line.addEventListener('wheel', wheel, { passive: false }); pic.addEventListener('wheel', wheel, { passive: false });
  // the strip: point at one to read it, press it to choose it, or drag along
  const under = x => RL.find(r => x >= r.x && x < r.x + r.w) || null, at = e => (e.clientX - line.getBoundingClientRect().left) * line.offsetWidth / (line.getBoundingClientRect().width || 1); let down = null;
  const over = r => { if (S.over === r) return; S.over = r; tip.hidden = !r; awake = 1; again(); if (!r) return; put(tip.firstChild, r.artist + ', ' + r.title); put(tip.lastChild, when(r.d) + (r.d > 0 ? (r.wait ? '. ' + ON : '.') : mine(r) ? '. Yours.' : r.own ? '. You have ' + r.own + ' of ' + r.songs + '.' : '. Not yours yet.')); };
  line.addEventListener('pointerdown', e => { if (e.button) return; down = { x: at(e), moved: false }; line.setPointerCapture(e.pointerId); });
  line.addEventListener('pointermove', e => { const x = at(e); if (!down) { if (e.pointerType === 'mouse') over(under(x)); return; } if (Math.abs(x - down.x) > 6) down.moved = true; if (down.moved) { over(null); const r = under(clamp(x, 1, line.offsetWidth - 1)); if (r) pick(r); } });
  line.addEventListener('pointerup', e => { if (down && !down.moved) { pick(under(at(e))); over(null); } down = null; }); line.addEventListener('pointercancel', () => { down = null; }); line.addEventListener('pointerleave', () => { if (!down) over(null); });
  let swipe = null; pic.addEventListener('pointerdown', e => { swipe = e.clientX; pic.setPointerCapture(e.pointerId); }); pic.addEventListener('pointerup', e => { const d = swipe === null ? 0 : e.clientX - swipe; swipe = null; if (Math.abs(d) > 36) step(d < 0 ? 1 : -1); }); pic.addEventListener('pointercancel', () => { swipe = null; });

  // ---- where everything belongs --------------------------------------------------------------------------------------
  let W = 0, H = 0, TOP = 0, queue = []; const LOW = 26;
  // covers are asked for from the chosen one outwards
  function near() { const i = ALL.indexOf(S.sel); queue = ALL.map((r, j) => [Math.abs(j - i), r]).sort((a, b) => a[0] - b[0]).map(a => a[1]); for (const r of queue) r.tex = r.tex || Look.cover(r.id, r.id); }
  function lay() {
    awake = 1; again(); W = line.offsetWidth; TOP = phone.matches ? 30 : 38; H = line.offsetHeight - TOP - LOW; const n = RL.length; if (!W) return; if (!n) { for (const r of ALL) { r.tw = 0; if (still) r.w = 0; } return; }
    const i = RL.indexOf(S.sel), big = Math.min(H, Math.max(W / n * 3.2, phone.matches ? 40 : 84)), least = Math.min(n > 60 ? 4 : phone.matches ? 7 : 14, W / n * .6), size = wide => RL.map((r, j) => Math.max(least, big * Math.exp(-(j - i) * (j - i) / wide)));
    let wide = n > 60 ? 60 : phone.matches ? 7 : 26, w, k, sum; do { w = size(wide); sum = w.reduce((a, b) => a + b, 0); k = Math.min(W / sum, H / Math.max(...w)); wide *= 1.3; } while (sum * k < W - 1 && wide < 1e5);      // more of them get wide when there is room
    let x = 0; const place = new Map(RL.map((r, j) => [r, w[j] * k]));
    for (const r of ALL) { const t = place.get(r) || 0; r.tx = x; r.tw = t; x += t; if (r.x === null || still) { r.x = r.tx; r.w = r.tw; } }
  }

  // ---- drawing -------------------------------------------------------------------------------------------------------
  const chance = Float32Array.from({ length: 576 }, (_, i) => { const v = Math.sin(i * 127.1 + 3.7) * 43758.5453; return v - Math.floor(v); });
  const FACE = (b, z) => (b ? '700 ' : '') + z + 'px "Atkinson Hyperlegible", sans-serif';
  function text(x, s, X, Y, al, bold) { x.font = FACE(bold, 16); x.textBaseline = 'middle'; x.textAlign = al || 'left'; x.lineWidth = 5; x.lineJoin = 'round'; x.strokeStyle = 'rgba(5,9,14,.85)'; x.strokeText(s, X, Y); x.fillStyle = bold ? '#fff' : '#D5DEE2'; x.fillText(s, X, Y); }
  // yours, on its way, or not to be had: a little sign in the corner, drawn on a grid of 9
  const TICK = [[2, 4], [3, 5], [4, 4], [5, 3], [6, 2], [2, 5], [3, 6], [4, 5], [5, 4], [6, 3]].map(a => [...a, 1, 1]), CLOCK = [[4, 2, 1, 4], [4, 5, 3, 1]], MARK = [[4, 2, 1, 3], [4, 6, 1, 1]];
  function sign(x, r, X, Y, z) { const w = r.wait, s = mine(r) ? TICK : w ? w.gave_up ? MARK : CLOCK : null; if (!s) return; X -= 9 * z; Y -= 9 * z; x.fillStyle = s === MARK ? '#FFC653' : '#fff'; x.fillRect(X, Y, 9 * z, 9 * z); x.fillStyle = '#08131C'; for (const [a, b, c, d] of s) x.fillRect(X + a * z, Y + b * z, c * z, d * z); }
  // the picture: every block of the last level splits at its own moment
  function blocks(x, r, k, Z) {
    const top = level(r), p = clamp(k, 0, 1) * (top + 1), l = Math.min(top, Math.floor(p)), part = clamp(p - l, 0, 1); x.drawImage(Look.print(r.tex, LEVELS[l]), 0, 0, Z, Z); if (l >= top || !part) return;
    const q = Math.min(LEVELS[l], 24), next = Look.print(r.tex, LEVELS[l + 1]), s = N / q, u = Z / N;
    for (let j = 0; j < q; j++) for (let i = 0; i < q; i++) if (chance[j * q + i] < part) x.drawImage(next, i * s, j * s, s, s, i * s * u, j * s * u, s * u, s * u);
  }
  let cur = null, from = null, k = 1, shownTex = null, filled = 0;
  function picture(dt) {
    const x = Look.sharp(pic), Z = pic.clientWidth, r = S.sel; if (!r || !Z) { cur = null; return false; }
    if (!cur || cur.id !== r.id) { from = cur; k = still ? 1 : 0; filled = r.job && r.job.total ? r.job.done / r.job.total : 0; } cur = r; k = Math.min(1, k + dt * 1.9); x.fillStyle = '#04080E'; x.fillRect(0, 0, Z, Z);
    if (from && from.tex && k < .3) { x.drawImage(Look.print(from.tex, 4), 0, 0, Z, Z); x.globalAlpha = clamp(k / .16, 0, 1); x.drawImage(Look.print(r.tex, 4), 0, 0, Z, Z); x.globalAlpha = 1; if (k > .16) blocks(x, r, (k - .16) / .84, Z); } else blocks(x, r, (k - .16) / .84, Z);
    if (r.job) { const to = r.job.total ? r.job.done / r.job.total : 0; filled += (to - filled) * (still ? 1 : 1 - Math.exp(-dt * 5)); x.fillStyle = 'rgba(5,10,16,.7)'; x.fillRect(0, Z - 10, Z, 10); x.fillStyle = '#fff'; x.fillRect(0, Z - 10, Math.round(Z * filled), 10); }
    sign(x, r, Z - 10, Z - (r.job ? 20 : 10), phone.matches ? 3 : 4); return k < 1;
  }
  function strip(dt) {
    const x = Look.sharp(line), e = still ? 1 : 1 - Math.exp(-dt * 10); let moving = false, edge = null, first = null, last = null;
    for (const r of ALL) {
      r.x += (r.tx - r.x) * e; r.w += (r.tw - r.w) * e; if (Math.abs(r.tx - r.x) + Math.abs(r.tw - r.w) > .15) moving = true; else { r.x = r.tx; r.w = r.tw; }
      if (r.w < .5 || !r.tex) continue; const on = r === S.sel, up = on ? 12 : r === S.over ? 6 : 0, X = Math.round(r.x), w = Math.max(1, Math.round(r.x + r.w) - X - (r.w > 8 ? 2 : r.w > 3 ? 1 : 0)), Y = TOP - up, cut = Math.min(N, N * w / H);
      x.drawImage(Look.print(r.tex, LEVELS[level(r)]), (N - cut) / 2, 0, cut, N, X, Y, w, H); if (r.w > 26) sign(x, r, X + w - 3, Y + H - 3, 2); else if (r.wait && r.w > 4) { x.fillStyle = r.wait.gave_up ? '#FFC653' : '#fff'; x.fillRect(X, Y + H - 4, w, 4); }
      if (r.job) { x.fillStyle = '#fff'; x.fillRect(X, Y + H - 4, Math.max(2, Math.round(w * (r.job.total ? r.job.done / r.job.total : 0))), 4); }
      if (on) { x.fillStyle = '#fff'; x.fillRect(X, Y - 6, w, 4); x.fillRect(X, Y + H + 2, w, 4); } if (r.d > 0 && edge === null) edge = r.x - 1; first = first || r; last = r;
    }
    if (!last) return moving; if (edge === null) edge = last.x + last.w + 1; edge = clamp(edge, 1, W - 1); x.fillStyle = '#fff'; x.fillRect(Math.round(edge) - 1, 0, 2, TOP - 2); const left = edge > W - 70; text(x, 'Today', edge + (left ? -8 : 8), 9, left ? 'right' : 'left', true);
    if (first !== last) { text(x, short(first), Math.max(0, first.x), TOP + H + 17); text(x, short(last), Math.min(W, last.x + last.w), TOP + H + 17, 'right'); } else text(x, short(first), first.x, TOP + H + 17);
    if (S.over) { const w = tip.offsetWidth; tip.style.transform = 'translateX(' + Math.round(clamp(S.over.x + S.over.w / 2 - w / 2, 0, W - w)) + 'px)'; } return moving;
  }
  // light behind the picture, in square rings
  let air = null, lit = Look.cover(0, 5).sky;
  function rings(w, h, base, phase, swing, cell) { const b = pic.getBoundingClientRect(), cx = (b.left + b.width / 2) / cell, cy = (b.top + b.height / 2) / cell, R = (b.width || 500) / 2 / cell, F = 520 / cell; for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) { const d = Math.max(Math.abs(x - cx), Math.abs(y - cy)); base[i] = clamp(.8 - Math.abs(d - R) / F, .04, 1) * .62; swing[i] = base[i] * .5; phase[i] = d * 3.2 * cell / 2; } }
  function tick(t, dt, sky) {
    if (sky) { for (const r of queue) { const c = Look.cover(r.id, r.id); if (c !== r.tex) { r.tex = c; awake = 1; } } if (S.sel && S.sel.tex) lit = (S.over && S.over.tex || S.sel.tex).sky; air.paint(t, dt, lit, .8); }
    if (!awake) return; const a = picture(dt), b = strip(dt), c = S.sel && S.sel.job && S.sel.job.total && Math.abs(S.sel.job.done / S.sel.job.total - filled) > .002; awake = a || b || c ? 1 : 0;
  }
  function lost() { if (!loaded) { put(f('sum'), 'Cadence could not read the new releases. Reload the page to try again.'); } }

  addEventListener('resize', () => { air.W = 0; air.size(); lay(); }); new ResizeObserver(() => { air.W = 0; air.size(); lay(); }).observe(pic); document.fonts.load(FACE(1, 16)).then(lay).catch(() => {}); document.fonts.load(FACE(0, 16)).then(lay).catch(() => {});
  addEventListener('hashchange', () => { const r = ALL.find(r => r.id === +location.hash.slice(1)); if (r) { if (!fits(r)) { S.show = 'all'; S.sel = r; filter(); } else pick(r); } }); document.addEventListener('visibilitychange', () => { if (!document.hidden && loaded) load().catch(() => {}); }); addEventListener('pageshow', e => { if (e.persisted) load().catch(() => {}); });
  air = new Look.Sky(document.querySelector('.sky'), rings, 40); load(+location.hash.slice(1) || 0).catch(lost).then(ask); again = Look.run(tick);
})();
