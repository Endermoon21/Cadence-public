// The small pages: Held as lossy, the Trash's sky (its covers: trash.js), Diagnostics, and the three that say something is not there (not found, out of reach, could
// not be drawn). A calm sky behind them, covers printed in squares (the fewer, the lower the quality), and a sound wave that
// shows what is wrong: a fish-shaped hole, a flat line, or a groove that jumps.
(function () {
  if (!window.Look) return;
  const { still, clamp } = Look, $ = (s, r) => (r || document).querySelector(s), $$ = (s, r) => [...(r || document).querySelectorAll(s)];
  const CALM = [[5, 12, 18], [9, 30, 39], [17, 62, 74], [34, 104, 112], [70, 150, 150]], WORRY = [[14, 10, 8], [38, 25, 13], [82, 54, 24], [140, 96, 40], [190, 140, 70]];
  let to = CALM, again = () => {};
  window.Plain = { tint: tex => { to = tex ? tex.sky : CALM; again(); } };                 // the sky in the colours of a cover (trash.js)

  // ---- Held as lossy ---------------------------------------------------------------------------------------------------
  const pics = $$('canvas[data-cover]'), near = new Set(); let over = null;
  const tex = c => Look.cover(+c.dataset.cover, +c.dataset.seed);
  function paint(c) { const t = tex(c); if (c.tex === t) return; c.tex = t; c.getContext('2d').drawImage(Look.print(t, +c.dataset.blocks), 0, 0); if (c === over) to = t.sky; }
  if (pics.length) {
    const eye = new IntersectionObserver(l => { for (const e of l) { if (e.isIntersecting) { near.add(e.target); paint(e.target); } else near.delete(e.target); } again(); }, { rootMargin: '300px' });
    pics.forEach(c => eye.observe(c));
    Look.onCover(id => { for (const c of near) if (!id || +c.dataset.cover === id) paint(c); });
    const list = pics[0].closest('ul'), look = e => { const li = e.target.closest('li'); if (!li) return; over = $('canvas', li); to = tex(over).sky; again(); };
    list.addEventListener('pointerover', look); list.addEventListener('focusin', look);
    const order = $('[data-order]'), rows = [...list.children], num = (k, dir) => (a, b) => (a.dataset[k] - b.dataset[k]) * dir || a.dataset.low - b.dataset.low;
    const by = { low: num('low', 1), many: num('many', -1), az: (a, b) => a.dataset.az.localeCompare(b.dataset.az, 'en', { sensitivity: 'base' }) };
    if (order) order.addEventListener('click', e => {
      const b = e.target.closest('[data-by]'); if (!b) return;
      for (const o of $$('[data-by]', order)) o.setAttribute('aria-pressed', o === b);
      list.append(...rows.sort(by[b.dataset.by]));
    });
  }

  // ---- Diagnostics: Soulseek answers when it can ------------------------------------------------------------------------
  const lamp = $('[data-lamp="slskd"]'), sum = $('[data-diag-sum]');
  if (sum && +sum.dataset.bad) to = WORRY;
  if (lamp) fetch('/api/slskd', { cache: 'no-store' }).then(r => r.json()).catch(() => ({})).then(d => {
    const state = d.lamp || 'warn', words = d.words || 'Unknown';
    lamp.dataset.state = state; $('dd', lamp).textContent = words;
    if (state === 'warn' && sum) { const n = +sum.dataset.bad + 1; sum.dataset.bad = n; sum.textContent = n + (n === 1 ? ' thing needs a look.' : ' things need a look.'); to = WORRY; again(); }
  });

  // ---- the wave with something wrong --------------------------------------------------------------------------------------
  const hush = $('canvas[data-hush]'), kind = hush && hush.dataset.hush, Q = 4;                      // everything on a grid of 4 pixels
  const FISH = ['..............####..........', '##..........########........', '###.......############......', '.####...################....', '..####.###################..', '...#######################..',
    '..####.###################..', '.####...################....', '###.......############......', '##..........########........', '..............####..........'];
  let blip = -1, rise = 0, up = false;
  const wave = (i, n) => (.3 + .7 * Math.sin(Math.PI * clamp(i / n, 0, 1))) * (.34 + .3 * Math.abs(Math.sin(i * .9)) + .22 * Math.abs(Math.sin(i * .37 + 1)) + .14 * Math.abs(Math.sin(i * 2.3)));
  function groove(t, dt) {
    const x = Look.sharp(hush), W = Math.floor(hush.clientWidth / Q), H = Math.floor(hush.clientHeight / Q), n = Math.floor(W / 3), mid = H >> 1, x0 = (W - n * 3 + 1) >> 1;
    const big = W > 130 ? 1 : 0, fx = (W - (FISH[0].length << big)) >> 1, fy = mid - ((FISH.length << big) >> 1), jump = still || Math.floor(t * 1.4) % 3 ? 4 : 7;
    rise = clamp(rise + (up ? dt * 1.8 : 0), 0, 1); if (blip >= 0) { blip += dt * n * .8; if (blip > n + 8) blip = -1; }
    x.fillStyle = '#CFE9E4';
    for (let i = 0; i < n; i++) {
      const live = kind === 'flat' ? Math.max(rise, blip >= 0 ? .55 * Math.exp(-((i - blip) ** 2) / 9) : 0) : 1, breath = still || (kind === 'flat' && !up) ? 1 : 1 + .07 * Math.sin(t * 1.6 + i * .5);
      const h = Math.max(1, Math.round(wave(i, n) * live * breath * (mid - 8))), off = kind === 'skip' && i > n * .42 && i < n * .58, px = x0 + i * 3;
      x.globalAlpha = off ? 1 : .82;
      if (kind !== 'gone') { x.fillRect(px * Q, (mid - h - (off ? jump : 0)) * Q, 2 * Q, h * 2 * Q); continue; }
      for (let c = 0; c < 2; c++) for (let y = mid - h; y < mid + h; y++) { const r = FISH[(y - fy) >> big]; if (!r || r[(px + c - fx) >> big] !== '#') x.fillRect((px + c) * Q, y * Q, Q, Q); }
    }
    x.globalAlpha = 1;
  }
  if (kind === 'flat') {
    const say = $('[data-hush-say]'), btn = $('[data-hush-try]'); let busy = false;
    const back = () => { up = true; say.textContent = 'There it is.'; again(); setTimeout(() => { if (location.pathname === '/offline') location.href = '/'; else location.reload(); }, still ? 0 : 900); };
    const ask = hand => {
      if (busy || up || (document.hidden && !hand)) return;
      busy = true; if (hand) say.textContent = 'Asking.'; blip = still ? -1 : 0;
      fetch('/healthz', { cache: 'no-store', signal: AbortSignal.timeout(6000) }).then(r => { if (!r.ok) throw r; back(); })
        .catch(() => { say.textContent = hand ? 'Still no answer. Cadence keeps trying by itself.' : 'Trying again by itself every few seconds.'; }).then(() => { busy = false; });
    };
    btn.addEventListener('click', () => ask(true)); setInterval(() => ask(false), 5000); addEventListener('online', () => ask(false)); setTimeout(() => ask(false), 1200);
  }

  const canvas = $('.sky'), air = canvas && new Look.Sky(canvas, Look.drift, 60);
  if (!air) return;
  again = Look.run((t, dt, sky) => { if (hush) groove(t, dt); if (sky) air.paint(t, dt, to, .8); });
  addEventListener('resize', () => { air.size(); again(); });
})();
