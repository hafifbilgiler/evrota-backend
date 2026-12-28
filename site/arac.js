// Ana sayfadaki araç seçici. Veri: /data/vehicles.json (uygulamanın sunucusundaki katalogla aynı dosya).
(function () {
  var marka = document.getElementById('marka'), model = document.getElementById('model'),
      sonuc = document.getElementById('sonuc'), adet = document.getElementById('adet');
  if (!marka) return;
  var araclar = [];
  var tr = function (a, b) { return a.localeCompare(b, 'tr'); };
  var sayi = function (n, k) { return n.toLocaleString('tr-TR', { maximumFractionDigits: k || 0 }); };
  var esc = function (t) { return String(t).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); };

  function secenek(sel, liste, bos) {
    sel.innerHTML = '<option value="">' + bos + '</option>' +
      liste.map(function (x) { return '<option value="' + esc(x[0]) + '">' + esc(x[1]) + '</option>'; }).join('');
  }

  function sure(dk) {
    if (dk < 60) return sayi(dk) + ' dk';
    var s = Math.floor(dk / 60), d = Math.round(dk % 60);
    return s + ' sa' + (d ? ' ' + d + ' dk' : '');
  }

  // Uygulamadaki tüketim modeliyle aynı katsayılar: otoyol 1,28; kış 1,18; karma 1,06
  function goster(v) {
    var w = v.rangeWltp, yazOto = w / 1.28, kisOto = w / (1.28 * 1.18), karma = w / 1.06;
    var acSaat = v.acMaxKw ? v.batteryKwh / v.acMaxKw * 1.1 : 0;
    var yol = 453, ilk = 0.8 * yazOto, ara = 0.7 * yazOto;
    var durak = yol <= ilk ? 0 : Math.ceil((yol - ilk) / ara);
    var tam = function (km) { return Math.max(4, Math.min(100, km / w * 100)); };
    sonuc.innerHTML =
      '<div class="sonuc-ust"><span>' + esc(v.brand) + '</span><b>' + esc(v.model) + '</b></div>' +
      '<div class="menzil">' +
        '<div class="m-satir"><span>WLTP (üretici)</span><i style="width:100%"></i><b>' + sayi(w) + ' km</b></div>' +
        '<div class="m-satir"><span>Şehir ve yol karışık, yaz</span><i style="width:' + tam(karma) + '%"></i><b>' + sayi(karma, 0) + ' km</b></div>' +
        '<div class="m-satir"><span>Otoyol 120 km/s, yaz</span><i style="width:' + tam(yazOto) + '%"></i><b>' + sayi(yazOto) + ' km</b></div>' +
        '<div class="m-satir kis"><span>Otoyol 120 km/s, kış</span><i style="width:' + tam(kisOto) + '%"></i><b>' + sayi(kisOto) + ' km</b></div>' +
      '</div>' +
      '<dl class="degerler">' +
        '<div><dt>Batarya</dt><dd>' + sayi(v.batteryKwh, 1) + ' kWh</dd></div>' +
        '<div><dt>En hızlı DC şarj</dt><dd>' + sayi(v.dcMaxKw) + ' kW</dd></div>' +
        '<div><dt>%10\'dan %80\'e</dt><dd>' + sure(v.dc10to80Min) + '</dd></div>' +
        (acSaat ? '<div><dt>Evde AC ile dolum</dt><dd>' + sure(acSaat * 60) + '</dd></div>' : '') +
        '<div><dt>Soket</dt><dd>' + esc((v.connectors || []).join(', ')) + '</dd></div>' +
        '<div><dt>Kasa</dt><dd>' + esc(v.body || '') + '</dd></div>' +
      '</dl>' +
      '<p class="yolculuk"><strong>İstanbul\'dan Ankara\'ya, yazın:</strong> ' +
        (durak === 0 ? 'durmadan gidebilirsin.' :
          durak + ' şarj durağı, toplam yaklaşık ' + sure(durak * v.dc10to80Min) + ' şarj.') +
        ' Uygulama bunu o günkü hava, rüzgâr ve istasyon doluluğuyla birlikte hesaplar.</p>';
  }

  function markaSecildi(m, secili) {
    var liste = araclar.filter(function (v) { return v.brand === m; })
      .sort(function (a, b) { return tr(a.model, b.model); })
      .map(function (v) { return [v.id, v.model]; });
    secenek(model, liste, m ? 'Model seç' : 'Önce marka seç');
    model.disabled = !m;
    if (secili) model.value = secili;
    else if (liste.length === 1) model.value = liste[0][0];
    modelSecildi();
  }

  function modelSecildi() {
    var v = araclar.find(function (x) { return x.id === model.value; });
    if (v) {
      goster(v);
      try { history.replaceState(null, '', '?arac=' + encodeURIComponent(v.id) + '#arac'); } catch (e) {}
    }
  }

  marka.addEventListener('change', function () { markaSecildi(marka.value); });
  model.addEventListener('change', modelSecildi);

  fetch('/data/vehicles.json', { cache: 'no-cache' }).then(function (r) { return r.json(); }).then(function (d) {
    araclar = d.vehicles || [];
    adet.textContent = araclar.length;
    var markalar = Array.from(new Set(araclar.map(function (v) { return v.brand; }))).sort(tr);
    secenek(marka, markalar.map(function (m) { return [m, m]; }), 'Marka seç');
    var id = new URLSearchParams(location.search).get('arac');
    var v = id && araclar.find(function (x) { return x.id === id; });
    if (v) { marka.value = v.brand; markaSecildi(v.brand, v.id); }
  }).catch(function () {
    secenek(marka, [], 'Katalog yüklenemedi');
  });
})();
