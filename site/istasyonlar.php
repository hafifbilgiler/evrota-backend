<?php
require __DIR__ . '/inc/ortak.php';
$o = veri('ozet');
if (!$o) { http_response_code(503); ust('Şarj haritası | EVrota', 'Türkiye şarj haritası', '/sarj-istasyonlari', 'belge'); echo '<main class="metin"><h1>Harita hazırlanıyor.</h1><p>Birkaç dakika sonra yeniden dene.</p></main>'; alt(); exit; }
$t = $o['toplam'];
ust('Türkiye şarj istasyonları haritası, 81 il | EVrota', 'Türkiye\'deki ' . say($t['nokta']) . ' elektrikli araç şarj noktası tek haritada. İlini seç; hızlı istasyonları, firmaları ve ilçeleri gör.', '/sarj-istasyonlari', 'genis');
?>
<main>
<section class="harita-sahne"><div class="kap">
  <h1>Türkiye'nin şarj haritası</h1>
  <p class="giris">Haritadaki her ışık, herkese açık bir şarj noktası. Bir il seç, istasyonlarını yakından gör.</p>
  <?php haritaKutu('ulke', '', $t) ?>
    <div class="h-alt">
      <div>
        <h2>Işığı en bol iller</h2>
        <ol class="siralama"><?php $en = $o['iller'][0]['nokta']; foreach (array_slice($o['iller'], 0, 10) as $i): ?>
          <li><a data-s="<?= e($i['slug']) ?>" href="/sarj-istasyonlari/<?= e($i['slug']) ?>"><span><?= e($i['ad']) ?></span><i style="--g:<?= round($i['nokta'] / $en * 100, 1) ?>%"></i><b><?= say($i['nokta']) ?></b></a></li>
        <?php endforeach ?></ol>
      </div>
      <div>
        <h2>En yaygın firmalar</h2>
        <ol class="siralama firma"><?php $en = $o['firmalar'][0][1]; foreach (array_slice($o['firmalar'], 0, 10) as [$ad, $n]): ?>
          <li><span><?= e($ad) ?></span><i style="--g:<?= round($n / $en * 100, 1) ?>%"></i><b><?= say($n) ?></b></li>
        <?php endforeach ?></ol>
      </div>
    </div>
  </div>
</div></section>
<section class="bolum dar"><div class="kap">
  <div class="il-ust"><h2>81 ilin şarj istasyonları</h2><form><label class="gizli" for="il-ara">İl ara</label><input id="il-ara" type="search" placeholder="İl ara" autocomplete="off"></form></div>
  <?php $l = $o['iller']; $tr = class_exists('Collator') ? new Collator('tr_TR') : null; usort($l, fn($a, $b) => $tr ? $tr->compare($a['ad'], $b['ad']) : strcmp($a['slug'], $b['slug'])); ?>
  <div class="il-liste"><?php foreach ($l as $i): ?><a href="/sarj-istasyonlari/<?= e($i['slug']) ?>" data-ad="<?= e($i['ad']) ?>"><b><?= e($i['ad']) ?></b><span><?= say($i['nokta']) ?></span></a><?php endforeach ?></div>
  <p class="kaynak">Kaynak: EPDK resmi şarj istasyonu listesi, <?= gun($o['tarih'] ?? '') ?>. Aynı firmanın yan yana üniteleri tek nokta sayılır; site ve filo gibi özel kullanım istasyonları dahil değildir. Liste her gece yenilenir.</p>
</div></section>
</main>
<?php indir('Hangisi boş, yolda gör.', 'Uygulama, istasyonların paylaştığı anlık doluluğu gösterir ve rotanı aracına göre planlar.', 'harita'); alt('harita.js?v=1');
