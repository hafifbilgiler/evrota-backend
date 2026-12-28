<?php
require __DIR__ . '/inc/ortak.php';
$s = $_GET['il'] ?? '';
$v = preg_match('/^[a-z]{2,20}$/', $s) ? veri('il-' . $s) : null;
if (!$v) { http_response_code(404); readfile(__DIR__ . '/404.html'); exit; }
$ad = $v['ad']; $de = de($ad); $o = veri('ozet');
$ilk = $v['firmalar'][0] ?? null;
ust("$ad şarj istasyonları: " . say($v['nokta']) . ' nokta, hızlı şarj ve firmalar | EVrota',
    "$de " . say($v['nokta']) . ' elektrikli araç şarj noktası var, ' . say($v['ultra']) . ' tanesi 150 kW ve üstü. En hızlı istasyonlar, ilçeler ve firmalar.', '/sarj-istasyonlari/' . $s, 'genis');
?>
<main>
<section class="harita-sahne il"><div class="kap">
  <nav class="yol-izi" aria-label="Konum"><a href="/sarj-istasyonlari">Türkiye haritası</a></nav>
  <div class="il-baslik">
    <div><h1><?= e($ad) ?> şarj istasyonları</h1>
    <p class="giris"><?= e($de) ?> herkese açık <?= say($v['nokta']) ?> şarj noktası var<?= $ilk ? ', en yaygın firma ' . e($ilk[0]) : '' ?>. İl, istasyon sayısında Türkiye'de <?= $v['sira'] ?>. sırada.</p></div>
    <dl class="h-say">
      <div><dd><?= say($v['soket']) ?></dd><dt>soket</dt></div>
      <div><dd><?= say($v['hizli']) ?></dd><dt>hızlı</dt></div>
      <div class="u"><dd><?= say($v['ultra']) ?></dd><dt>çok hızlı</dt></div>
      <div><dd><?= say($v['enGuc']) ?></dd><dt>kW en yüksek</dt></div>
    </dl>
  </div>
  <?php haritaKutu('il', $s) ?>
  </div>
</div></section>

<section class="bolum dar"><div class="kap iki">
  <div>
    <h2><?= e($de) ?> en hızlı istasyonlar</h2>
    <ol class="hizli"><?php foreach (array_slice($v['enHizli'], 0, 12) as $i): $k = $i['kw'] >= 150 ? 2 : ($i['kw'] >= 50 ? 1 : 0); ?>
      <li><a href="https://www.google.com/maps/dir/?api=1&amp;travelmode=driving&amp;destination=<?= $i['yer'][0] ?>,<?= $i['yer'][1] ?>" target="_blank" rel="noopener">
        <span class="guc r<?= $k ?>"><?= say($i['kw']) ?><small>kW</small></span>
        <span class="kim"><b><?= e($i['ad']) ?></b><small><?= e($i['firma']) ?>, <?= e($i['ilce']) ?>, <?= $i['soket'] ?> soket<?= $i['yesil'] ? ', yeşil enerji' : '' ?></small></span></a></li>
    <?php endforeach ?></ol>
  </div>
  <div>
    <h2>İlçelere göre</h2>
    <ol class="siralama"><?php $en = $v['ilceler'][0]['nokta'] ?? 1; foreach (array_slice($v['ilceler'], 0, 14) as $i): ?>
      <li><span><?= e($i['ad']) ?></span><i style="--g:<?= round($i['nokta'] / $en * 100, 1) ?>%"></i><b><?= say($i['nokta']) ?></b></li>
    <?php endforeach ?></ol>
    <?php if (count($v['ilceler']) > 14): ?><p class="kalan">Diğer ilçeler: <?= e(implode(', ', array_map(fn($i) => $i['ad'] . ' ' . $i['nokta'], array_slice($v['ilceler'], 14)))) ?>.</p><?php endif ?>
    <h2 class="ara-baslik">Firmalar</h2>
    <ol class="siralama firma"><?php $en = $v['firmalar'][0][1] ?? 1; foreach (array_slice($v['firmalar'], 0, 8) as [$f, $n]): ?>
      <li><span><?= e($f) ?></span><i style="--g:<?= round($n / $en * 100, 1) ?>%"></i><b><?= say($n) ?></b></li>
    <?php endforeach ?></ol>
    <p class="kalan"><a href="/sarj-fiyatlari">Firmaların kWh fiyatlarını karşılaştır</a></p>
  </div>
</div>
<div class="kap">
  <?php if ($o): $l = $o['iller']; $n = $v['sira'] - 1; $yan = array_values(array_filter(array_slice($l, max(0, $n - 4), 9), fn($i) => $i['slug'] !== $s)); ?>
  <h2 class="ara-baslik">Başka iller</h2>
  <div class="il-liste"><?php foreach ($yan as $i): ?><a href="/sarj-istasyonlari/<?= e($i['slug']) ?>"><b><?= e($i['ad']) ?></b><span><?= say($i['nokta']) ?></span></a><?php endforeach ?></div><?php endif ?>
  <p class="kaynak">Kaynak: EPDK resmi şarj istasyonu listesi, <?= gun($v['tarih'] ?? '') ?>. Aynı firmanın yan yana üniteleri tek nokta sayılır; özel kullanım istasyonları dahil değildir. Liste her gece yenilenir.</p>
</div></section>
</main>
<?php indir("$de hangi istasyon boş?", 'Anlık doluluk, soket gücü ve sürücü bildirimleri uygulamada.', 'il'); alt('harita.js?v=1');
