// Şarj fiyatları: araç seçince her firmada %20'den %80'e dolumun tutarı.
(function () {
  var marka = document.getElementById('f-marka'), model = document.getElementById('f-model'), liste = document.getElementById('f-liste'), ozet = document.getElementById('f-ozet');
  if (!liste) return;
  var araclar = [], tur = 'dc', tl = function (n, k) { return n.toLocaleString('tr-TR', { minimumFractionDigits: k || 0, maximumFractionDigits: k || 0 }); };
  var satir = [].slice.call(liste.children), tr = function (a, b) { return a.localeCompare(b, 'tr'); };
  var KAYIP = { dc: 1.06, ac: 1.12 };                                   // dolumda ısıya giden pay
  function secenek(s, l) { s.innerHTML = ''; l.forEach(function (x) { s.add(new Option(x[1], x[0])); }); }
  function yaz() {
    var a = araclar.find(function (v) { return v.id === model.value; }), once = {};
    satir.forEach(function (s) { once[s.dataset.ad] = s.hidden ? null : s.getBoundingClientRect().top; });
    var l = satir.filter(function (s) { s.hidden = !s.dataset[tur]; return !s.hidden; }).sort(function (x, y) { return x.dataset[tur] - y.dataset[tur]; });
    var en = l.length ? +l[l.length - 1].dataset[tur] : 1, kwh = a ? a.batteryKwh * .6 * KAYIP[tur] : 0;
    l.forEach(function (s, i) {
      var f = +s.dataset[tur]; s.classList.toggle('en', i === 0); s.style.setProperty('--g', f / en * 100 + '%');
      s.querySelector('.f-tl b').textContent = tl(f, 2); s.querySelector('.f-dolum').textContent = a ? tl(f * kwh) + ' TL' : '';
      s.querySelector('small').hidden = tur === 'ac'; liste.appendChild(s);
    });
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) l.forEach(function (s) {   // sıra değişince satırlar yerine kayar
      var d = once[s.dataset.ad]; if (d == null) return; d -= s.getBoundingClientRect().top;
      if (d) s.animate([{ transform: 'translateY(' + d + 'px)' }, { transform: 'none' }], { duration: 420, easing: 'cubic-bezier(.2,.8,.2,1)' });
    });
    if (a && l.length > 1) {
      var u = +l[0].dataset[tur] * kwh, p = en * kwh;
      ozet.innerHTML = ''; var b = document.createElement('b'); b.textContent = tl(u) + ' TL';
      ozet.append(a.brand + ' ' + a.model + ' %20\'den %80\'e en ucuz ', b, ' ile dolar (' + l[0].dataset.ad + '), en pahalı firmada ' + tl(p) + ' TL.');
    }
  }
  function modeller(sec) {
    secenek(model, araclar.filter(function (v) { return v.brand === marka.value; }).sort(function (a, b) { return tr(a.model, b.model); }).map(function (v) { return [v.id, v.model]; }));
    if (sec) model.value = sec; yaz();
  }
  fetch('/data/vehicles.json?v=4').then(function (r) { return r.json(); }).then(function (d) {
    araclar = d.vehicles; var m = araclar.map(function (v) { return v.brand; }).filter(function (b, i, h) { return h.indexOf(b) === i; }).sort(tr);
    secenek(marka, m.map(function (x) { return [x, x]; })); marka.value = 'Togg'; modeller('togg-t10x-v2-lr');
    marka.addEventListener('change', function () { modeller(); }); model.addEventListener('change', yaz);
  });
  document.querySelectorAll('[data-tur]').forEach(function (b) { b.addEventListener('click', function () { tur = b.dataset.tur; document.querySelectorAll('[data-tur]').forEach(function (q) { q.setAttribute('aria-pressed', q === b); }); yaz(); }); });
})();
