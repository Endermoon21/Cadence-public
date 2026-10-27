// Small delights for the koi pond. Progressive enhancement only: every page works without this file.
(function () {
  var reduced = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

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
    var b = e.target.closest && e.target.closest('.btn, .chip');
    if (b) { ripple(e.clientX, e.clientY); if (b.classList.contains('btn')) { b.classList.remove('bump'); void b.offsetWidth; b.classList.add('bump'); } }
  });

  // Fireflies over every pond (night mode is the only mode).
  document.querySelectorAll('.pond').forEach(function (pond) {
    if (reduced) return;
    for (var i = 0; i < 5; i++) {
      var f = document.createElement('i');
      f.className = 'firefly'; f.setAttribute('aria-hidden', 'true');
      f.style.left = (8 + Math.random() * 84) + '%'; f.style.top = (10 + Math.random() * 70) + '%';
      f.style.animationDelay = (-Math.random() * 6) + 's'; f.style.animationDuration = (5 + Math.random() * 4) + 's';
      pond.appendChild(f);
    }
  });

  // Tap the water: a pellet drops and the nearest koi swims over for it.
  var fed = 0;
  var lines = ['Yum.', 'The koi approve.', 'Plip.', 'Another one?', 'They are full. Probably.'];
  document.querySelectorAll('.pond').forEach(function (pond) {
    pond.addEventListener('click', function (e) {
      if (e.target.closest('a, button, input')) return;
      var r = pond.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
      var p = document.createElement('i');
      p.className = 'pellet'; p.style.left = x + 'px'; p.style.top = y + 'px'; p.setAttribute('aria-hidden', 'true');
      pond.appendChild(p); setTimeout(function () { p.remove(); }, 2500);
      ripple(e.clientX, e.clientY);
      var best = null, bd = 1e9;
      pond.querySelectorAll('.swimmer').forEach(function (s) {
        var sr = s.getBoundingClientRect(), d = Math.hypot(sr.left + sr.width / 2 - e.clientX, sr.top + sr.height / 2 - e.clientY);
        if (d < bd) { bd = d; best = s; }
      });
      if (best && !reduced) {
        var br = best.getBoundingClientRect();
        var tx = x - br.width * 0.8 - (br.left - r.left - (best._dx || 0)), ty = y - br.height / 2 - (br.top - r.top - (best._dy || 0));
        var right = x > br.left - r.left + br.width / 2;
        best.style.transform = 'translate(' + Math.round(tx) + 'px,' + Math.round(ty) + 'px)' + (right ? '' : ' scaleX(-1)');
        best._dx = tx; best._dy = ty;
        best.classList.add('koi-go');
      }
      fed++;
      if (fed === 1 || fed % 5 === 0) toast(lines[Math.min(Math.floor(fed / 5), lines.length - 1)] || lines[0]);
    });
  });

  // Poke a koi and it turns around.
  document.addEventListener('click', function (e) {
    var k = e.target.closest && e.target.closest('[data-flip]');
    if (k) { k.classList.toggle('koi-flip'); e.stopPropagation(); }
  });

  // "Later" / "Dismiss" just tuck the card away for this visit; nothing is written.
  document.addEventListener('click', function (e) {
    var d = e.target.closest && e.target.closest('[data-dismiss]');
    if (!d) return;
    var card = d.closest('.card'); if (!card) return;
    card.hidden = true;
    var undo = document.createElement('div');
    undo.className = 'toast notch'; undo.setAttribute('role', 'status');
    undo.innerHTML = 'Tucked away. <button class="chip" style="min-height:32px;margin-left:8px">Undo</button>';
    undo.querySelector('button').onclick = function () { card.hidden = false; undo.remove(); };
    document.body.appendChild(undo); setTimeout(function () { undo.remove(); }, 4500);
  });

  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    navigator.serviceWorker.register('/sw.js').catch(function () {});
  }
})();
