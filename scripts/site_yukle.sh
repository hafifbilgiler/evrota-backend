#!/bin/sh
# evrota.app'i GitHub'daki site/ klasöründen yeniler. Hostinger SSH'ta:
#   curl -fsSL https://raw.githubusercontent.com/hafifbilgiler/evrota-backend/main/scripts/site_yukle.sh | sh
# Önce yedek alır; yeni sayfalar açılmazsa eski siteyi kendisi geri koyar.
yukle() {
  S="$HOME/domains/evrota.app"
  cd "$S" && [ -d public_html ] || { echo "public_html bulunamadı: $S"; return 1; }
  T="$S/.yeni_site"; rm -rf "$T"; mkdir -p "$T" || return 1
  curl -fsSL -m 120 https://codeload.github.com/hafifbilgiler/evrota-backend/tar.gz/refs/heads/main -o "$T/k.tgz" && tar xzf "$T/k.tgz" -C "$T" --strip-components=1 \
    || { echo "GitHub'dan indirilemedi, site değişmedi"; rm -rf "$T"; return 1; }
  [ -f "$T/site/index.html" ] && [ -f "$T/site/inc/ortak.php" ] || { echo "İnen dosya eksik, site değişmedi"; rm -rf "$T"; return 1; }
  Y="$HOME/evrota_site_yedek_$(date +%Y%m%d_%H%M%S).tar.gz"
  tar czf "$Y" public_html || { echo "Yedek alınamadı, site değişmedi"; rm -rf "$T"; return 1; }
  echo "Yedek: $Y"
  cp -R "$T/site/." public_html/
  mkdir -p evrota-veri; rm -f evrota-veri/*.hata
  find public_html -type d -exec chmod 755 {} +; find public_html -type f -exec chmod 644 {} +
  rm -rf "$T"
  bak() { curl -s -m 30 "https://evrota.app$1?t=$(date +%s)" | grep -q "$2" && echo "Tamam: $1" || { echo "Açılmadı: $1"; return 1; }; }
  if bak /sarj-istasyonlari 'data-harita="ulke"' && bak /sarj-istasyonlari/ankara 'data-il="ankara"' && bak /sarj-fiyatlari 'f-liste' && bak /veri/noktalar 'istanbul' && bak /destek 'Destek'; then
    echo "Site yenilendi: https://evrota.app/sarj-istasyonlari"
  else
    php -v 2>/dev/null | head -1; tail -5 public_html/error_log 2>/dev/null
    tar xzf "$Y"; echo "Eski site geri kondu. Bu çıktıyı bana at."; return 1
  fi
}
yukle
