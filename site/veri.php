<?php
// Haritanın okuduğu veri: /veri/ozet, /veri/noktalar, /veri/il-ankara
require __DIR__ . '/inc/ortak.php';
$d = $_GET['d'] ?? '';
if (!preg_match('/^(ozet|noktalar|fiyatlar|il-[a-z]{2,20})$/', $d) || ($v = ham($d)) === null) { http_response_code(404); exit; }
if (str_starts_with($d, 'il-')) { $j = json_decode($v, true); $v = json_encode(['noktalar' => $j['noktalar'], 'merkez' => $j['merkez'] ?? []], JSON_UNESCAPED_UNICODE); }
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: public, max-age=3600');
if (extension_loaded('zlib') && !ini_get('zlib.output_compression')) ob_start('ob_gzhandler');
echo $v;
