// Ana sayfadaki "Arabanı yarıştır". Hesap, uygulamanın rota planlayıcısındaki katsayılarla aynı.
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var svg = $('y-svg'); if (!svg) return;
  var OTO = { yaz: 0.70, kis: 0.55 }, HIZ = 95, REZERV = 10, TAVAN = 80, ISTASYON = 180, MOLA = 6, TL = 14, SURE = 13000;
  var PLAY = 'https://play.google.com/store/apps/details?id=com.evrota.app&referrer=utm_source%3Dsite%26utm_medium%3Dyaris';
  var NS = 'http://www.w3.org/2000/svg';
  var ROTA = {
    'ist-ant': { ad: 'İstanbul - Antalya', km: 700, kutu: [40, 40, 440, 350], yol: [[179.5, 79.2], [210, 99], [182.6, 132.6], [229.7, 183.4], [258.5, 227.7], [245.6, 295.6], [266.7, 349.7]], uc: [['İstanbul', -22, -14, 'end'], ['Antalya', 28, 8, 'start']] },
    'ist-ank': { ad: 'İstanbul - Ankara', km: 453, kutu: [80, 0, 400, 270], yol: [[179.5, 79.2], [226.7, 94.4], [290.3, 89.7], [312.8, 97], [345, 118], [376.9, 149.8]], uc: [['İstanbul', -22, -14, 'end'], ['Ankara', 28, 10, 'start']] },
    'ist-izm': { ad: 'İstanbul - İzmir', km: 480, kutu: [0, 30, 380, 290], yol: [[179.5, 79.2], [210, 99], [182.6, 132.6], [122.6, 168.3], [112, 205], [99, 236.2], [84.1, 249.4]], uc: [['İstanbul', 24, -14, 'start'], ['İzmir', 28, 14, 'start']] },
    'ank-izm': { ad: 'Ankara - İzmir', km: 590, kutu: [20, 60, 440, 290], yol: [[376.9, 149.8], [341, 172.9], [258.5, 227.7], [200, 232.3], [99, 236.2], [84.1, 249.4]], uc: [['Ankara', 26, -10, 'start'], ['İzmir', 0, 38, 'middle']] },
    'ist-tra': { ad: 'İstanbul - Trabzon', km: 1070, kutu: [120, -60, 700, 380], yol: [[179.5, 79.2], [226.7, 94.4], [290.3, 89.7], [384.6, 92.4], [476.9, 84], [511.3, 87.8], [555.4, 62], [634.9, 80.5], [729.2, 79.2]], uc: [['İstanbul', 0, -34, 'middle'], ['Trabzon', 0, -34, 'middle']] }
  };
  var tr = function (a, b) { return a.localeCompare(b, 'tr'); };
  var esc = function (t) { return String(t).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); };
  var sayi = function (n) { return Math.round(n).toLocaleString('tr-TR'); };
  var saat = function (dk) { dk = Math.round(dk); var d = dk % 60; return Math.floor(dk / 60) + ' sa ' + (d < 10 ? '0' : '') + d + ' dk'; };
  var araclar = [], kos = null, olcek = 1, uzunluk = 1, hareketsiz = matchMedia('(prefers-reduced-motion: reduce)').matches;
  var oku = new URLSearchParams(location.search);

  function sec(sel, liste, deger) {
    sel.innerHTML = liste.map(function (x) { return '<option value="' + esc(x[0]) + '">' + esc(x[1]) + '</option>'; }).join('');
    if (deger) sel.value = deger;
  }
  function modeller(k, id) {
    var m = $('marka-' + k).value;
    sec($('model-' + k), araclar.filter(function (v) { return v.brand === m; }).sort(function (a, b) { return tr(a.model, b.model); })
      .map(function (v) { return [v.id, v.model]; }), id);
  }
  function arac(k) { var id = $('model-' + k).value; return araclar.find(function (v) { return v.id === id; }); }

  // Yolculuğu parçalara böler: sürüş ve şarj. Her parça: t0,t1 (dk), km0,km1, p0,p1 (%)
  function plan(v, km, mevsim) {
    var kmYuzde = v.rangeWltp * OTO[mevsim] / 100, yer = 0, p = 100, t = 0, parca = [], sarj = 0, mola = 0;
    var dkYuzde = v.dc10to80Min / 70 / Math.min(1, ISTASYON / v.dcMaxKw);
    for (var i = 0; i < 30; i++) {
      var kalan = km - yer, gider = Math.min(kalan, (p - REZERV) * kmYuzde);
      parca.push({ tur: 'yol', t0: t, t1: t + gider / HIZ * 60, km0: yer, km1: yer + gider, p0: p, p1: p - gider / kmYuzde });
      t += gider / HIZ * 60; yer += gider; p -= gider / kmYuzde;
      if (km - yer < 0.5) break;
      // Varışa az kaldıysa yeni bir mola yerine %92'ye kadar doldur (%80 üstü 2,5 kat yavaş, uygulamadaki gibi)
      var gerek = REZERV + (km - yer) / kmYuzde, hedef = gerek <= 92 ? gerek : TAVAN;
      var dk = (Math.min(hedef, TAVAN) - p) * dkYuzde + Math.max(0, hedef - TAVAN) * dkYuzde * 2.5;
      parca.push({ tur: 'sarj', t0: t, t1: t + dk + MOLA, km0: yer, km1: yer, p0: p, p1: hedef });
      t += dk + MOLA; sarj += dk; mola++; p = hedef;
    }
    return { v: v, parca: parca, sure: t, sarj: sarj, mola: mola, kwh: km / kmYuzde * v.batteryKwh / 100 };
  }
  function an(pl, t) {
    var x = pl.parca.find(function (q) { return t < q.t1; });
    if (!x) { var s = pl.parca[pl.parca.length - 1]; return { km: s.km1, p: s.p1, tur: 'vardi', mola: pl.mola }; }
    var o = Math.max(0, (t - x.t0) / (x.t1 - x.t0));
    return { km: x.km0 + (x.km1 - x.km0) * o, p: x.p0 + (x.p1 - x.p0) * o, tur: x.tur,
      mola: pl.parca.filter(function (q) { return q.tur === 'sarj' && q.t0 <= t; }).length };
  }

  function egri(n) {
    var d = 'M' + n[0].join(' ');
    for (var i = 0; i < n.length - 1; i++) {
      var a = n[i - 1] || n[i], b = n[i], c = n[i + 1], e = n[i + 2] || c, k = 6;
      d += 'C' + [b[0] + (c[0] - a[0]) / k, b[1] + (c[1] - a[1]) / k, c[0] - (e[0] - b[0]) / k, c[1] - (e[1] - b[1]) / k, c[0], c[1]].map(function (z) { return z.toFixed(1); }).join(' ');
    }
    return d;
  }
  function nokta(oran, kay) {
    var iz = $('y-iz'), L = uzunluk * Math.max(0, Math.min(1, oran)), p = iz.getPointAtLength(L),
        a = iz.getPointAtLength(Math.max(0, L - 2)), b = iz.getPointAtLength(Math.min(uzunluk, L + 2)),
        dx = b.x - a.x, dy = b.y - a.y, h = Math.hypot(dx, dy) || 1;
    return [p.x - dy / h * kay, p.y + dx / h * kay];
  }
  function haritaKur() {
    var r = ROTA[$('y-rota').value], k = r.kutu;
    svg.setAttribute('viewBox', k.join(' '));
    olcek = Math.max(k[2] / (svg.clientWidth || 600), k[3] / (svg.clientHeight || 400));
    $('y-iz').setAttribute('d', egri(r.yol)); uzunluk = $('y-iz').getTotalLength();
    var s = '', f = 16 * olcek;
    [r.yol[0], r.yol[r.yol.length - 1]].forEach(function (p, i) {
      var u = r.uc[i];
      s += '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="' + 7 * olcek + '" fill="#071226" stroke="#E8F0FF" stroke-width="' + 3 * olcek + '"/>' +
        '<text x="' + (p[0] + u[1] * olcek) + '" y="' + (p[1] + u[2] * olcek) + '" text-anchor="' + u[3] + '" font-size="' + f + '" stroke-width="' + 4 * olcek + '">' + u[0] + '</text>';
    });
    $('y-sehir').innerHTML = s; $('y-durak').innerHTML = '';
    ['a', 'b'].forEach(function (h) {
      var renk = h === 'a' ? '#22D3EE' : '#B6F24A';
      $('y-araba-' + h).innerHTML = '<circle class="hale" r="17" fill="' + renk + '" opacity=".22"/><circle r="11" fill="' + renk + '" stroke="#071226" stroke-width="2.5"/>' +
        '<text y="4.5" text-anchor="middle" font-size="12" style="fill:#071226;stroke:none;font-weight:800">' + (h === 'a' ? 1 : 2) + '</text>';
    });
  }
  function ciz(pl, h, t) {
    var d = an(pl, t), km = ROTA[$('y-rota').value].km, o = d.km / km, kart = $('kart-' + h), kay = (h === 'a' ? 9 : -9) * olcek;
    var p = nokta(o, kay), pil = kart.querySelector('.y-pil');
    $('y-araba-' + h).setAttribute('transform', 'translate(' + p[0].toFixed(2) + ' ' + p[1].toFixed(2) + ') scale(' + olcek * (d.tur === 'sarj' ? 1.15 + 0.12 * Math.sin(t / 3) : 1) + ')');
    var g = '', n = Math.max(1, Math.round(o * 60));
    for (var i = 0; i <= n; i++) { var q = nokta(o * i / n, (h === 'a' ? 3.4 : -3.4) * olcek); g += (i ? 'L' : 'M') + q[0].toFixed(1) + ' ' + q[1].toFixed(1); }
    $('y-gecen-' + h).setAttribute('d', o > 0.002 ? g : '');
    pil.firstElementChild.style.width = 'calc((100% - 6px) * ' + (d.p / 100).toFixed(4) + ')';
    pil.lastElementChild.textContent = '%' + Math.round(d.p);
    pil.classList.toggle('az', d.p < 20 && d.tur !== 'sarj');
    kart.classList.toggle('sarjda', d.tur === 'sarj'); kart.classList.toggle('vardi', d.tur === 'vardi' && t > 0);
    kart.querySelector('.y-durum').textContent = t <= 0 ? 'Hazır' : d.tur === 'sarj' ? '⚡ Şarj oluyor' : d.tur === 'vardi' ? 'Vardı' : 'Yolda';
    kart.querySelector('.y-km').textContent = sayi(d.km) + ' / ' + sayi(km) + ' km';
    kart.querySelector('.y-mola').textContent = d.mola + ' mola';
    return d;
  }
  function duraklar(pl, h, t) {
    return pl.parca.filter(function (q) { return q.tur === 'sarj' && q.t0 <= t; }).map(function (q) {
      var p = nokta(q.km0 / ROTA[$('y-rota').value].km, (h === 'a' ? 24 : -24) * olcek), z = 0.2 * olcek;
      return '<g transform="translate(' + p[0].toFixed(1) + ' ' + p[1].toFixed(1) + ')"><circle r="' + 9 * olcek + '" fill="#071226" stroke="' + (h === 'a' ? '#22D3EE' : '#B6F24A') + '" stroke-width="' + 2 * olcek + '"/>' +
        '<path transform="scale(' + z + ') translate(-54.5 -54)" d="M60 26 L38 58 L52 58 L46 82 L71 47 L57 47 L63 26 Z" fill="#FFB547"/></g>';
    }).join('');
  }
  function kare(A, B, t) {
    ciz(A, 'a', Math.min(t, A.sure)); ciz(B, 'b', Math.min(t, B.sure));
    $('y-durak').innerHTML = duraklar(A, 'a', t) + duraklar(B, 'b', t);
    $('y-saat').textContent = saat(Math.min(t, Math.max(A.sure, B.sure)));
  }
  function ad(v) { return v.brand + ' ' + v.model; }
  function sonuc(A, B) {
    var f = Math.round(A.sure) - Math.round(B.sure), ta = A.kwh * TL, tb = B.kwh * TL, ft = Math.round(ta / 10) * 10 - Math.round(tb / 10) * 10, ayni = A.v.id === B.v.id;
    var ust = ayni ? 'İki tarafta da aynı araç var, berabere.' : f === 0 ? 'Berabere! İkisi de aynı dakikada vardı.' :
      esc(ad(f < 0 ? A.v : B.v)) + ', ' + (Math.abs(f) >= 60 ? saat(Math.abs(f)) : Math.abs(f) + ' dakika') + ' önce vardı.';
    var alt = ayni || !ft ? '' : 'Elektriğe daha az ödeyen: ' + esc(ad(ft < 0 ? A.v : B.v)) + ', yaklaşık ' + sayi(Math.abs(ft)) + ' TL fark.';
    var sat = function (b, x, y, m) { return '<tr><th scope="row">' + b + '</th><td' + (x < y && !ayni ? ' class="iyi"' : '') + '>' + m(x) + '</td><td' + (y < x && !ayni ? ' class="iyi"' : '') + '>' + m(y) + '</td></tr>'; };
    $('y-sonuc').innerHTML = '<p class="y-kazanan">' + ust + '</p>' + (alt ? '<p class="y-ucuz">' + alt + '</p>' : '') +
      '<table class="y-tablo"><thead><tr><th></th><th scope="col">' + esc(ad(A.v)) + '</th><th scope="col">' + esc(ad(B.v)) + '</th></tr></thead><tbody>' +
      sat('Şarj molası', A.mola, B.mola, function (n) { return n ? n + ' kez' : 'Yok'; }) +
      sat('Şarjda geçen süre', Math.round(A.sarj), Math.round(B.sarj), function (n) { return n + ' dk'; }) +
      sat('Toplam yolculuk', Math.round(A.sure), Math.round(B.sure), saat) +
      sat('Elektrik tutarı', Math.round(ta / 10) * 10, Math.round(tb / 10) * 10, function (n) { return sayi(n) + ' TL'; }) + '</tbody></table>' +
      '<div class="y-indir"><a class="btn btn-ana" target="_blank" rel="noopener" href="' + PLAY.replace(/&/g, '&amp;') + '">Kendi yolculuğunu planla</a><p>EVrota gerçek hava, yokuş ve boş istasyonlarla hesaplar.</p></div>';
    $('y-sonuc').hidden = false;
  }

  function hazirla() {
    if (kos) cancelAnimationFrame(kos); kos = null;
    var a = arac('a'), b = arac('b'); if (!a || !b) return null;
    $('kart-a').querySelector('.y-ad').textContent = ad(a); $('kart-b').querySelector('.y-ad').textContent = ad(b);
    var km = ROTA[$('y-rota').value].km, m = $('y-mevsim').value, P = [plan(a, km, m), plan(b, km, m)];
    haritaKur(); kare(P[0], P[1], 0); $('y-sonuc').hidden = true;
    $('y-basla').disabled = false; $('y-basla').textContent = 'Yarışı başlat';
    return P;
  }
  function basla() {
    var P = hazirla(); if (!P) return;
    basladi = true;
    try { history.replaceState(null, '', '?a=' + P[0].v.id + '&b=' + P[1].v.id + '&yol=' + $('y-rota').value + '&mevsim=' + $('y-mevsim').value + '#yaris'); } catch (e) {}
    var son = Math.max(P[0].sure, P[1].sure), bit = function () {
      kare(P[0], P[1], son + 1); sonuc(P[0], P[1]); $('y-basla').disabled = false; $('y-basla').textContent = 'Tekrar yarıştır'; kos = null; };
    if (hareketsiz) return bit();
    $('y-basla').disabled = true; $('y-basla').textContent = 'Yoldalar';
    var t0 = null;
    kos = requestAnimationFrame(function adim(z) {
      if (t0 === null) t0 = z;
      var o = (z - t0) / SURE; if (o >= 1) return bit();
      kare(P[0], P[1], Math.max(0.01, o * son)); kos = requestAnimationFrame(adim);
    });
  }
  var basladi = false;

  sec($('y-rota'), Object.keys(ROTA).map(function (k) { return [k, ROTA[k].ad]; }), ROTA[oku.get('yol')] ? oku.get('yol') : 'ist-ant');
  if (oku.get('mevsim') === 'kis') $('y-mevsim').value = 'kis';
  fetch('/data/vehicles.json', { cache: 'no-cache' }).then(function (r) { return r.json(); }).then(function (d) {
    araclar = d.vehicles || [];
    var m = Array.from(new Set(araclar.map(function (v) { return v.brand; }))).sort(tr).map(function (x) { return [x, x]; });
    [['a', 'togg-t10x-v2-lr'], ['b', 'tesla-my-rwd']].forEach(function (x) {
      var v = araclar.find(function (q) { return q.id === oku.get(x[0]); }) || araclar.find(function (q) { return q.id === x[1]; }) || araclar[0];
      sec($('marka-' + x[0]), m, v.brand); modeller(x[0], v.id);
      $('marka-' + x[0]).addEventListener('change', function () { basladi = true; modeller(x[0]); hazirla(); });
      $('model-' + x[0]).addEventListener('change', function () { basladi = true; hazirla(); });
    });
    ['y-rota', 'y-mevsim'].forEach(function (i) { $(i).addEventListener('change', function () { basladi = true; hazirla(); }); });
    $('y-basla').addEventListener('click', basla);
    hazirla();
    var gen = innerWidth;
    addEventListener('resize', function () { if (innerWidth !== gen && !kos) { gen = innerWidth; var acik = !$('y-sonuc').hidden; hazirla(); if (acik) $('y-sonuc').hidden = true; } });
    if ('IntersectionObserver' in window) {
      var g = new IntersectionObserver(function (e) { if (e[0].isIntersecting) { g.disconnect(); if (!basladi) basla(); } }, { threshold: 0.6 });
      g.observe(document.querySelector('.y-harita'));
    }
  }).catch(function () { $('y-basla').disabled = true; $('y-basla').textContent = 'Araç listesi yüklenemedi'; });
})();
