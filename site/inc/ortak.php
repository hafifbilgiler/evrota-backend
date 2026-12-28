<?php
// evrota.app ortak parçalar: veri okuma, üst ve alt bölüm.
// Veri EVrota sunucusundan gelir, altı saat saklanır; sunucuya ulaşılamazsa son iyi kopya gösterilir.
declare(strict_types=1);
mb_internal_encoding('UTF-8');
date_default_timezone_set('Europe/Istanbul');

const API = 'https://api.one-bune.com:8000/evrota/site/';
const TAZE = 6 * 3600;
const MAGAZA = 'https://play.google.com/store/apps/details?id=com.evrota.app&amp;referrer=utm_source%3Dsite%26utm_medium%3D';
const OYNAT = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M4 2.8v18.4c0 .6.7 1 1.2.7l15.6-9.2c.5-.3.5-1.1 0-1.4L5.2 2.1C4.7 1.8 4 2.2 4 2.8z"/></svg>';

function kopya(string $ad): string { return dirname(__DIR__, 2) . '/evrota-veri/' . $ad . '.json'; }

/** Adresten gelen il adı yalnızca 81 ilden biriyse geçer; başka her şey (dizi, satır sonu, uydurma ad) reddedilir. */
function ilAdi($s): ?string {
    static $l = null;
    if (!is_string($s) || !preg_match('/\A[a-z]{2,20}\z/', $s)) return null;
    $l ??= json_decode((string)file_get_contents(dirname(__DIR__) . '/data/iller.json'), true) ?: [];
    return isset($l[$s]) ? $s : null;
}

/** $ad: ozet, noktalar, fiyatlar, il-ankara */
function ham(string $ad): ?string {
    $f = kopya($ad);
    if (is_file($f) && time() - filemtime($f) < TAZE) return file_get_contents($f);
    $bekle = $f . '.hata';                                        // sunucu yanıt vermiyorsa her ziyaretçiyi bekletme
    if (!is_file($bekle) || time() - filemtime($bekle) > 300) {
        $c = curl_init(API . str_replace('il-', 'il/', $ad));
        curl_setopt_array($c, [CURLOPT_RETURNTRANSFER => true, CURLOPT_CONNECTTIMEOUT => 3, CURLOPT_TIMEOUT => 8, CURLOPT_ENCODING => '']);
        $v = curl_exec($c);
        $kod = curl_getinfo($c, CURLINFO_HTTP_CODE);
        curl_close($c);
        if ($kod === 200 && is_string($v) && is_array(json_decode($v, true))) {
            @mkdir(dirname($f), 0755, true);
            $t = $f . '.' . getmypid();
            if (@file_put_contents($t, $v) !== false) @rename($t, $f);
            @unlink($bekle);
            return $v;
        }
        @mkdir(dirname($f), 0755, true);
        @touch($bekle);
    }
    return is_file($f) ? file_get_contents($f) : null;
}
function veri(string $ad): ?array { $v = ham($ad); return $v === null ? null : json_decode($v, true); }

function e($t): string { return htmlspecialchars((string)$t, ENT_QUOTES, 'UTF-8'); }
function say($n, int $k = 0): string { return number_format((float)$n, $k, ',', '.'); }
function gun(?string $t): string {
    if (!$t || !($z = strtotime($t))) return '';
    $ay = ['Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran', 'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık'];
    return date('j ', $z) . $ay[(int)date('n', $z) - 1] . date(' Y', $z);
}
/** Bulunma eki: Ankara'da, İzmir'de, Sinop'ta */
function de(string $ad): string {
    $k = mb_strtolower(str_replace(['I', 'İ'], ['ı', 'i'], $ad));
    preg_match_all('/[aeıioöuü]/u', $k, $m);
    $son = end($m[0]);
    return $ad . "'" . (in_array(mb_substr($k, -1), ['f', 's', 't', 'k', 'ç', 'ş', 'h', 'p'], true) ? 't' : 'd') . (in_array($son, ['a', 'ı', 'o', 'u'], true) ? 'a' : 'e');
}

function ust(string $baslik, string $aciklama, string $yol, string $sinif = ''): void {
    $menu = ['/sarj-istasyonlari' => 'Harita', '/sarj-fiyatlari' => 'Fiyatlar', '/#yaris' => 'Yarıştır', '/#ozellikler' => 'Özellikler', '/#premium' => 'Premium', '/destek' => 'Destek'];
    $li = '';
    foreach ($menu as $u => $a) $li .= '<a href="' . $u . '"' . (str_starts_with($yol, $u) ? ' aria-current="page"' : '') . '>' . $a . '</a>';
    ?><!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title><?= e($baslik) ?></title>
<meta name="description" content="<?= e($aciklama) ?>">
<meta name="theme-color" content="#071226">
<link rel="canonical" href="https://evrota.app<?= e($yol) ?>">
<link rel="icon" href="/favicon.svg?v=2" type="image/svg+xml">
<meta property="og:title" content="<?= e($baslik) ?>">
<meta property="og:description" content="<?= e($aciklama) ?>">
<meta property="og:type" content="website">
<meta property="og:url" content="https://evrota.app<?= e($yol) ?>">
<meta property="og:image" content="https://evrota.app/assets/harita-og.jpg">
<link rel="stylesheet" href="/style.css?v=6">
</head>
<body class="<?= e($sinif) ?>">
<header class="ust">
  <div class="kap">
    <a class="marka" href="/"><img src="/assets/logo.svg?v=2" alt="" width="34" height="34">EVrota</a>
    <nav class="menu" aria-label="Ana menü"><?= $li ?><a class="btn btn-ana" href="<?= MAGAZA ?>menu" target="_blank" rel="noopener"><?= OYNAT ?>Uygulamayı al</a></nav>
    <details class="cep"><summary>Menü</summary><nav aria-label="Menü"><?= $li ?></nav></details>
  </div>
</header>
<?php }

function indir(string $baslik, string $yazi, string $nereden): void { ?>
<section class="indir-serit"><div class="kap"><div><h2><?= e($baslik) ?></h2><p><?= e($yazi) ?></p></div>
  <a class="btn btn-ana" href="<?= MAGAZA . $nereden ?>" target="_blank" rel="noopener"><?= OYNAT ?>Google Play'den indir</a></div></section>
<?php }

function alt(string $js = ''): void { ?>
<footer class="alt-bilgi">
  <div class="kap">
    <a class="marka" href="/"><img src="/assets/logo.svg?v=2" alt="" width="28" height="28">EVrota</a>
    <nav aria-label="Alt menü">
      <a href="/sarj-istasyonlari">Şarj haritası</a>
      <a href="/sarj-fiyatlari">Şarj fiyatları</a>
      <a href="/gizlilik">Gizlilik ve KVKK</a>
      <a href="/kosullar">Kullanım koşulları</a>
      <a href="/hesap-silme">Hesap silme</a>
      <a href="/destek">Destek</a>
      <a href="mailto:support@evrota.app">support@evrota.app</a>
    </nav>
    <span>© 2026 EVrota</span>
  </div>
</footer>
<?php foreach (array_filter(explode(' ', $js)) as $j) echo '<script src="/' . e($j) . '" defer></script>' . "\n"; ?>
</body>
</html>
<?php }

function haritaKutu(string $tur, string $il = '', array $t = []): void { ?>
  <div class="harita" data-harita="<?= $tur ?>"<?= $il ? ' data-il="' . e($il) . '"' : '' ?>>
    <?php if ($tur === 'ulke'): ?>
    <div class="h-ust">
      <dl class="h-say">
        <div><dd data-alan="nokta" data-say="<?= $t['nokta'] ?? '' ?>"><?= isset($t['nokta']) ? say($t['nokta']) : '' ?></dd><dt>şarj noktası</dt></div>
        <div><dd data-alan="soket" data-say="<?= $t['soket'] ?? '' ?>"><?= isset($t['soket']) ? say($t['soket']) : '' ?></dd><dt>soket</dt></div>
        <div class="u"><dd data-alan="ultra" data-say="<?= $t['ultra'] ?? '' ?>"><?= isset($t['ultra']) ? say($t['ultra']) : '' ?></dd><dt>çok hızlı nokta</dt></div>
        <div><dd data-alan="firma" data-say="<?= $t['firma'] ?? '' ?>"><?= isset($t['firma']) ? say($t['firma']) : '' ?></dd><dt>firma</dt></div>
      </dl>
      <div class="h-filtre" role="group" aria-label="Haritada göster">
        <button data-f="hepsi" aria-pressed="true">Hepsi</button><button data-f="hizli" aria-pressed="false">50 kW ve üstü</button><button data-f="ultra" aria-pressed="false">150 kW ve üstü</button><button data-f="yesil" aria-pressed="false">Yeşil enerji</button>
      </div>
    </div>
    <?php endif ?>
    <div class="h-sahne"><canvas role="img" aria-label="<?= $tur === 'ulke' ? 'Türkiye haritasında şarj noktaları' : 'İl haritasında şarj noktaları' ?>"></canvas><div class="h-kart" aria-live="polite"></div></div>
    <p class="h-hata" hidden>Harita şu an yüklenemedi, sayfayı yenile.</p>
    <p class="h-renk"><span class="r0">Yavaş, 50 kW altı</span><span class="r1">Hızlı, 50 kW ve üstü</span><span class="r2">Çok hızlı, 150 kW ve üstü</span></p>
<?php }
