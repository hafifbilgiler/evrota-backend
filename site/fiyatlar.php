<?php
require __DIR__ . '/inc/ortak.php';
$f = veri('fiyatlar'); $o = veri('ozet');
$l = array_values(array_filter($f['firmalar'] ?? [], fn($x) => $x['dc'] || $x['ac']));
if (!$l) { http_response_code(503); ust('Şarj fiyatları | EVrota', 'Şarj fiyatları', '/sarj-fiyatlari', 'belge'); echo '<main class="metin"><h1>Fiyatlar hazırlanıyor.</h1><p>Birkaç dakika sonra yeniden dene.</p></main>'; alt(); exit; }
$dc = array_filter($l, fn($x) => $x['dc']); usort($dc, fn($a, $b) => $a['dc'] <=> $b['dc']);
$ucuz = $dc[0]; $tarih = max(array_map(fn($x) => $x['tarih'] ?? '', $l));
ust('Elektrikli araç şarj fiyatları ' . date('Y') . ': ZES, Trugo, Eşarj, Tesla kWh ücreti | EVrota',
    'Şarj firmalarının AC ve DC kWh fiyatı tek listede, en ucuzu üstte. Aracını seç, %20\'den %80\'e kaç liraya dolduğunu gör.', '/sarj-fiyatlari', 'genis');
?>
<main>
<section class="harita-sahne"><div class="kap">
  <h1>Şarj kaç lira?</h1>
  <p class="giris"><?= count($l) ?> firmanın kWh fiyatı, en ucuzdan pahalıya. Aracını seç, dolum kaç lira tutuyor gör.</p>
  <form class="f-form" onsubmit="return false">
    <label>Marka<select id="f-marka"><option>Yükleniyor</option></select></label>
    <label>Model<select id="f-model"><option>Yükleniyor</option></select></label>
    <div class="h-filtre" role="group" aria-label="Şarj türü"><button type="button" data-tur="dc" aria-pressed="true">Hızlı şarj (DC)</button><button type="button" data-tur="ac" aria-pressed="false">Yavaş şarj (AC)</button></div>
  </form>
  <p class="f-ozet" id="f-ozet" aria-live="polite"></p>
  <ol class="f-liste" id="f-liste"><?php $en = end($dc)['dc']; foreach ($dc as $i => $x): ?>
    <li data-ad="<?= e($x['ad']) ?>" data-dc="<?= e($x['dc'] ?? '') ?>" data-ac="<?= e($x['ac'] ?? '') ?>" class="<?= $i ? '' : 'en' ?>" style="--g:<?= round($x['dc'] / $en * 100, 1) ?>%">
      <span class="f-ad"><b><?= e($x['ad']) ?></b><small><?= e($x['not']) ?></small></span><i></i>
      <span class="f-tl"><b><?= say($x['dc'], 2) ?></b> TL/kWh</span><span class="f-dolum"></span></li>
    <?php endforeach; foreach (array_filter($l, fn($x) => !$x['dc']) as $x): ?>
    <li hidden data-ad="<?= e($x['ad']) ?>" data-dc="" data-ac="<?= e($x['ac']) ?>"><span class="f-ad"><b><?= e($x['ad']) ?></b><small><?= e($x['not']) ?></small></span><i></i><span class="f-tl"><b><?= say($x['ac'], 2) ?></b> TL/kWh</span><span class="f-dolum"></span></li>
  <?php endforeach ?></ol>
  <p class="kaynak">Üyeliksiz, KDV dahil tarife. Son kontrol: <?= gun($tarih) ?>. Birçok firma istasyona, güce ve saate göre farklı fiyat uygular; şarja başlamadan firmanın uygulamasındaki fiyata bak.</p>
</div></section>
<section class="bolum dar"><div class="kap metin-iki">
  <div><h2>En ucuz hızlı şarj hangisi?</h2><p>Listedeki standart DC tarifelerinde en düşük fiyat <?= e($ucuz['ad']) ?>: kWh başına <?= say($ucuz['dc'], 2) ?> TL. En ucuz ile en pahalı arasında <?= say(end($dc)['dc'] - $ucuz['dc'], 2) ?> TL fark var; 50 kWh'lik bir dolumda bu <?= say((end($dc)['dc'] - $ucuz['dc']) * 50) ?> TL eder.</p></div>
  <div><h2>AC mi, DC mi?</h2><p>AC istasyonlar daha ucuzdur ama dolum saatler sürer; otelde, AVM'de, işte beklerken kullanılır. Yolda DC istasyon gerekir, çoğu araç yarım saat civarında %80'e gelir.</p></div>
  <div><h2>Neden %80'de duruyoruz?</h2><p>%80'den sonra araç şarj hızını düşürür. Son %20, ilk %60 kadar sürebilir. Yolda %80'de çıkmak hem zaman kazandırır hem de istasyonu sıradakine bırakır.</p></div>
</div></section>
</main>
<?php indir('En ucuz istasyonu yolda bul.', 'Uygulama yakınındaki istasyonları fiyatı, gücü ve doluluğuyla gösterir.', 'fiyat'); alt('fiyat.js?v=1');
