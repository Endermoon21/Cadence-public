// An artist and their albums: the fold. Every release is its cover folded up like a fan, one fold per song, side by side in
// the order they came out; one of them is always open. Choosing an album unfolds its cover and cuts it into a strip per
// song, each as tall as the song is long and in line with its row, while the other releases fold up into a small strip to
// jump between them. A song you do not have is a faint print, a lossy one has bigger pixels.
//
// It is the page of /artist/<id> and /album/<id>, and the Library (wall.js) opens it in place over the wall: a tile unfolds
// into the artist, and going back folds it up into the tile again. On a phone the releases are bands under each other.
(function () {
  const root = document.querySelector('[data-fold]'); if (!root || !window.Look) return;
  const { clamp, still, N } = Look, f = k => root.querySelector('[data-f="' + k + '"]'), m = k => root.querySelector('[data-m="' + k + '"]');
  const cv = root.querySelector('.fold-cv'), inner = root.querySelector('.fold-in'), hit = root.querySelector('.fold-hit'), head = root.querySelector('.fold-head'), L = f('list');
  const phone = matchMedia('(max-width: 760px)'), HOST = 'http://' + location.hostname + ':8765', reach = root.dataset.serve === '1';
  const wall = !!document.querySelector('[data-wall]');                    // opened over the Library, or a page of its own
  const KIND = { album: 'Album', ep: 'EP', single: 'Single', compilation: 'Compilation' }, STATE = { a: 2, b: 0, c: 1 };
  const plural = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's'), songs = n => plural(n, 'song'), put = (e, t) => { if (e.textContent !== t) e.textContent = t; };
  const mmss = s => s ? Math.floor(s / 60) + ':' + String(Math.round(s) % 60).padStart(2, '0') : '';
  const long = s => { const n = Math.round(s / 60); return n < 60 ? n + ' min' : Math.floor(n / 60) + ' h' + (n % 60 ? ' ' + n % 60 + ' min' : ''); };
  const size = b => b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB';
  const day = d => new Date(d + 'T12:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' });
  const PER_S = 115e3;                                                      // a second of FLAC, for "about 300 MB"

  // S.al: the album that is open, or null for the artist; S.over: the release that is unfolded (or pointed at, in an album);
  // S.song: the song pointed at; S.open: the song whose row is open; S.pick: choosing a copy, { k: one song or 0 for what is missing, i: which copy }
  const S = { A: null, al: null, over: null, song: null, open: null, show: 'all', ask: null, who: false, pick: null, note: null, busy: '' };
  let AL = [], on = false, leaving = 0, wake = 1, born = 1, lit = null, detail = null, detailFor = 0;
  const P = new Map();                                                      // release -> where it is (r), how fast it moves (v), where it belongs (t), its place in the small strip (m), how much of it is cut into strips (q)

  // ---- the artist ---------------------------------------------------------------------------------------------------
  const kept = new Map();
  function load(id, release) {
    return fetch('/api/fold/' + id + (release ? '?release=' + release : '')).then(r => { if (r.status === 404) return null; if (!r.ok) throw 0; return r.json(); })
      .then(d => { if (d) { if (kept.size > 40) kept.clear(); kept.set(id, d); } return d; });
  }
  const own = a => a.s.reduce((n, s) => n + (s.st > 0), 0), low = a => a.s.reduce((n, s) => n + (s.st === 1), 0), weight = a => a.s.length || a.blank;
  const secs = s => s.d || 210, dur = a => a.s.reduce((n, s) => n + s.d, 0), kindOf = a => a.type === 'ep' || a.type === 'single' ? 'ep' : 'album';
  const year = a => a.date.slice(0, 4), soon = a => a.date > S.A.today;
  function release(r, i) {
    const a = { id: r.id, n: r.title, type: r.type, date: r.date, editions: r.editions, i, blank: r.tracks || 6, wait: r.wait, discs: r.songs.some(s => s[4] > 1) };
    a.s = r.songs.map(([k, n, d, st, disc, no], j) => ({ k, n, d, st: STATE[st], disc, no: no || j + 1, i: j, al: a, v: STATE[st] ? 1 : 0 })); return a;
  }
  // new answers for the same artist: whatever changed eases over, whatever is open stays open
  function take(d) {
    const same = S.A && S.A.id === d.id, was = new Map(AL.map(a => [a.id, a])), at = same && S.al && S.al.id, over = same && S.over && S.over.id, open = same && S.open && S.open.k;
    S.A = d; AL = d.releases.map(release);
    for (const a of AL) { const b = was.get(a.id); if (!same || !b) continue; const old = new Map(b.s.map(s => [s.k, s])); for (const s of a.s) { const o = old.get(s.k); if (o) { s.v = o.v; s.y = o.y; s.h = o.h; s.o = o.o; } } }
    const places = new Map(P); P.clear(); for (const a of AL) { const b = was.get(a.id); P.set(a, same && b && places.get(b) || {}); }
    S.al = at ? AL.find(a => a.id === at) || null : null; S.over = AL.find(a => a.id === over) || null; S.song = null;
    S.open = S.al && open ? S.al.s.find(s => s.k === open) || null : null; if (!same) { S.show = 'all'; S.ask = null; S.who = false; S.pick = null; S.note = null; S.busy = ''; }
  }
  // the newest one with songs, and one you have if there is any
  const newest = l => { const r = l.slice().reverse(); return r.find(a => own(a)) || r.find(a => a.s.length) || r[0] || null; };
  const shown = a => S.ask ? S.ask[kindOf(a)] && own(a) < a.s.length : S.show === 'all' || (S.show === 'miss' ? own(a) < a.s.length || !a.s.length : kindOf(a) === S.show);

  // ---- where everything belongs --------------------------------------------------------------------------------------
  let W = 0, VH = 0, PH = false, MX = 36, IN = 0, Y0 = 0, TH = 0, BW = 0, FH = 0, MY = 0, MINI = 36, CH = 0, ROW = [], OY = 0, G = null;
  const G0 = { row: 31, more: 58, pull: 26, k: 13, fold: .4 }, G1 = { row: 46, more: 100, pull: 10, k: 14, fold: .5 };
  const zoom = () => root.offsetWidth ? root.getBoundingClientRect().width / root.offsetWidth : 1;
  // a strip is as tall as its song is long, but never too small to read or to tap
  function strips(big, slim) {
    const a = S.al, n = a.s.length, T = a.s.reduce((t, s) => t + secs(s), 0), mean = T / n; const row = slim ? Math.min(G.row, big / n) : G.row; TH = Math.max(big, Math.round(n * row * (slim ? 1 : 1.12))); ROW = [];
    const free = TH - n * row, extra = a.s.map(s => Math.max(0, secs(s) - mean * .45)), E = extra.reduce((p, q) => p + q, 0) || 1, exact = a.s.every(s => secs(s) / T * TH >= row); let y = 0;
    a.s.forEach((s, i) => { const h = exact ? secs(s) / T * TH : row + extra[i] / E * free, gap = i && s.disc !== a.s[i - 1].disc ? 22 : 0; y += gap; ROW.push({ y, h: S.open === s ? Math.max(h, G.row + G.more + (tall(s) ? 48 : 0)) : h, b: h }); y += ROW[i].h; }); TH = y;
  }
  const tall = s => PH && s.st > 0 && detail && (detail.songs[s.k] || {}).lossy && detail.songs[s.k].lossy.length > 0;
  // every release side by side in one small strip, to jump between them
  function small(x, y, w0, h) { const g = AL.length > 90 ? 0 : AL.length > 20 ? 1 : 3, T = AL.reduce((n, a) => n + weight(a), 0), u = (w0 - g * (AL.length - 1)) / T; for (const a of AL) { const w = weight(a) * u; P.get(a).m = [x, y, w, h]; x += w + g; } }
  function lay() {
    if (!on || !S.A) return; W = root.clientWidth; VH = root.clientHeight; PH = phone.matches; G = PH ? G1 : G0; MX = PH ? 16 : Math.max(W < 1000 ? 22 : 36, (W - 1480) / 2); IN = W - MX * 2; MINI = PH ? 34 : 36;
    root.style.setProperty('--mx', MX + 'px'); const A = S.al, y0 = head.offsetTop + head.offsetHeight; Y0 = Math.round(y0 + (PH ? 14 : 16)); const bar = root.querySelector('.fold-btns'), low = bar.offsetHeight ? bar.getBoundingClientRect().bottom - head.getBoundingClientRect().top : 0, bare = !AL.length; for (const e of [f('ask'), f('who')]) { e.style.top = (bare ? Y0 + (PH ? 0 : 30) : head.offsetTop + Math.round(low / zoom()) + 14) + 'px'; e.style.left = bare ? MX + 'px' : ''; e.style.right = bare && !PH ? 'auto' : ''; }
    const vis = AL.filter(shown);
    if (A) {
      const n = A.s.length, K = f('copies'), pick = S.pick; BW = PH ? pick ? 60 : Math.min(200, Math.round(IN * .36)) : Math.round(clamp(Math.min(n ? n * 72 : 420, IN * .42, VH - Y0 - 100), 240, 640)); root.style.setProperty('--bw', BW + 'px'); const tall = pick ? K.offsetHeight : 0, big = PH ? pick ? Math.max(tall, 300) : clamp(n * 72, 140, 440) : Math.max(BW, tall);
      if (n) strips(big, pick); else { TH = big; ROW = []; }
      const y = PH ? Y0 + 58 : Y0; MY = PH ? Y0 : Y0 + TH + 26; small(MX, MY, IN, MINI); for (const a of AL) { const p = P.get(a); p.t = a === A ? [MX, y, BW, TH] : p.m; }
      CH = PH ? y + TH + 90 : MY + MINI + 48; K.style.top = y + 'px'; const b = f('blank'); b.style.left = MX + BW + 30 + 'px'; b.style.top = y + (PH ? 0 : Math.max(0, TH / 2 - 90)) + 'px';
    } else if (PH) {
      BW = Math.min(200, Math.round(IN * .36)); root.style.setProperty('--bw', BW + 'px'); let y = Y0;
      for (const a of AL.slice().reverse()) { const v = shown(a), h = v ? Math.max(50, Math.round(weight(a) * 4.9)) : 3; P.get(a).t = [MX, y, BW, h]; y += h + (v ? 5 : 2); } CH = y + 30;
    } else {
      const n = AL.length, many = n > 20, g = n > 90 ? 0 : many ? 2 : 4, hid = n > 90 ? 0 : many ? 2 : 5, room = IN - g * (n - 1) - hid * (n - vis.length), w8 = a => Math.max(weight(a), 2), T = vis.reduce((t, a) => t + w8(a), 0);
      FH = Math.round(clamp(VH - Y0 - 134, 220, Math.min(720, IN * .53))); if (!(S.over && shown(S.over))) S.over = newest(vis); const o = S.over, u = room / Math.max(T, 1);
      const big = o ? Math.min(FH, room, Math.max(w8(o) * u, vis.length > 20 ? 300 : vis.length > 6 ? 390 : FH)) : 0, k = o ? Math.min(FH / 20, (room - big) / Math.max(1, T - w8(o))) : 0; let x = MX;
      for (const a of AL) { const w = !shown(a) ? hid : a === o ? big : Math.min(FH, w8(a) * k); P.get(a).t = [x, Y0, w, FH]; x += w + g; } CH = Y0 + FH + 134;
    }
    if (!AL.length) { CH = VH; const b = f('blank'); b.style.left = MX + 'px'; b.style.top = Y0 + 30 + 'px'; }
    if (still) leaving = 0; CH = Math.max(VH, Math.round(CH)); inner.style.height = CH + 'px';
    for (const a of AL) { const p = P.get(a); if (!p.r || still) { p.r = p.t.slice(); p.v = [0, 0, 0, 0]; p.q = a === A ? 1 : 0; } }
    stir();
  }
  const canvasH = () => Math.min(CH, Math.round(VH * 2.2));                // the canvas is taller than the window and steps along, so scrolling moves the picture and the words as one
  function size0() { const z = Math.min(2, Math.max(1, Math.ceil(devicePixelRatio || 1))), h = canvasH(); if (cv._w !== W || cv._h !== h || cv._z !== z) { cv._w = W; cv._h = h; cv._z = z; cv.width = Math.round(W * z); cv.height = Math.round(h * z); cv.style.width = W + 'px'; cv.style.height = h + 'px'; } }

  // ---- words ---------------------------------------------------------------------------------------------------------
  const jobOf = a => { const t = s => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ''); return S.A.jobs.find(j => j.title && t(j.title) === t(a.n)) || S.A.jobs.find(j => !j.title && own(a) < a.s.length); };
  const about = j => j.running ? 'Coming in now' + (j.total ? ', ' + j.done + ' of ' + j.total : '') + '.' : 'In line to come in.';
  const find = a => '/add?artist=' + encodeURIComponent(S.A.name) + (a ? '&album=' + encodeURIComponent(a.n) : '');
  const unsure = () => S.A.match === 'ambiguous';
  function sums() {                                                         // each song once, however many releases it is on
    const all = new Map(); for (const a of AL) for (const s of a.s) all.set(s.k, s); let have = 0, lossy = 0; for (const s of all.values()) { if (s.st) have++; if (s.st === 1) lossy++; } return { n: all.size, have, lossy };
  }
  function tally(n, have, lossy, none) { return (!n ? 'No songs yet' : have === n ? n > 2 ? 'You have all ' + songs(n) : 'You have it all' : have ? 'You have ' + have.toLocaleString('en') + ' of ' + songs(n) : none) + (lossy ? ', ' + lossy + ' lossy' : '') + '.'; }
  function words() {
    if (!S.A) return; const a = S.al, A = S.A; root.dataset.at = a ? 'album' : 'artist'; root.toggleAttribute('data-discs', !!(a && a.discs)); root.toggleAttribute('data-none', !AL.length);
    const { n, have, lossy } = a ? { n: a.s.length, have: own(a), lossy: low(a) } : sums(), miss = n - have, title = a ? a.n : A.name, years = AL.map(year).filter(Boolean), job = a ? jobOf(a) : A.jobs[0];
    put(f('t'), title); f('t').dataset.long = title.length > 50 ? 2 : title.length > 22 ? 1 : 0; document.title = title + (a ? ' · ' + A.name : '') + ' · Cadence';
    put(f('back'), PH ? '<' : a ? '< ' + (A.name.length > 24 ? 'Artist' : A.name) : '< Library'); f('back').setAttribute('aria-label', 'Back to ' + (a ? A.name : 'the Library'));
    put(f('k'), a ? 'By ' + A.name + (a.date ? ', ' + year(a) : '') + '.' + (n ? ' ' + songs(n) + (dur(a) ? ', ' + long(dur(a)) : '') + '.' : '')
      : AL.length ? plural(AL.length, 'release') + (years.length ? years[0] === years[years.length - 1] ? ' from ' + years[0] : ' from ' + years[0] + ' to ' + years[years.length - 1] : '') + '.' : 'No releases yet.');
    const extra = !a && A.total > n && !miss ? A.total - A.owned : 0;
    put(f('a'), S.busy || (S.note ? S.note.text : job ? (a || !job.title ? about(job) : job.title + ': ' + about(job).toLowerCase()) : !AL.length ? '' : a && soon(a) ? 'Out on ' + day(a.date) + '.' + (a.wait ? ' Cadence gets it that day.' : '') : tally(n, have, lossy, a ? 'Not yours yet' : 'None of the ' + songs(n) + ' are yours yet') + (extra ? ' Other editions have ' + extra + ' more.' : '')));
    const act = S.note && S.note.act; f('undo').hidden = !act || !!S.busy; if (act) put(f('undo'), act[0]);
    const go = f('go'), which = f('which'); which.hidden = !unsure() || !!a || !AL.length; go.hidden = !which.hidden || !miss || !!job || !!S.ask || !!S.pick || !!(S.note && S.note.act) || (!a && !A.linked); const early = !!a && soon(a) && (miss || !n) && !job; if (early) go.hidden = !!(S.note && S.note.act) || !!S.busy; go.classList.toggle('ghost', early && a.wait);
    put(go, have ? 'Get the missing ' + (miss === 1 ? 'song' : miss) : a ? 'Get this ' + ({ ep: 'EP', single: 'single' }[a.type] || 'album') : PH ? 'Get it all' : 'Get everything'); go.href = find(a); go.role = early ? 'button' : null; if (early) { put(go, a.wait ? 'Do not get it' : 'Get it that day'); go.href = '/new#' + a.id; }
    f('follow').hidden = !!a; put(f('follow'), A.followed ? 'Following' : 'Follow'); f('follow').setAttribute('aria-pressed', A.followed);
    const count = { all: AL.length, album: 0, ep: 0, miss: 0 }; for (const r of AL) { count[kindOf(r)]++; if (own(r) < r.s.length || !r.s.length) count.miss++; }
    for (const b of f('show').children) { const k = b.dataset.show; b.setAttribute('aria-pressed', S.show === k); b.hidden = k !== 'all' && (!count[k] || count[k] === count.all); put(b.lastChild, count[k]); } f('show').hidden = !!a || !!S.ask || AL.length < 2 || [...f('show').children].every(b => b.hidden || b.dataset.show === 'all');
    m('another').hidden = !a || !have; m('another').href = find(a); m('hand').hidden = !a || !a.s.length || have - lossy === n || soon(a) || !!S.pick;
    m('copy').hidden = m('csv').hidden = !!a || !miss; m('csv').href = '/missing.csv?artist=' + A.id; m('list').href = (a ? '/album/' + a.id : '/artist/' + A.id) + '?view=list'; m('delete').hidden = m('line').hidden = !a || !have;
    put(m('delete'), 'Delete this ' + (a ? { ep: 'EP', single: 'single' }[a.type] || 'album' : 'album')); f('ask').hidden = !S.ask; if (S.ask) prices(); L.hidden = !!S.pick; f('copies').hidden = !S.pick; if (S.pick) choose(); f('who').hidden = !S.who; which.setAttribute('aria-expanded', S.who); nothing();
  }
  // an album without songs, or an artist without albums: why, and what to do about it
  function nothing() {
    const e = f('blank'), a = S.al, A = S.A, [h, p, b] = e.children; e.hidden = S.who || !!(a ? a.s.length : AL.length); if (e.hidden) return; b.className = 'btn ghost'; b.hidden = false; b.disabled = !!S.busy;
    if (a) { const w = soon(a); put(h, w ? 'Not out yet' : 'No track list yet'); put(p, w ? 'It comes out on ' + day(a.date) + '. The songs appear here once Tidal lists them.' : 'Tidal had no songs for this one the last time Cadence looked.'); put(b, 'Look again'); b.onclick = lookAgain; b.hidden = !reach; }
    else if (unsure() || !A.linked) { put(h, unsure() ? 'More than one artist has this name' : 'Cadence has not found them on Tidal'); put(p, 'Choose the right one and their albums appear here. Nothing is downloaded.'); put(b, 'Which artist?'); b.classList.replace('ghost', 'gold'); b.onclick = choices; b.hidden = !reach; if (b.hidden) put(p, 'Choosing one needs Cadence\'s download server, which this page cannot reach.'); }
    else { put(h, 'No releases yet'); put(p, 'Cadence has not read their albums from Tidal yet. It only reads the list, nothing is downloaded.'); put(b, 'Look for their albums'); b.onclick = () => pin(A.tidal); b.hidden = !reach; }
  }
  let noteT = 0; function say(text, act, ms) { S.note = { text, act }; clearTimeout(noteT); noteT = setTimeout(() => { S.note = null; words(); lay(); }, ms || (act ? 10000 : 6000)); words(); lay(); }
  const busy = t => { S.busy = t; if (t) S.note = null; words(); lay(); };

  // ---- the list: on a phone the releases, on both the songs. A row is drawn together with its strip of the cover -------
  let LI = [];
  const el = (tag, cls, type) => { const e = document.createElement(tag); if (cls) e.className = cls; if (type) e.type = type; return e; };
  function rows() {
    const A = S.al, l = !S.A ? [] : A ? A.s : PH ? AL.slice().reverse() : AL;
    LI = l.map(o => {
      const e = el('li'), b = el('button', 'fold-row1', 'button'); e._o = o; e.append(b);
      if (!A) { b.append(el('b'), el('span')); put(b.firstChild, o.n); b.onclick = () => open(o); b.onfocus = () => { if (!PH && b.matches(':focus-visible')) point(o); }; }
      else {
        const get = el('button', 'fold-get', 'button'), d = el('div', 'fold-det'); b.append(el('i'), el('b'), el('span'), el('em')); const [no, name, , len] = b.children; put(no, (A.discs ? o.disc + '-' : '') + o.no); put(name, o.n); put(len, mmss(o.d));
        put(get, 'Get'); get.setAttribute('aria-label', 'Get ' + o.n); get.onclick = () => pick(o); b.setAttribute('aria-expanded', false); b.onclick = () => { S.open = S.open === o ? null : o; mark(); lay(); }; e.append(get, d);
      }
      e.onpointerenter = v => { if (v.pointerType === 'touch') return; if (A) S.song = o; else if (PH) S.over = o; mark(); }; e.onpointerleave = () => { if (A && S.song === o) { S.song = null; mark(); } }; return e;
    });
    L.replaceChildren(...LI); mark();
  }
  function mark() {
    stir(); const A = S.al, busy = A && jobOf(A);
    for (const e of LI) {
      const o = e._o, b = e.firstChild;
      if (!A) { const h = own(o), n = o.s.length, t = (o.date ? year(o) + ', ' : '') + (!n ? 'no track list yet' : h === n ? n === 1 ? '1 song, yours' : 'all ' + songs(n) : h ? h + ' of ' + songs(n) : n === 1 ? '1 song, not yours' : songs(n) + ', none yours'); if (PH) put(b.children[1], t); else { b.setAttribute('aria-label', o.n + ', ' + t); b.tabIndex = o === S.over ? 0 : -1; } e.dataset.st = h ? 2 : 0; e.inert = !shown(o); continue; }
      const op = S.open === o, job = comes(busy, o) && busy, [, get, d] = e.children; put(b.children[2], o.st === 1 ? 'Lossy' : !o.st && job ? job.running ? 'Coming in' : 'In line' : ''); e.dataset.st = o.st; get.hidden = !!o.st || op || !!job; e.toggleAttribute('data-coming', !o.st && !!job); e.toggleAttribute('data-on', S.song === o && !op); e.toggleAttribute('data-open', op); b.setAttribute('aria-expanded', op); d.hidden = !op; if (op) tell(o, d);
    }
  }
  // what a song's open row says and does
  const comes = (j, s) => !!j && (!j.songs || j.songs.includes(s.k));       // is this download for this song, too?
  function tell(s, d) {
    const i = detail && detail.songs[s.k], p = el('p'), acts = [], busy = jobOf(s.al), job = comes(busy, s) && busy, button = (t, go) => { const b = el('button', 'btn ghost', 'button'); put(b, t); b.onclick = go; acts.push(b); };
    if (!s.st) { put(p, job ? about(job) : "You don't have this one yet."); if (!job) button('Get it', () => pick(s)); }
    else if (!i) put(p, 'Looking it up.');
    else {
      put(p, [i.q, i.size ? size(i.size) : ''].filter(Boolean).join(', ') + '. ' + (i.where.length ? 'Yours as part of ' + i.where.join(', ') + '.' : i.card ? 'On the server and the player card.' : 'On the server.')); if (s.st === 1) button(job ? 'On its way' : 'Get lossless', () => { if (!job) pick(s); });
      if (i.lossy.length) button('Delete the lossy copy', () => trash(i.lossy, 'The lossy copy of ' + s.n)); if (i.ids.length) button('Delete', () => trash(i.ids, s.n));
    }
    const key = p.textContent + acts.length + (S.busy ? 1 : 0); if (d._key === key) return; d._key = key; acts.forEach(b => { if (S.busy) b.disabled = true; }); d.replaceChildren(p, ...acts);
  }
  function look() { const id = S.al && S.al.id; if (!id) return; if (detailFor !== id) { detail = null; detailFor = id; } fetch('/api/fold/album/' + id).then(r => r.ok ? r.json() : null).then(d => { if (!d || detailFor !== id) return; detail = d; if (S.al) { mark(); lay(); } }).catch(() => {}); }

  // ---- doing things --------------------------------------------------------------------------------------------------
  const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json().catch(() => ({})).then(j => ({ ok: r.ok, status: r.status, j })));
  const LOST = 'Could not reach Cadence. Is it running?', wait = ms => new Promise(r => setTimeout(r, ms));
  let polling = 0;
  function refresh(quiet) {                                                 // ask again, and let what changed ease over
    const A = S.A; if (!A || !on) return Promise.resolve(); clearTimeout(polling);
    return load(A.id, S.al && S.al.id).then(d => {
      if (!on || !S.A || S.A.id !== A.id || !d) return; const before = JSON.stringify([S.A.releases, S.A.jobs, S.A.followed, S.A.match]), shape = AL.map(a => a.id + ':' + a.s.length).join(), y = root.scrollTop;
      if (before !== JSON.stringify([d.releases, d.jobs, d.followed, d.match])) { take(d); words(); if (shape === AL.map(a => a.id + ':' + a.s.length).join()) { LI.forEach(e => { const o = e._o; e._o = o.al ? S.al && S.al.s[o.i] || o : AL[o.i]; }); rebind(); } else rows(); lay(); root.scrollTop = y; if (S.al) look(); if (window.Fold.changed) window.Fold.changed(d); }
      if (d.jobs.length) polling = setTimeout(refresh, 6000);
    }).catch(() => { if (!quiet) say(LOST); });
  }
  function rebind() { const y = document.activeElement, i = LI.findIndex(e => e.contains(y)); rows(); if (i >= 0 && LI[i]) LI[i].firstChild.focus({ preventScroll: true }); }
  const server = (path, body) => window.cadenceApi(path, body).then(r => r.json().catch(() => ({})).then(j => ({ ok: r.ok, status: r.status, j })));
  const signIn = ['Sign in', () => window.open(HOST + '/trash', '_blank', 'noopener')];
  async function trash(ids, name) {
    if (S.busy) return; busy('Moving it to the Trash.'); let moved = 0, gone = 0, bad = 0; const batches = [];
    try {
      for (let i = 0; i < ids.length; i += 300) {
        const { ok, status, j } = await server('/trash/delete', { ids: ids.slice(i, i + 300) }); S.busy = '';
        if (status === 401) return say('Sign in to Cadence once in this browser, then delete.', signIn); if (!ok) { if (batches.length) break; return say(j.error || 'It could not be deleted. Nothing was changed.'); }
        if (j.batch) batches.push(j.batch); moved += j.moved || 0; gone += j.forgotten || 0; bad += [].concat(j.failed || [], j.skipped || []).filter(v => typeof v !== 'number').length + (typeof j.failed === 'number' ? j.failed : 0);
      }
    } catch (e) { S.busy = ''; return say(LOST); }
    S.open = null; await refresh(true);
    if (moved) say(name + (moved > 1 && !bad ? ', ' + plural(moved, 'file') + ', is' : ' is') + ' in the Trash.' + (bad ? ' ' + plural(bad, 'file') + ' could not be moved.' : ''), ['Undo', () => restore(batches)]); else say(gone ? 'That file was already gone, so Cadence forgot it.' : 'Nothing was deleted.');
  }
  async function restore(batches) {
    busy('Putting it back.'); let back = 0, why = '';
    try { for (const n of batches) { const { ok, j } = await server('/trash/restore', { batch: n, confirm: true }); if (ok) back += j.restored || 0; else why = why || j.error || 'It could not be put back.'; } } catch (e) { why = LOST; }
    S.busy = ''; await refresh(true); say(back ? 'It is back.' + (why ? ' Not all of it: ' + why : '') : (why || 'Nothing was put back.') + ' The files are safe in the Trash.', back && !why ? null : ['Open the Trash', () => window.open(HOST + '/trash', '_blank', 'noopener')]);
  }
  // "Get the missing 23": which kinds, how many, and about how big, from the same plan the download makes
  function askWhat() {
    S.who = false; S.pick = null; const boxes = [...f('ask').querySelectorAll('[data-kind]')], miss = k => AL.some(a => kindOf(a) === k && own(a) < a.s.length); S.ask = { album: miss('album'), ep: !miss('album'), plan: null, why: '' }; boxes.forEach(b => { b.checked = S.ask[b.dataset.kind]; });
    words(); mark(); lay(); const mine = S.ask;
    post('/add/artist/preview', { artist_id: S.A.id, types: ['album', 'ep', 'single', 'compilation'] }).then(({ ok, j }) => {
      if (S.ask !== mine) return; if (!ok) mine.why = j.error || 'Cadence could not work out what is missing.'; else if (j.already_queued) mine.why = 'Their music is already in line.'; else { const t = j.by_type || {}, c = (...k) => k.reduce((n, x) => n + ((t[x] || {}).tracks || 0), 0); mine.plan = { album: c('album', 'compilation'), ep: c('ep', 'single') }; if (!mine.plan.album && mine.plan.ep) { mine.album = false; mine.ep = true; } } prices(); mark(); lay();
    }).catch(() => { if (S.ask === mine) { mine.why = LOST; prices(); } });
  }
  function prices() {
    const q = S.ask, plan = q.plan, bare = AL.flatMap(a => a.s).filter(s => !s.st), mean = bare.reduce((t, s) => t + secs(s), 0) / (bare.length || 1); let n = 0;
    for (const b of f('ask').querySelectorAll('[data-kind]')) { const k = b.dataset.kind, c = plan ? plan[k] : null; b.disabled = c === 0; b.checked = q[k] && c !== 0; put(b.parentNode.lastElementChild, c === null ? '' : c ? c.toLocaleString('en') : 'None'); if (b.checked) n += c || 0; }
    put(f('size'), q.why || (!plan ? 'Working out what is missing.' : n ? 'About ' + size(n * mean * PER_S) + '.' : plan.album + plan.ep ? 'Tick at least one.' : 'There is nothing Cadence can get right now.')); put(f('yes'), n ? 'Get ' + songs(n) : 'Get them'); f('yes').disabled = !n || !!q.why;
  }
  function getThem() {
    const q = S.ask, types = [...(q.album && q.plan.album ? ['album', 'compilation'] : []), ...(q.ep && q.plan.ep ? ['ep', 'single'] : [])]; f('yes').disabled = true;
    post('/add/artist/queue', { artist_id: S.A.id, types, confirm: true }).then(({ status, j }) => { if (status !== 202) { if (S.ask === q) { q.why = j.error || 'It could not be put in line.'; prices(); } return; } S.ask = null; say(songs(j.tracks || 0) + (j.position ? ' in line, ' + j.position + ' ahead of them.' : ' coming in.'), ['Watch', () => { location.href = '/activity'; }]); mark(); setTimeout(refresh, 1500); }).catch(() => { q.why = LOST; prices(); });
  }
  const close = () => { if (!S.ask && !S.who && !S.pick) return false; const p = S.pick; S.ask = null; S.who = false; S.pick = null; words(); mark(); lay(); if (p) { const r = LI.find(e => e._o.k === p.k); (p.sent && !r ? root : r ? r.firstChild : f('go').hidden ? root : f('go')).focus({ preventScroll: true }); } return true; };

  // ---- choosing a copy: who has the song, or the songs, that are missing ----------------------------------------------
  // The copies come from Tidal and Soulseek through `cadence serve`, which keeps what it found; the chosen one fills in its
  // songs on the cover. Nothing is downloaded before "Get".
  const asked = new Map(), FRESH = 1800;                                    // release -> { wait, list, gone, why, off, at }
  const wants = () => { const a = S.al, p = S.pick; if (!a || !p) return []; if (p.k) return a.s.filter(s => s.k === p.k); const l = a.s.filter(s => !s.st); return l.length ? l : a.s.filter(s => s.st === 1); };
  const locked = r => r.rejections.some(q => /locked/.test(q));
  const wanted = s => !!S.pick && s.al === S.al && (S.pick.k ? s.k === S.pick.k : wants().includes(s));
  // the copies that have what is wanted: the most songs first, then the ones that can start now, the better ones and the faster ones
  function copies() {
    const c = S.al && asked.get(S.al.id), w = new Set(wants().map(s => s.k)); if (!c || !c.list) return [];
    return c.list.map(r => { const l = r.tracks.filter(t => w.has(t.id)); return { r, ids: l.map(t => t.id), n: l.length, size: l.every(t => t.size) ? l.reduce((n, t) => n + t.size, 0) : 0 }; }).filter(o => o.n && !o.r.lossy && !o.r.refused)
      .sort((p, q) => q.n - p.n || locked(p.r) - locked(q.r) || (p.r.queue > 0) - (q.r.queue > 0) || (q.r.source === 'soulseek') - (p.r.source === 'soulseek') || (q.r.bits || 0) - (p.r.bits || 0) || (q.r.speed || 0) - (p.r.speed || 0)).slice(0, 20);
  }
  const chosen = () => { const l = S.pick ? copies() : []; return l.find(o => o.r.id === S.pick.i) || l[0] || null; };
  let filled = new Set(); const fills = s => !!S.pick && filled.has(s);
  function pick(s) {
    if (S.busy) return; if (!reach) return say('Nothing new can come in until Cadence\'s download server is connected.');
    const a = S.al; S.pick = { k: s ? s.k : 0, i: 0 }; S.ask = null; S.who = false; S.open = S.song = S.note = null; root.scrollTop = 0; if (!asked.has(a.id) || Date.now() - asked.get(a.id).at > FRESH * 1000) ask(a); words(); mark(); lay(); f('copies').focus({ preventScroll: true });
  }
  async function ask(a, again) {
    const old = asked.get(a.id); if (old && old.wait) return; const c = { wait: true, list: null, why: '', off: '', at: Date.now() }, over = () => { if (S.pick && S.al && S.al.id === a.id) { choose(); mark(); lay(); } }; asked.set(a.id, c);
    const get = () => fetch('/add/copies/' + a.id).then(r => r.json().catch(() => ({})).then(j => ({ ok: r.ok, j }))), read = j => { c.list = j.results; c.none = !j.missing; c.at = Date.now() - (j.age || 0) * 1000; };
    try {
      const { ok, j } = await get(); if (!ok) throw j.error || 'Cadence could not look this album up.';
      if (!again && j.age !== null && j.age < FRESH && j.results.length || !j.missing) read(j);
      else {
        const r = await post('/add/copies/' + a.id + '/look', {}); if (!r.ok) throw r.j.error || 'The search stopped. Try again in a minute.';
        const n = await get(); if (!n.ok) throw n.j.error || LOST; read(n.j); c.at = Date.now(); const e = (r.j.errors || []).join(' '); c.off = [/soulseek/i.test(e) ? 'Soulseek' : '', /tidal/i.test(e) ? 'Tidal' : ''].filter(Boolean).join(' and ');
      }
    } catch (e) { c.why = typeof e === 'string' ? e : LOST; } c.wait = false; over();
  }
  const made = r => r.bits ? r.bits + '-bit' + (r.khz ? ', ' + r.khz + ' kHz' : '') : /HI_?RES/i.test(r.quality) ? 'Better than CD' : 'Lossless', waits = n => n === 1 ? '1 person' : n + ' people';
  function choose() {                                                       // the panel, from what is known by now
    const a = S.al, p = S.pick, box = f('copies'), [h, say1, ul, odd] = box.children, c = asked.get(a.id) || { wait: true }, w = wants(), n = w.length, l = copies(), o = chosen(), one = p.k || n === 1 ? w[0] : null, go = f('take'), them = n === 1 ? 'it' : 'them';
    if (!n || (p.k && w[0].st === 2)) { close(); return; } if (o) p.i = o.r.id; filled = new Set(o && !c.wait ? w.filter(s => o.ids.includes(s.k)) : []);
    put(h, one ? one.n : 'The ' + songs(n) + (w[0].st ? ' you have as lossy' : own(a) ? ' you miss' : ' of this ' + ({ ep: 'EP', single: 'single' }[a.type] || 'album')));
    const bad = c.list ? c.list.filter(r => r.lossy && (r.tracks.some(t => w.some(s => s.k === t.id)) || !r.tracks.length)).length : 0, far = c.list ? c.list.filter(r => !r.lossy && !r.refused && r.tracks.length).length : 0;
    put(say1, c.wait ? 'Asking Tidal and Soulseek who has ' + them + '. This can take a minute.' : c.why ? c.why : l.length ? (l.length === 1 ? 'One copy' : l.length + ' copies') + (one ? '' : '. The cover fills in with what each one has') + '.' : c.none ? 'Cadence has nothing left to get for this album.'
      : 'Nobody has ' + them + ' right now.' + (bad ? ' ' + (bad === 1 ? 'One copy turned up, but it is' : bad + ' copies turned up, but they are') + ' lossy.' : far && one ? ' ' + (far === 1 ? 'One copy' : far + ' copies') + ' of this album turned up without it.' : ''));
    const key = c.wait ? '' : l.map(q => q.r.id + ':' + q.n).join(); if (ul._key !== key || ul._at !== a.id + '/' + p.k) {
      ul._key = key; ul._at = a.id + '/' + p.k; ul.replaceChildren(...(c.wait ? [] : l).map(q => {
        const li = el('li'), b = el('button', '', 'button'), x = el('b'), y = el('span'), z = el('span'), r = q.r, deep = r.source === 'tidal'; put(x, made(r)); put(y, deep || !r.queue ? 'Ready now' : waits(r.queue) + ' ahead');
        put(z, [deep ? 'Tidal' + (r.label && r.label !== a.n ? ', ' + r.label : '') : 'Soulseek, ' + r.peer, one ? '' : q.n === n ? 'all ' + n : q.n + ' of ' + n, q.size ? size(q.size) : ''].filter(Boolean).join(', ')); if (r.folder) b.title = r.folder;
        b.append(x, y, z); b.onclick = () => { p.i = r.id; choose(); mark(); stir(); }; b._i = r.id; li.append(b); return li;
      }));
    }
    for (const li of ul.children) li.firstChild.setAttribute('aria-pressed', !!o && li.firstChild._i === o.r.id); ul.hidden = !ul.children.length;
    const r = o && o.r, t = c.wait || c.why ? '' : [c.off ? c.off + ' did not answer, so there may be more.' : '', r && locked(r) ? 'Some of these files are only shared with friends, so they may not come.' : ''].filter(Boolean).join(' '); put(odd, t); odd.hidden = !t;
    go.hidden = !o || !!c.wait || !!c.why; go.disabled = !!p.sent; put(go, p.sent ? 'One moment' : o && (one || o.n > 1) ? one ? 'Get this song' : 'Get ' + (o.n === n ? 'all ' : 'these ') + o.n : 'Get this one'); f('look').hidden = !!c.wait || !!c.none || !!p.sent;
  }
  function takeIt() {
    const a = S.al, p = S.pick, o = chosen(); if (!o || p.sent) return; const w = wants(), name = o.n === 1 ? w.find(s => o.ids.includes(s.k)).n : songs(o.n); p.sent = true; choose();
    post('/add/grab/' + o.r.id, { tracks: o.ids }).then(({ status, j }) => {
      if (status !== 202) { p.sent = false; if (S.pick !== p) return; choose(); const odd = f('copies').children[3]; put(odd, j.error || 'It could not be put in line.'); odd.hidden = false; lay(); return; }
      if (S.pick === p) close(); say(name + (j.position ? ': in line, ' + plural(j.position, 'download') + ' ahead.' : o.n === 1 ? ' is coming in.' : ' are coming in.'), ['Watch', () => { location.href = '/activity'; }]); setTimeout(refresh, 700); if (j.job_row) until(j.job_row, a.id, p.k, name, o.ids);
    }).catch(() => { p.sent = false; if (S.pick === p) { choose(); const odd = f('copies').children[3]; put(odd, LOST); odd.hidden = false; lay(); } });
  }
  async function until(row, id, k, name, ids) {                             // that download, to its end: say how it went if the album is still open
    for (let miss = 0; miss < 8;) {
      await wait(2500); let r, j; try { r = await fetch('/add/jobs/' + row); j = await r.json(); } catch (e) { miss++; continue; } if (r.status === 404) return; if (!r.ok) { miss++; continue; } miss = 0; if (j.state === 'queued' || j.state === 'running') continue;
      asked.delete(id); if (!S.A || !AL.some(a => a.id === id)) return; await refresh(true); const a = S.al; if (!a || a.id !== id || S.pick) return; const left = ids.filter(q => { const s = a.s.find(s => s.k === q); return s && s.st < 2; }).length;
      if (j.state === 'cancelled') return say('Cancelled.' + (left < ids.length ? ' What was already here stays.' : '')); if (!left) return say(name + (ids.length === 1 ? ' is' : ' are') + ' in your library.');
      return say((left < ids.length ? ids.length - left + ' of ' + songs(ids.length) + ' came in.' : name + ' did not come in.') + ' Another copy may work.', ['Pick another', () => pick(a.s.find(s => s.k === k) || 0)], 20000);
    }
  }
  // two artists with one name: what each of them released, and how much of it you already have
  function choices() {
    if (S.who) return close(); S.who = true; S.ask = null; words(); lay(); const [, p, ul] = f('who').children, id = S.A.id; ul.replaceChildren(); put(p, 'Asking Tidal about each of them.');
    post('/add/artist/candidates', { artist_id: id }).then(({ ok, j }) => {
      if (!S.who || S.A.id !== id) return; const l = j.candidates || []; if (!ok || !l.length) { put(p, j.error || 'Tidal knows nobody by this name.'); return; }
      put(p, 'Choose the one you listen to. Their albums appear here, and nothing is downloaded.' + (j.stopped ? ' Tidal stopped answering, so some are not listed.' : ''));
      ul.replaceChildren(...l.map(c => {
        const li = el('li'), w = el('div'), t = el('b'), s = el('span'), a = el('a'), b = el('button', 'btn ghost', 'button'); put(t, c.name + (c.id === j.recommendation ? ', probably this one' : ''));
        put(s, (c.releases ? plural(c.releases, 'release') + (c.first_year ? ', ' + (c.first_year === c.last_year ? c.first_year : c.first_year + ' to ' + c.last_year) : '') : 'No releases') + '. ' + (c.matched ? 'You own ' + (c.matched === 1 ? c.titles[0] : c.matched + ' of these') + '.' : c.titles.length ? 'Such as ' + c.titles.slice(0, 2).join(' and ') + '.' : ''));
        put(a, 'See them on Tidal'); a.href = 'https://tidal.com/artist/' + c.id; a.target = '_blank'; a.rel = 'noopener noreferrer'; put(b, 'This one'); if (c.taken_by) { b.disabled = true; b.title = 'Already in your library as ' + c.taken_by; } b.onclick = () => pin(c.id); w.append(t, s, a); li.append(w, b); return li;
      }));
    }).catch(() => put(p, LOST));
  }
  async function pin(tidal) {
    S.who = false; const id = S.A.id; busy('Reading their albums from Tidal.');
    try {
      const r = await post('/add/artist/start', { tidal_id: tidal, artist_id: id }); if (r.status !== 202) { S.busy = ''; return say(r.j.error || 'That did not work. Nothing was changed.'); }
      for (let i = 0; i < 400; i++) { await wait(i < 5 ? 1000 : 2500); const { ok, j } = await fetch('/add/artist/job/' + r.j.job).then(x => x.json().then(k => ({ ok: x.ok, j: k }))); if (!ok) break; if (!S.A || S.A.id !== id) return; if (j.state === 'done') break; if (j.state === 'failed' || j.state === 'paused') { S.busy = ''; await refresh(true); return say(j.state === 'paused' ? 'Tidal asked for a pause. The albums follow on the next check.' : 'Tidal did not answer. Try again in a minute.'); } if (i === 20) busy('Still reading. A long career takes a few minutes.'); }
    } catch (e) { S.busy = ''; return say(LOST); }
    S.busy = ''; await refresh(true); if (AL.length) say('Found ' + plural(AL.length, 'release') + '.'); else say('Tidal lists no albums for them.');
  }
  function onTheDay(a) {
    const on = !a.wait; a.wait = on; words(); post('/new/' + a.id + '/wait', { on }).then(({ ok, j }) => { if (ok) return refresh(true); a.wait = !on; say(j.error || LOST); }).catch(() => { a.wait = !on; say(LOST); });
  }
  function lookAgain() { const a = S.al; busy('Asking Tidal.'); post('/add/tracks/' + a.id, {}).then(async ({ ok, j }) => { S.busy = ''; if (!ok) return say(j.error || 'Tidal did not answer. Try again in a minute.'); if (j.tracks) await refresh(true); say(j.tracks ? 'Found ' + songs(j.tracks) + '.' : 'Still nothing. Cadence looks again by itself on its next check.'); }).catch(() => { S.busy = ''; say(LOST); }); }
  function follow() { const A = S.A, to = !A.followed; A.followed = to; words(); post('/artist/' + A.id + '/follow', { on: to }).then(({ ok }) => { if (!ok) throw 0; say(to ? 'New releases by them show up on Home.' : 'Their new releases no longer show up on Home.', null, 4000); }).catch(() => { A.followed = !to; say(LOST); }); }
  function copyMissing() { fetch('/api/missing?ids=' + S.A.id).then(r => r.ok ? r.json() : Promise.reject()).then(j => navigator.clipboard.writeText(j.text || '')).then(() => say('Copied.', null, 3000)).catch(() => say('Could not copy. Save it as a CSV instead.')); }

  // ---- getting around -----------------------------------------------------------------------------------------------
  // The address always says what is open. Artist to album adds a step to the browser's history; from album to album does
  // not, so the way back is always up: album, artist, Library
  const step = (url, how, up) => { try { history[how + 'State']({ up }, '', url); } catch (e) {} };
  function show(a, moving) {
    const top = root.scrollTop; S.al = a; S.song = S.open = null; S.ask = S.pick = null; S.who = false; if (a) S.over = a; words(); rows(); if (a) look(); lay();
    const to = !a && PH ? S.top || 0 : 0; root.scrollTop = to; if (moving) for (const p of P.values()) if (p.r) p.r[1] += root.scrollTop - top; born = still ? 1 : 0; OY = -1; stir();
  }
  function open(a) { if (!a || a === S.al) return; if (!S.al) S.top = root.scrollTop; const st = history.state || {}; if (S.al) step('/album/' + a.id, 'replace', st.up); else step('/album/' + a.id, 'push', 'artist'); show(a, true); }
  function up() {
    const st = history.state || {}; if (S.al) { if (st.up === 'artist') history.back(); else { step('/artist/' + S.A.id, 'replace', st.up); show(null, true); } return; }
    if (st.up === 'wall') history.back(); else location.href = '/library#a' + S.A.id;
  }
  function follow1() {                                                      // the browser's own Back and Forward
    const u = /^\/(artist|album)\/(\d+)$/.exec(location.pathname); if (!u) { if (wall) { want++; if (on && !leaving) leave(); } else location.reload(); return; }
    const id = +u[2]; if (on && !leaving && S.A) { if (u[1] === 'artist' && id === S.A.id) { if (S.al) show(null, true); return; } const a = u[1] === 'album' && AL.find(r => r.id === id); if (a) { if (a !== S.al) show(a, true); return; } }
    if (!wall) { location.reload(); return; } if (u[1] === 'artist') start(id, 0); else location.reload();
  }
  addEventListener('popstate', follow1);

  // where the releases are inside a tile of the wall: all of them folded up in it
  function within(q) { if (!q) return null; const b = root.getBoundingClientRect(), z = zoom(), x = (q.left - b.left) / z, y = (q.top - b.top) / z + root.scrollTop, w = q.width / z, h = q.height / z, T = AL.reduce((n, a) => n + weight(a), 0) || 1, at = new Map(); let k = 0; for (const a of PH ? AL.slice().reverse() : AL) { const s = weight(a) / T; at.set(a, PH ? [x, y + k * h, w, s * h] : [x + k * w, y, s * w, h]); k += s; } return at; }
  // open an artist (and an album of theirs), out of their tile on the wall when there is one
  let want = 0;
  function start(id, album) {
    const known = kept.get(id), me = ++want, go = d => {
      if (me !== want) return; const from = window.Fold.from ? window.Fold.from(id) : null;
      if (!d) { location.href = '/library'; return; } S.A = null; take(d); P.forEach(p => { delete p.r; }); on = true; leaving = 0; root.hidden = false; PH = phone.matches; document.body.classList.add('folding'); root.classList.remove('leaving'); root.scrollTop = 0; S.top = 0; S.al = null; S.over = null; OY = -1;
      const a = album && AL.find(r => r.id === album); if (album && !a) { location.href = '/album/' + album + '?view=list'; return; } S.al = a || null; S.over = a || null; words(); rows(); if (a) look(); if (a && !known) { const g = new URLSearchParams(location.search).get('get'); if (g) { step('/album/' + a.id, 'replace', (history.state || {}).up); const s = a.s.find(s => s.k === +g); if (s ? s.st < 2 : g === 'all' && a.s.some(s => s.st < 2)) setTimeout(() => pick(s || 0), 0); } } const q = !still && from && within(from); if (q) for (const [r, t] of q) { const p = P.get(r); p.r = t; p.v = [0, 0, 0, 0]; p.q = 0; }
      born = still ? 1 : 0; fresh = !!q; lay(); root.focus({ preventScroll: true }); if (d.jobs.length) polling = setTimeout(refresh, 6000);
    };
    if (known && (!album || known.releases.some(r => r.id === album))) { go(known); refresh(true); return Promise.resolve(); }
    return load(id, album).then(go);
  }
  function shut() { want++; clearTimeout(polling); on = false; leaving = 0; root.hidden = true; root.classList.remove('leaving'); document.body.classList.remove('folding'); document.title = 'Library · Cadence'; }
  function leave() {                                                        // back to the wall: everything folds up into the tile
    clearTimeout(polling); const id = S.A.id; S.ask = S.pick = null; S.who = false; S.note = null; document.body.classList.remove('folding'); const from = window.Fold.host ? window.Fold.host(id, S.A) : null, q = !still && within(from); document.title = 'Library · Cadence';
    if (!q) { on = false; root.hidden = true; if (window.Fold.left) window.Fold.left(); return; } for (const [a, t] of q) { const p = P.get(a); p.t = t; p.q = Math.min(p.q, .4); } leaving = .34; root.classList.add('leaving'); stir();
  }

  // ---- drawing ------------------------------------------------------------------------------------------------------
  const now = () => performance.now(), KEEP = 260;
  // the cover of a release, whole, rough or as a ghost; the stand-in dissolves into the real one when it arrives
  function pic(a, kind) {
    const tex = Look.cover(a.id, a.id); if (a.tex !== tex) { a.was = still ? null : a.tex; a.tex = tex; a.at = now(); a.mix = []; } if (!a.was) return Look.print(tex, kind);
    const k = (now() - a.at) / KEEP; if (k >= 1) { a.was = null; a.mix = null; return Look.print(tex, kind); } stir();
    let c = a.mix[kind]; if (!c) { c = a.mix[kind] = document.createElement('canvas'); c.width = c.height = N; } const x = c.getContext('2d'); x.globalAlpha = 1; x.drawImage(Look.print(a.was, kind), 0, 0); x.globalAlpha = k; x.drawImage(Look.print(tex, kind), 0, 0); return c;
  }
  // folded paper: the narrower it is, the more of the cover is tucked into the pleats
  const win = (w, h) => { const r = w / h; return r < 1 ? [N * Math.pow(r, G.fold), N] : [N, N * Math.pow(1 / r, G.fold)]; };
  const edge = (x, X, Y, w, h) => { if (w < 4 || h < 4) return; x.fillStyle = 'rgba(168,194,212,.34)'; x.fillRect(X, Y, w, 1); x.fillRect(X, Y + h - 1, w, 1); x.fillRect(X, Y, 1, h); x.fillRect(X + w - 1, Y, 1, h); };
  function slice(x, a, r, alpha, dim) {
    const X = Math.round(r[0]), Y = Math.round(r[1]), w = Math.round(r[0] + r[2]) - X, h = Math.max(2, Math.round(r[1] + r[3]) - Y); if (w < 1) return;
    const [cw, ch] = win(w, h), sx = N / 2 - cw / 2, sy = N / 2 - ch / 2, n = a.s.length, deep = clamp(1 - w / Math.max(1, PH ? 200 : FH || 500) * .95, 0, 1), u = cw / w; x.globalAlpha = alpha; x.imageSmoothingEnabled = h < 70;
    if (!n) { x.drawImage(pic(a, 2), sx, sy, cw, ch, X, Y, w, h); edge(x, X, Y, w, h); }
    for (let i = 0; i < n;) {                                               // songs in the same state are cut in one go
      const s = a.s[i]; let j = i + 1; while (j < n && a.s[j].st === s.st && a.s[j].v === s.v && (s.v === 0 || s.v === 1)) j++; const l = Math.round(w * i / n), q = Math.round(w * j / n) - l;
      if (q > 0) { if (s.v < 1) x.drawImage(pic(a, 2), sx + l * u, sy, q * u, ch, X + l, Y, q, h); if (s.v > 0) { const t = Math.round(h * s.v); if (t > 0) x.drawImage(pic(a, s.st === 1 ? 1 : 0), sx + l * u, sy + ch * (1 - t / h), q * u, ch * t / h, X + l, Y + h - t, q, t); } } i = j;
    }
    const sw = w / n; if (n && sw > 2.4) for (let i = 0; i < n; i++) { const l = Math.round(sw * i), e = Math.round(sw * (i + 1)); x.fillStyle = i & 1 ? `rgba(4,7,14,${.34 * deep})` : `rgba(255,255,255,${.07 * deep})`; x.fillRect(X + l, Y, e - l, h); if (i && sw > 6) { x.fillStyle = `rgba(4,7,14,${.2 + .3 * (1 - deep)})`; x.fillRect(X + l, Y, 1, h); } }
    for (let i = 0; i < n;) { let j = i; while (j < n && a.s[j].v < .5) j++; if (j > i) { const l = Math.round(sw * i); edge(x, X + l, Y, Math.round(sw * j) - l, h); } i = j + 1; }
    if (dim) { x.fillStyle = `rgba(6,11,18,${dim})`; x.fillRect(X, Y, w, h); } x.globalAlpha = 1; x.imageSmoothingEnabled = false;
  }
  function whole(x, a, r, alpha) {                                          // the open album: a strip per song
    const X = Math.round(r[0]), w = Math.round(r[2]), k = r[3] / TH, [cw, ch] = win(r[2], TH), sx = N / 2 - cw / 2; x.globalAlpha = alpha; x.fillStyle = '#070C14'; x.fillRect(X, r[1], r[2], r[3]);
    if (!a.s.length) { x.drawImage(pic(a, 2), sx, N / 2 - ch / 2, cw, ch, X, r[1], r[2], r[3]); edge(x, X, Math.round(r[1]), w, Math.round(r[3])); } const B = ROW.reduce((q, o) => q + o.b, 0); let base = 0;
    a.s.forEach((s, i) => {
      const o = ROW[i]; if (!o) return; const y = Math.round(r[1] + (s.y ?? o.y) * k), h = Math.round(r[1] + ((s.y ?? o.y) + (s.h ?? o.h)) * k) - y - 2, ox = Math.round((s.o || 0) * G.pull), mid = (base + o.b / 2) / B * N, H = Math.min(N, (s.h ?? o.h) / B * N), t = clamp(mid - H / 2, 0, N - H); base += o.b; if (h < 1) return;
      if (s.v < 1) { x.drawImage(pic(a, 2), sx, t, cw, H, X + ox, y, w, h); edge(x, X + ox, y, w, h); } if (s.v > 0) { const q = Math.round(w * s.v); if (q > 0) x.drawImage(pic(a, s.st === 1 && !fills(s) ? 1 : 0), sx, t, cw * q / w, H, X + ox, y, q, h); if (s.v < 1) { x.fillStyle = '#fff'; x.fillRect(X + ox + q - 2, y, 3, h); } }
      if (sweep >= 0 && wanted(s)) { const l = Math.max(0, w * (sweep * 1.3 - .3)), q = Math.min(w, w * sweep * 1.3) - l; if (q > 1) { x.drawImage(pic(a, 0), sx + cw * l / w, t, cw * q / w, H, X + ox + l, y, q, h); x.fillStyle = '#fff'; x.fillRect(Math.round(X + ox + l + q) - 2, y, 2, h); } }
    }); x.globalAlpha = 1;
  }
  const stir = () => { wake = 1; again(); }; let sweep = -1;                // while Cadence asks around, a glimpse of the song passes over its strip
  function spring(dt) {
    let mv = 0; const w = G.k * (leaving ? 1.35 : 1), n = Math.max(1, Math.ceil(dt / .009)), h = dt / n;
    for (const [a, p] of P) {
      if (!p.r) continue; for (let i = 0; i < 4; i++) { if (Math.abs(p.t[i] - p.r[i]) < .05 && Math.abs(p.v[i]) < .5) { p.r[i] = p.t[i]; p.v[i] = 0; continue; } mv = 1; for (let z = 0; z < n; z++) { p.v[i] += ((p.t[i] - p.r[i]) * w * w - 2 * w * p.v[i]) * h; p.r[i] += p.v[i] * h; } }
      const me = a === S.al && !leaving, near = me && Math.abs(p.r[2] - p.t[2]) < p.t[2] * .3 ? 1 : 0; if (p.q !== near) { p.q += (near - p.q) * (1 - Math.exp(-dt * (me ? 9 : 16))); if (Math.abs(near - p.q) < .01) p.q = near; mv = 1; }
    }
    if (S.al) S.al.s.forEach((s, i) => { const o = ROW[i]; if (!o) return; if (s.y === undefined || still) { s.y = o.y; s.h = o.h; } const e = 1 - Math.exp(-dt * 14); for (const [k, t] of [['y', o.y], ['h', o.h], ['o', S.song === s || S.open === s || fills(s) ? 1 : 0]]) { const c = s[k] || 0; if (Math.abs(t - c) > (k === 'o' ? .004 : .2)) { s[k] = still ? t : c + (t - c) * e; mv = 1; } else s[k] = t; } });
    for (const a of AL) for (const s of a.s) { const t = s.st || fills(s) ? 1 : 0; if (s.v !== t) { s.v = still || Math.abs(t - s.v) < .01 ? t : s.v + (t - s.v) * (1 - Math.exp(-dt * 7)); mv = 1; } }
    if (born < 1) { born = Math.min(1, born + dt * 2.6); mv = 1; }
    const c = !still && S.pick && S.al && asked.get(S.al.id); if (c && c.wait) { sweep = Math.max(0, sweep) + dt / 1.7; if (sweep > 1) sweep = 0; mv = 1; } else if (sweep >= 0) { sweep = -1; mv = 1; } return mv;
  }
  const F = (b, z) => (b ? '700 ' : '') + z + 'px "Atkinson Hyperlegible", sans-serif', cuts = new Map(), wraps = new Map();
  const cut = (x, s, w) => { if (x.measureText(s).width <= w) return s; const k = x.font + w + s; if (cuts.has(k)) return cuts.get(k); let r = s; while (r && x.measureText(r + '…').width > w) r = r.slice(0, -1); r = r.trimEnd() + '…'; if (cuts.size > 900) cuts.clear(); cuts.set(k, r); return r; };
  const wrap = (x, s, w, n) => { const k = x.font + w + '|' + n + s; if (wraps.has(k)) return wraps.get(k); const o = []; let l = ''; for (const q of s.split(' ')) { if (l && x.measureText(l + ' ' + q).width > w) { o.push(l); l = q; } else l = l ? l + ' ' + q : q; } o.push(l); const r = o.length > n ? [...o.slice(0, n - 1), cut(x, o.slice(n - 1).join(' ') + ' ', w)] : o.map(t => cut(x, t, w)); if (wraps.size > 900) wraps.clear(); wraps.set(k, r); return r; };
  const text = (x, s, X, Y, c) => { x.lineWidth = 5; x.lineJoin = 'round'; x.strokeStyle = 'rgba(5,9,14,.8)'; x.strokeText(s, X, Y); x.fillStyle = c || '#fff'; x.fillText(s, X, Y); };
  function draw() {
    size0(); const top = root.scrollTop, h = cv._h, far = clamp(Math.round(top - (h - VH) / 2), 0, CH - h); if (OY < 0 || top < OY || top + VH > OY + h || Math.abs(far - OY) > VH * .3) { OY = far; cv.style.top = OY + 'px'; }
    const x = cv.getContext('2d'), z = cv._z; x.setTransform(z, 0, 0, z, 0, 0); x.clearRect(0, 0, W, h); x.translate(0, -OY); x.textBaseline = 'alphabetic'; x.imageSmoothingEnabled = false; const A = S.al, lo = OY - 4, hi = OY + h + 4;
    const l = AL.filter(a => a !== A && !(P.get(a).q > 0)); for (const a of AL) if (a !== A && P.get(a).q > 0) l.push(a);
    if (A && !leaving) { const q = P.get(A).m; slice(x, A, q, born * born, 0); x.globalAlpha = born; x.fillStyle = '#fff'; x.fillRect(Math.round(q[0]) - 2, q[1] - 5, Math.max(6, Math.round(q[2]) + 4), 3); x.fillRect(Math.round(q[0]) - 2, q[1] + q[3] + 2, Math.max(6, Math.round(q[2]) + 4), 3); x.globalAlpha = 1; }
    for (const a of l) { const r = P.get(a).r; if (r[1] > hi || r[1] + r[3] < lo) continue; const p = P.get(a); slice(x, a, r, 1, leaving ? 0 : !shown(a) && !A ? .55 : A && S.over !== a ? .12 : 0); if (p.q > 0) x.globalAlpha = 1; }
    if (A) { const p = P.get(A); if (p.q < 1) slice(x, A, p.r, 1, 0); if (p.q > 0) whole(x, A, p.r, p.q); }
    if (leaving) return; if (!A && !PH) labels(x);
    if (A && S.over && S.over !== A) { const a = S.over, q = P.get(a).m; x.font = F(1, 16); const s = cut(x, a.n + (a.date ? ', ' + year(a) : ''), IN), w = x.measureText(s).width; text(x, s, clamp(q[0] + q[2] / 2 - w / 2, MX, W - MX - w), q[1] + q[3] + 22); }
  }
  // the year and the name under every slice that has room, everything about the open one
  function labels(x) {
    const y = Y0 + FH, R = W - MX; let end = -99; AL.forEach((a, i) => {
      if (!shown(a)) return; const p = P.get(a), o = a === S.over, X = Math.round(p.r[0]) + 1, w = Math.round(p.t[2]), n = a.s.length; x.globalAlpha = clamp(1 - Math.abs(p.r[2] - p.t[2]) / 60, 0, 1) * born;
      if (o) {
        const h = own(a), at = s => Math.min(X, R - x.measureText(s).width); x.font = F(1, 20); const ls = wrap(x, a.n, Math.max(w, 390) - 8, 2), X2 = Math.min(X, R - Math.max(...ls.map(q => x.measureText(q).width))); ls.forEach((q, k) => text(x, q, X2, y + 26 + k * 24));
        x.font = F(0, 16); const s = [KIND[a.type] || 'Release', year(a), a.editions > 1 ? a.editions + ' editions' : ''].filter(Boolean).join(', ') + '. ' + (soon(a) ? 'Out on ' + day(a.date) + '.' : !n ? 'No track list yet.' : tally(n, h, low(a), n === 1 ? 'Not yours yet' : songs(n) + ', none yours yet')); text(x, s, at(s), y + 26 + ls.length * 24, '#D5DEE2');
        x.font = F(0, 15); const t = n ? "Each fold is a song, faint if you don't have it." : 'Faint, because it has no songs yet.'; text(x, t, at(t), y + 48 + ls.length * 24, '#AEBCC6'); end = X + Math.max(w, 300);
      } else if (X >= end && X < R - 38 && (w >= 39 || !AL.slice(i + 1).some(b => shown(b) && (b === S.over || P.get(b).t[2] >= 39) && P.get(b).t[0] < p.t[0] + 42))) {
        x.font = F(0, 15); if (a.date) text(x, year(a), X, y + 24, '#C3D0D8'); end = X + 42; if (w >= 58) wrap(x, a.n, w - 4, 3).forEach((q, k) => text(x, q, X, y + 44 + k * 18, '#EAF1F4'));
      }
    }); x.globalAlpha = 1;
  }
  function place() {
    const A = S.al, p = A && P.get(A); LI.forEach((e, i) => {
      const o = e._o, q = A ? null : P.get(o), y = A ? p.t[1] + (o.y ?? ROW[i].y) : PH ? q.r[1] : q.t[1], h = A ? o.h ?? ROW[i].h : PH ? q.r[3] : q.t[3], X = A || PH ? 0 : q.t[0], w = A || PH ? 0 : Math.max(2, q.t[2]);
      if (e._y !== y || e._x !== X) { e._y = y; e._x = X; e.style.transform = `translate(${X}px,${y}px)`; } if (e._h !== h) { e._h = h; e.style.height = h + 'px'; } if (e._w !== w) { e._w = w; e.style.width = w ? w + 'px' : ''; }
      const k = A ? p.q < 1 ? clamp(p.q * 1.6 - i * .03, 0, 1) : 1 : h < 30 && PH ? 0 : born; if (e._k !== k) { e._k = k; e.style.opacity = k; }
    });
  }
  let lastTop = -1, fresh = false, again = () => {}, air = null, glow = .62;
  function tick(t, dt, sky) {
    if (on && S.A) { const a = S.al || S.over || newest(AL); if (a) lit = Look.cover(a.id, a.id).sky; }
    if (sky && air) air.paint(t, dt, lit || [[6, 16, 24], [12, 40, 52], [24, 84, 98], [60, 150, 150], [190, 235, 222]], glow);
    if (!on || !S.A || !G) return; if (leaving) { leaving -= dt; if (leaving <= 0) { leaving = 0; on = false; root.hidden = true; root.classList.remove('leaving'); if (window.Fold.left) window.Fold.left(); return; } cv.style.opacity = clamp(leaving / .12, 0, 1); } else if (cv.style.opacity !== '') cv.style.opacity = '';
    const mv = spring(dt); if (fresh) { head.style.opacity = born < 1 ? born * born : ''; fresh = born < 1; }
    if (mv || wake || root.scrollTop !== lastTop) { wake = mv; lastTop = root.scrollTop; draw(); if (!leaving) place(); }
  }

  // ---- pointer and keys ---------------------------------------------------------------------------------------------
  const at = e => { const b = hit.getBoundingClientRect(), z = zoom(); return [(e.clientX - b.left) / z, (e.clientY - b.top) / z]; };
  function under(X, Y) {                                                    // the nearest slice, by where it belongs and not by where it is on its way
    let best = null, near = 9; const py = S.al ? PH ? 6 : 10 : 6; for (const a of AL) { const p = P.get(a), r = S.al ? p.m : p.t; if (Y < r[1] - py || Y > r[1] + r[3] + (S.al ? py : PH ? 0 : 90) || (!S.al && !shown(a))) continue; const d = X < r[0] ? r[0] - X : X > r[0] + r[2] ? X - r[0] - r[2] : 0; if (d < near) { near = d; best = a; } } return best;
  }
  function point(a) { if (!a || S.over === a) return; S.over = a; if (!S.al) { lay(); if (!PH) mark(); } stir(); }
  let scrub = false;
  hit.addEventListener('pointermove', e => { if (e.pointerType === 'touch' && !scrub) return; const a = under(...at(e)); if (S.al) point(a || S.al); else if (a && !PH) point(a); hit.style.cursor = a ? 'pointer' : ''; });
  hit.addEventListener('pointerdown', e => { if (S.al && PH) { const a = under(...at(e)); if (a) { scrub = true; point(a); } } }); addEventListener('pointerup', () => { scrub = false; }); addEventListener('pointercancel', () => { scrub = false; });
  hit.addEventListener('pointerleave', () => { if (S.al) point(S.al); }); hit.addEventListener('click', e => { const a = under(...at(e)); if (a) open(a); else close(); });
  document.addEventListener('keydown', e => {
    if (!on || leaving || !S.A || document.querySelector('dialog[open]') || e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.key === 'Escape') { if (document.querySelector('details[open], #findbar')) return; e.preventDefault(); if (close()) return; if (S.open) { S.open = null; mark(); lay(); } else up(); return; }
    if (document.querySelector('details[open]')) return; const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key], button = e.target.closest('button, a, summary');
    if (d && AL.length) { e.preventDefault(); if (S.al) { open(AL[clamp(S.al.i + d, 0, AL.length - 1)]); return; } const l = AL.filter(shown); if (!l.length || PH) return; point(l[clamp(l.indexOf(S.over) + d, 0, l.length - 1)]); const r = LI.find(q => q._o === S.over); if (r && (!button || L.contains(button))) r.firstChild.focus({ preventScroll: true }); }
    else if (e.key === 'Enter' && !button && !S.al && S.over && !PH) { e.preventDefault(); open(S.over); }
    else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && LI.length && (S.al || PH)) { e.preventDefault(); const i = LI.findIndex(l => l.contains(e.target)); LI[clamp(i + (e.key === 'ArrowDown' ? 1 : -1), 0, LI.length - 1)].firstChild.focus(); }
  });
  L.addEventListener('focusin', e => { const l = e.target.closest('li'); if (l && S.al && e.target.matches(':focus-visible')) { S.song = l._o; mark(); } });
  f('back').onclick = up; f('follow').onclick = follow; f('which').onclick = choices; f('no').onclick = close; f('leave').onclick = close; f('take').onclick = takeIt; f('look').onclick = () => { ask(S.al, true); choose(); lay(); }; m('hand').onclick = () => pick(0); f('yes').onclick = getThem; m('copy').onclick = copyMissing; f('undo').onclick = () => { const a = S.note && S.note.act; if (a) { S.note = null; words(); a[1](); } };
  f('go').onclick = e => { const a = S.al; if (a && soon(a) && !e.ctrlKey && !e.metaKey) { e.preventDefault(); onTheDay(a); return; } if (a && own(a) && a.s.length && reach && !e.ctrlKey && !e.metaKey) { e.preventDefault(); const l = a.s.filter(s => !s.st); pick(l.length === 1 ? l[0] : 0); return; } if (a || !reach || e.ctrlKey || e.metaKey) return; e.preventDefault(); askWhat(); };
  m('delete').onclick = () => { const a = S.al; if (detail && detail.ids.length) trash(detail.ids, a.n); };
  for (const b of f('ask').querySelectorAll('[data-kind]')) b.onchange = () => { S.ask[b.dataset.kind] = b.checked; prices(); mark(); lay(); };
  for (const b of f('show').children) b.onclick = () => { S.show = b.dataset.show; S.over = null; root.scrollTop = 0; words(); lay(); mark(); };
  root.addEventListener('scroll', () => { if (still) stir(); }, { passive: true });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && on && S.A) refresh(true); });
  let sized = 0, wide = phone.matches; new ResizeObserver(() => { cancelAnimationFrame(sized); sized = requestAnimationFrame(() => { if (air) air.size(); if (!on || !S.A || leaving) return; if (phone.matches !== wide) { wide = phone.matches; PH = wide; P.forEach(p => { delete p.r; }); words(); rows(); } lay(); }); }).observe(root);
  Look.onCover(stir); for (const s of ['700 20px', '16px']) document.fonts.load(s + ' "Atkinson Hyperlegible"').then(() => { cuts.clear(); wraps.clear(); lay(); }).catch(() => {}); document.fonts.ready.then(lay);

  // the wall's side of it: `from(id)` is where that artist's tile is as they open, `host(id)` brings the wall back and says where
  // the tile is now, `left()` follows when everything is folded up, `changed(artist)` hears of new counts, `again()` draws once
  window.Fold = { get on() { return on && !leaving; }, get lit() { return lit; }, tick, load, kept, open: (id, album) => { step(album ? '/album/' + album : '/artist/' + id, 'push', 'wall'); return start(id, album); }, shut, refresh: () => refresh(true), from: null, host: null, left: null, changed: null, again: null };
  if (root.dataset.artist) {
    on = true; air = new Look.Sky(document.querySelector('.sky'), Look.drift, 110); start(+root.dataset.artist, +root.dataset.album || 0).catch(() => { put(f('a'), 'Cadence could not read this artist. Reload the page to try again.'); }); again = Look.run(tick);
  } else again = () => { if (window.Fold.again) window.Fold.again(); };
})();
