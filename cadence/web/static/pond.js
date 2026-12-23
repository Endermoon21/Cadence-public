// Small delights for the koi pond. Progressive enhancement only: every page works without this file.
(function () {
  var quiet = false; try { quiet = localStorage.getItem('cadence.quiet') === '1'; } catch (e) {}
  var reduced = quiet || (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  var TAU = Math.PI * 2;

  function toast(msg) {
    var t = document.createElement('div');
    t.className = 'toast notch'; t.setAttribute('role', 'status'); t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 2700);
  }

  // A ripple blooms wherever a button or the water is tapped.
  function ripple(x, y) {
    var tpl = document.getElementById('ripple-tpl');
    if (!tpl || reduced) return;
    var el = document.createElement('div');
    el.className = 'tap-ripple'; el.setAttribute('aria-hidden', 'true');
    el.style.left = x + 'px'; el.style.top = y + 'px';
    el.appendChild(tpl.content.cloneNode(true));
    document.body.appendChild(el);
    setTimeout(function () { el.remove(); }, 1300);
  }
  document.addEventListener('click', function (e) {
    var any = e.target.closest && e.target.closest('button, summary, .btn, .chip'), b = any && any.closest('.btn, .chip');
    if (any && any.dataset.pref !== 'sound' && window.CadenceUX) window.CadenceUX.plip('drop');
    if (b) { ripple(e.clientX, e.clientY); if (b.classList.contains('btn')) { b.classList.remove('bump'); void b.offsetWidth; b.classList.add('bump'); } }
  });

  // The pond itself lives in pond-engine.js; it tells us when the koi are fed so we can say something nice.
  var lines = ['Yum.', 'The koi approve.', 'Plip.', 'Another one?', 'They are full. Probably.'];
  document.addEventListener('pond:feed', function (e) {
    var n = e.detail.count;
    if (n === 1 || n % 5 === 0) toast(lines[Math.min(Math.floor(n / 5), lines.length - 1)] || lines[0]);
  });

  // Poke a card koi and it turns around (the pond koi bolt instead, above).
  document.addEventListener('click', function (e) {
    var k = e.target.closest && e.target.closest('[data-flip]');
    if (k && !k.closest('.pond')) k.classList.toggle('koi-flip');
  });

  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    navigator.serviceWorker.register('/sw.js').catch(function () {});
  }
})();
