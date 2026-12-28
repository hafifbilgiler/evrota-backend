// Türkiye şarj haritası. Her ışık gerçek bir şarj noktası (EPDK resmi listesi).
// Kullanım: <div data-harita="ulke"></div> ya da <div data-harita="il" data-il="ankara"></div>
(function () {
  'use strict';
  var KX = Math.cos(39 * Math.PI / 180), SAKIN = matchMedia('(prefers-reduced-motion: reduce)').matches;
  var RENK = ['#4C86FF', '#22D3EE', '#B6F24A'];                        // AC, hızlı, çok hızlı
  var AD = ['yavaş', 'hızlı', 'çok hızlı'];
  var FILTRE = {
    hepsi: function () { return true; },
    hizli: function (k) { return (k & 3) >= 1; },
    ultra: function (k) { return (k & 3) === 2; },
    yesil: function (k) { return k >= 4; }
  };
  var sayi = function (n) { return Number(n).toLocaleString('tr-TR'); };
  var esc = function (t) { return String(t).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); };
  var al = function (u) { return fetch(u).then(function (r) { if (!r.ok) throw r.status; return r.json(); }); };
  var tuval = function (w, h) { var c = document.createElement('canvas'); c.width = w; c.height = h; return c; };
  var yumusa = function (t) { return 1 - Math.pow(1 - t, 3); };

  function isik(renk, r) {                                              // tek noktanın parıltısı, bir kez çizilir
    var c = tuval(r * 2, r * 2), g = c.getContext('2d'), a = g.createRadialGradient(r, r, 0, r, r, r);
    a.addColorStop(0, renk); a.addColorStop(.35, renk + '70'); a.addColorStop(1, renk + '00');
    g.fillStyle = a; g.fillRect(0, 0, r * 2, r * 2);
    return c;
  }

  function Harita(kutu, sinir, veri) {
    var tek = kutu.dataset.harita === 'il', sec = kutu.dataset.il;
    var sahne = kutu.querySelector('.h-sahne'), tv = kutu.querySelector('canvas'), kart = kutu.querySelector('.h-kart');
    var g = tv.getContext('2d'), iller = [], bilgi = {}, W, H, S, D, ox, oy, taban, isiklar, filtre = 'hepsi';
    var uzeri = null, kalk = {}, acilis = SAKIN ? 1 : 0, bas = 0, dalga = [], gorunur = false, donuyor = false, son = 0;
    (veri.iller || []).forEach(function (i) { bilgi[i.slug] = i; });

    var ex = function (lng) { return (lng / 1000 * KX - ox) * S; }, ey = function (lat) { return (oy - lat / 1000) * S; };

    function kur() {
      var w = sahne.clientWidth, dar = w < 640;
      D = Math.min(devicePixelRatio || 1, 2);
      var b = [1e9, -1e9, 1e9, -1e9];                                   // x0 x1 y0 y1
      Object.keys(sinir).forEach(function (s) {
        if (tek && s !== sec) return;
        sinir[s][1].forEach(function (h) { for (var i = 0; i < h.length; i += 2) {
          var x = h[i + 1] / 1000 * KX, y = h[i] / 1000;
          b[0] = Math.min(b[0], x); b[1] = Math.max(b[1], x); b[2] = Math.min(b[2], y); b[3] = Math.max(b[3], y);
        } });
      });
      var pay = tek ? .09 : .02, gx = (b[1] - b[0]), gy = (b[3] - b[2]);
      var oran = tek ? (dar ? 1.02 : .62) : (gy / gx) * 1.12;
      var h = Math.round(w * oran);
      W = Math.round(w * D); H = Math.round(h * D); tv.width = W; tv.height = H; tv.style.height = h + 'px';
      S = Math.min(W / (gx * (1 + pay * 2)), H / (gy * (1 + pay * 2)));
      ox = (b[0] + b[1]) / 2 - W / S / 2; oy = (b[2] + b[3]) / 2 + H / S / 2 - (tek ? 0 : 6 * D / S);
      iller = Object.keys(sinir).map(function (s) {
        var p = new Path2D(), k = [1e9, -1e9, 1e9, -1e9];
        sinir[s][1].forEach(function (h) {
          for (var i = 0; i < h.length; i += 2) {
            var x = ex(h[i + 1]), y = ey(h[i]);
            i ? p.lineTo(x, y) : p.moveTo(x, y);
            k[0] = Math.min(k[0], x); k[1] = Math.max(k[1], x); k[2] = Math.min(k[2], y); k[3] = Math.max(k[3], y);
          }
          p.closePath();
        });
        return { s: s, ad: sinir[s][0], p: p, k: k };
      });
      cizTaban(); cizIsik();
    }

    function cizTaban() {
      taban = tuval(W, H); var c = taban.getContext('2d'), i;
      var kalin = Math.round((tek ? 16 : 15) * D), hepsi = iller.filter(function (x) { return !tek || x.s === sec; });
      c.lineJoin = 'round';
      if (tek) {                                                        // komşular silik
        iller.forEach(function (x) { if (x.s === sec) return; c.fillStyle = '#0A172E'; c.fill(x.p); c.strokeStyle = '#13264A'; c.lineWidth = D; c.stroke(x.p); });
      }
      c.save(); c.shadowColor = 'rgba(47,123,255,.35)'; c.shadowBlur = 60 * D; c.shadowOffsetY = 26 * D; c.fillStyle = '#0B1C3A';
      hepsi.forEach(function (x) { c.fill(x.p); }); c.restore();
      for (i = kalin; i > 0; i--) {                                     // ülke bir levha gibi: yan yüzü aşağı doğru koyulaşır
        var t = i / kalin; c.save(); c.translate(0, i);
        c.fillStyle = c.strokeStyle = 'rgb(' + Math.round(26 - 16 * t) + ',' + Math.round(62 - 36 * t) + ',' + Math.round(128 - 68 * t) + ')'; c.lineWidth = D;
        hepsi.forEach(function (x) { c.fill(x.p); c.stroke(x.p); }); c.restore();
      }
      var yuz = c.createLinearGradient(0, 0, W * .5, H); yuz.addColorStop(0, '#16315F'); yuz.addColorStop(1, '#0D1F41');
      hepsi.forEach(function (x) { c.fillStyle = yuz; c.fill(x.p); c.strokeStyle = tek ? '#3C6FC4' : 'rgba(96,142,216,.38)'; c.lineWidth = (tek ? 1.4 : .9) * D; c.stroke(x.p); });
      if (tek) {                                                        // kenarlar sayfaya karışsın
        c.globalCompositeOperation = 'destination-in';
        [[0, 0, W, 0], [0, 0, 0, H]].forEach(function (q) { var y = c.createLinearGradient(q[0], q[1], q[2], q[3]); y.addColorStop(0, 'rgba(0,0,0,0)'); y.addColorStop(.14, '#000'); y.addColorStop(.86, '#000'); y.addColorStop(1, 'rgba(0,0,0,0)'); c.fillStyle = y; c.fillRect(0, 0, W, H); });
      }
    }

    function cizIsik() {
      isiklar = tuval(W, H); var c = isiklar.getContext('2d'), f = FILTRE[filtre];
      // Önce hafif parıltı (üst üste binince beyazlaşmasın diye çok soluk), sonra her nokta için keskin bir ışık
      var o = Math.max(.8, Math.min(1.25, W / D / 1050)) * D;
      var pr = (tek ? [9 * D, 13 * D, 18 * D] : [4 * o, 6 * o, 9 * o]).map(Math.round), az = tek ? Math.min(1, Math.max(.16, 90 / veri.noktalar.length)) : 1, ps = tek ? [.34 * az, .4 * az, .5 * az] : [.045, .06, .085];
      var cr = tek ? (veri.noktalar.length > 500 ? [1.4 * D, 1.8 * D, 2.3 * D] : [2.1 * D, 2.7 * D, 3.5 * D]) : [.66 * o, .85 * o, 1.1 * o];
      c.globalCompositeOperation = 'lighter';
      [0, 1, 2].forEach(function (tur) {
        var im = isik(RENK[tur], pr[tur]); c.globalAlpha = ps[tur];
        noktalar(function (la, lo, k) { if ((k & 3) === tur && f(k)) c.drawImage(im, ex(lo) - pr[tur], ey(la) - pr[tur]); });
      });
      c.globalCompositeOperation = 'source-over';
      [0, 1, 2].forEach(function (tur) {
        c.globalAlpha = tek ? 1 : [.75, .85, .95][tur]; c.fillStyle = [RENK[0], '#5FE6F7', '#CFFB7A'][tur]; c.beginPath();
        noktalar(function (la, lo, k) { if ((k & 3) === tur && f(k)) { var x = ex(lo), y = ey(la); c.moveTo(x + cr[tur], y); c.arc(x, y, cr[tur], 0, 6.3); } });
        c.fill();
      });
      if (tek) etiketler(c);
    }

    function noktalar(is) {
      if (tek) { veri.noktalar.forEach(function (n) { is(n[0] * 1000, n[1] * 1000, n[2] >= 150 ? 2 : n[2] >= 50 ? 1 : 0, n); }); return; }
      Object.keys(veri.noktalar).forEach(function (s) { var v = veri.noktalar[s]; for (var i = 0; i < v.length; i += 3) is(v[i], v[i + 1], v[i + 2]); });
    }

    function etiketler(c) {                                             // en kalabalık ilçelerin adı, noktalarının ortasında
      c.globalCompositeOperation = 'source-over'; c.globalAlpha = 1; c.textAlign = 'center'; c.textBaseline = 'middle';
      c.font = '700 ' + 12.5 * D + 'px Manrope, sans-serif'; c.lineWidth = 4 * D; c.lineJoin = 'round';
      var konmus = [];
      (veri.merkez || []).forEach(function (m) {
        var x = ex(m[2] * 1000), y = ey(m[1] * 1000) - 16 * D, w = c.measureText(m[0]).width / 2 + 8 * D;
        if (konmus.length > 13 || konmus.some(function (q) { return Math.abs(q[0] - x) < q[2] + w && Math.abs(q[1] - y) < 20 * D; })) return;
        konmus.push([x, y, w]); c.strokeStyle = 'rgba(7,18,38,.9)'; c.strokeText(m[0], x, y); c.fillStyle = '#DCE8FF'; c.fillText(m[0], x, y);
      });
    }

    function ciz(an) {
      if (!bas) bas = an;
      var dt = Math.min(50, an - (son || an)), hareket = false; son = an;
      if (acilis < 1) { acilis = Math.min(1, (an - bas) / 2200); hareket = true; }
      g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, W, H); g.drawImage(taban, 0, 0);
      var enc = 0;
      if (!tek) {
        iller.forEach(function (i) {
          var hedef = uzeri === i.s ? 1 : 0, t = kalk[i.s] || 0;
          if (t !== hedef) { t = SAKIN ? hedef : Math.max(0, Math.min(1, t + (hedef ? dt / 190 : -dt / 260))); kalk[i.s] = t; hareket = true; }
          enc = Math.max(enc, t);
        });
        if (enc > 0) { g.globalCompositeOperation = 'source-atop'; g.fillStyle = 'rgba(5,12,27,' + .42 * yumusa(enc) + ')'; g.fillRect(0, 0, W, H); }   // diğer iller kararır
      }
      var a = yumusa(acilis);
      g.globalCompositeOperation = 'lighter';
      if (a >= 1) { g.globalAlpha = 1 - .6 * yumusa(enc); g.drawImage(isiklar, 0, 0); g.globalAlpha = 1; }
      else {                                                            // ışıklar batıdan doğuya yanar
        var x = Math.max(1, W * a); g.drawImage(isiklar, 0, 0, x, H, 0, 0, x, H);
        var gr = g.createLinearGradient(x - 140 * D, 0, x, 0); gr.addColorStop(0, 'rgba(34,211,238,0)'); gr.addColorStop(1, 'rgba(34,211,238,.28)');
        g.globalCompositeOperation = 'source-atop'; g.fillStyle = gr; g.fillRect(x - 140 * D, 0, 140 * D, H);
      }
      g.globalCompositeOperation = 'source-over';
      if (!tek) {
        if (enc > 0) iller.forEach(function (i) { if (kalk[i.s] > 0) yukselt(i, yumusa(kalk[i.s])); });
      } else if (uzeri) {
        var n = uzeri, nx = ex(n[1] * 1000), ny = ey(n[0] * 1000); g.strokeStyle = '#fff'; g.lineWidth = 2 * D; g.beginPath(); g.arc(nx, ny, 9 * D, 0, 7); g.stroke();
      }
      if (!SAKIN && acilis >= 1 && !tek) {                              // ara ara bir hızlı istasyon parlar
        if (Math.random() < dt / 420) { var q = rastgele(); if (q) dalga.push([q[0], q[1], an]); }
        dalga = dalga.filter(function (d) { return an - d[2] < 1500; });
        dalga.forEach(function (d) { var t = (an - d[2]) / 1500; g.strokeStyle = 'rgba(182,242,74,' + .7 * (1 - t) + ')'; g.lineWidth = 1.4 * D; g.beginPath(); g.arc(d[0], d[1], (2 + 15 * yumusa(t)) * D, 0, 7); g.stroke(); });
        hareket = true;
      }
      if (hareket && gorunur) requestAnimationFrame(ciz); else { donuyor = false; son = 0; }
    }

    function yukselt(i, t) {
      var boy = Math.round(20 * D * t), k, j;
      g.save(); g.lineJoin = 'round'; g.fillStyle = '#050D1C'; g.fill(i.p);
      for (j = 0; j <= boy; j += 1) { k = j / Math.max(1, boy); g.save(); g.translate(0, -j); g.fillStyle = 'rgb(' + Math.round(14 + 20 * k) + ',' + Math.round(70 + 90 * k) + ',' + Math.round(150 + 70 * k) + ')'; g.fill(i.p); g.restore(); }
      g.translate(0, -boy);
      var y = g.createLinearGradient(0, i.k[2], 0, i.k[3]); y.addColorStop(0, '#2B66C4'); y.addColorStop(1, '#17407F'); g.fillStyle = y; g.fill(i.p);
      g.save(); g.clip(i.p); g.globalCompositeOperation = 'lighter'; g.drawImage(isiklar, 0, 0); g.globalAlpha = .4 * t; g.drawImage(isiklar, 0, 0); g.restore();
      g.shadowColor = '#22D3EE'; g.shadowBlur = 16 * D * t; g.strokeStyle = 'rgba(150,236,255,' + t + ')'; g.lineWidth = 1.8 * D; g.stroke(i.p);
      g.restore();
    }

    var havuz = null;
    function rastgele() {
      if (!havuz) { havuz = []; noktalar(function (la, lo, k) { if ((k & 3) === 2) havuz.push([la, lo]); }); }
      var n = havuz[Math.floor(Math.random() * havuz.length)];
      return n && [ex(n[1]), ey(n[0])];
    }

    function baslat() { if (!donuyor && gorunur) { donuyor = true; requestAnimationFrame(ciz); } }

    function bul(x, y) {
      if (tek) {
        var en = null, um = 22 * D; veri.noktalar.forEach(function (n) { var d = Math.hypot(ex(n[1] * 1000) - x, ey(n[0] * 1000) - y); if (d < um) { um = d; en = n; } });
        return en;
      }
      if (uzeri) { var u = iller.find(function (i) { return i.s === uzeri; }); if (g.isPointInPath(u.p, x, y + 20 * D) || g.isPointInPath(u.p, x, y)) return uzeri; }
      var b = iller.find(function (i) { return x >= i.k[0] && x <= i.k[1] && y >= i.k[2] && y <= i.k[3] && g.isPointInPath(i.p, x, y); });
      return b ? b.s : null;
    }

    function sec_(yeni, px, py) {
      if (yeni !== uzeri) {
        uzeri = yeni; baslat(); tv.style.cursor = yeni ? 'pointer' : '';
        kutu.querySelectorAll('[data-s]').forEach(function (e) { e.classList.toggle('acik', !tek && e.dataset.s === yeni); });
        if (yeni) kart.innerHTML = tek ? noktaKart(yeni) : ilKart(bilgi[yeni]);
        kart.classList.toggle('gor', !!yeni);
      }
      if (yeni && px != null && sahne.clientWidth >= 640) {
        var kw = kart.offsetWidth, kh = kart.offsetHeight, w = sahne.clientWidth, h = sahne.clientHeight;
        var q = tek ? null : iller.find(function (i) { return i.s === yeni; }).k, sol = q ? q[0] / D : px - 8, sag = q ? q[1] / D : px + 8;
        if (q) py = (q[2] + q[3]) / 2 / D - 20;                          // kart ilin yanında durur, üstünü kapatmaz
        var x = sag + 18 + kw > w ? sol - kw - 18 : sag + 18, y = Math.max(0, Math.min(h - kh, py - kh / 2));
        kart.style.transform = 'translate(' + Math.max(0, x) + 'px,' + y + 'px)';
      } else if (yeni) kart.style.transform = '';
    }

    function ilKart(i) {
      if (!i) return '';
      var en = i.firmalar[0] ? i.firmalar[0][1] : 1;
      return '<b class="k-ad">' + esc(i.ad) + '</b><div class="k-say"><span><b>' + sayi(i.nokta) + '</b> şarj noktası</span><span><b>' + sayi(i.soket) + '</b> soket</span><span class="u"><b>' + sayi(i.ultra) + '</b> çok hızlı</span></div>' +
        '<ul>' + i.firmalar.map(function (f) { return '<li><span>' + esc(f[0]) + '</span><i style="width:' + Math.max(4, f[1] / en * 100) + '%"></i><em>' + sayi(f[1]) + '</em></li>'; }).join('') + '</ul>' +
        '<a href="/sarj-istasyonlari/' + i.slug + '">' + esc(i.ad) + ' istasyonlarını gör</a>';
    }
    function noktaKart(n) {
      var t = n[2] >= 150 ? 2 : n[2] >= 50 ? 1 : 0;
      return '<b class="k-ad kucuk">' + esc(n[4]) + '</b><p>' + esc(n[3]) + '</p><p class="k-guc" style="color:' + RENK[t] + '"><b>' + sayi(n[2]) + ' kW</b> ' + AD[t] + '</p><small>Yol tarifi için dokun</small>';
    }

    function yer(e) { var r = tv.getBoundingClientRect(); return [(e.clientX - r.left) / r.width * W, (e.clientY - r.top) / r.height * H, e.clientX - r.left, e.clientY - r.top]; }
    tv.addEventListener('pointermove', function (e) { if (e.pointerType === 'touch') return; var p = yer(e); sec_(bul(p[0], p[1]), p[2], p[3]); });
    sahne.addEventListener('pointerleave', function (e) { if (e.pointerType !== 'touch') sec_(null); });
    tv.addEventListener('click', function (e) {
      var p = yer(e), b = bul(p[0], p[1]), dokunma = e.pointerType === 'touch' || sahne.clientWidth < 640;
      if (!b) return sec_(null);
      if (dokunma && b !== uzeri) return sec_(b, p[2], p[3]);            // telefonda ilk dokunuş bilgiyi açar
      if (!tek) location.href = '/sarj-istasyonlari/' + b;
      else window.open('https://www.google.com/maps/dir/?api=1&travelmode=driving&destination=' + b[0] + ',' + b[1], '_blank', 'noopener');
    });
    kutu.querySelectorAll('[data-s]').forEach(function (e) {             // listedeki ilin üstüne gelince harita da yükselir
      e.addEventListener('mouseenter', function () { var i = iller.find(function (q) { return q.s === e.dataset.s; }); if (i) sec_(i.s, i.k[1] / D, (i.k[2] + i.k[3]) / 2 / D); });
      e.addEventListener('mouseleave', function () { sec_(null); });
    });
    kutu.querySelectorAll('[data-f]').forEach(function (e) {
      e.addEventListener('click', function () {
        filtre = e.dataset.f; kutu.querySelectorAll('[data-f]').forEach(function (q) { q.setAttribute('aria-pressed', q === e); });
        cizIsik(); if (!SAKIN) { acilis = .15; bas = performance.now() - 330; } baslat();
      });
    });
    var bekle; new ResizeObserver(function () { clearTimeout(bekle); bekle = setTimeout(function () { if (Math.round(sahne.clientWidth * D) !== W) { kur(); baslat(); } }, 120); }).observe(sahne);
    new IntersectionObserver(function (v) { gorunur = v[0].isIntersecting; if (gorunur) baslat(); }, { threshold: .15 }).observe(sahne);
    kur(); if (document.fonts && tek) document.fonts.ready.then(function () { cizIsik(); baslat(); });
    kutu.classList.add('hazir');
  }

  function sayac(e) {                                                   // büyük rakamlar yerine oturarak gelir
    var n = +e.dataset.say, b = performance.now();
    if (SAKIN || !n) return;
    (function f(t) { var k = Math.min(1, (t - b) / 1400); e.textContent = sayi(Math.round(n * yumusa(k))); if (k < 1) requestAnimationFrame(f); })(b);
  }

  document.querySelectorAll('[data-harita]').forEach(function (k) {
    var tek = k.dataset.harita === 'il';
    Promise.all([al('/data/iller.json?v=1')].concat(tek ? [al('/veri/il-' + k.dataset.il)] : [al('/veri/noktalar'), al('/veri/ozet')])).then(function (v) {
      if (!tek) k.querySelectorAll('[data-say]').forEach(function (e) {
        if (!e.dataset.say) { e.dataset.say = v[2].toplam[e.dataset.alan]; e.textContent = sayi(e.dataset.say); }
        sayac(e);
      });
      Harita(k, v[0], tek ? v[1] : { noktalar: v[1], iller: v[2].iller });
    }).catch(function () { var h = k.querySelector('.h-hata'); if (h) h.hidden = false; });
  });

  var ara = document.getElementById('il-ara');                          // il arama kutusu
  if (ara) {
    var sade = function (s) { return s.replace(/İ/g, 'i').replace(/I/g, 'i').toLowerCase().replace(/[çğıöşüâ]/g, function (c) { return 'cgiosua'['çğıöşüâ'.indexOf(c)]; }); };
    var liste = [].slice.call(document.querySelectorAll('.il-liste a'));
    ara.addEventListener('input', function () { var q = sade(ara.value.trim()); liste.forEach(function (a) { a.hidden = q && sade(a.dataset.ad).indexOf(q) < 0; }); });
    ara.form.addEventListener('submit', function (e) { e.preventDefault(); var a = liste.find(function (q) { return !q.hidden; }); if (a) location.href = a.href; });
  }
})();
