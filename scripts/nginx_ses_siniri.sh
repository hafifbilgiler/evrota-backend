#!/usr/bin/env bash
# Ana sunucuda nginx'in /evrota/ yönlendirmesinde gövde sınırını 512k yapar (arabada sesli komutun kaydı ~250 KB).
# Yedek alır, "nginx -t" geçmezse eski hale döner. İkinci kez çalıştırmak zararsızdır.
# Diğer uçlarda küçük sınırı uygulama kendisi koyar (config.MAX_BODY_BYTES).
set -euo pipefail
DIR=${NGINX_DIR:-/etc/nginx}
f=$(grep -RlE --include='*' '^[[:space:]]*location[^{#]*/evrota' "$DIR" 2>/dev/null | grep -vE '\.(bak|yedek|orig|save|rpmsave|rpmnew)|~$|/sites-available/' | head -1 || true)
[ -n "$f" ] || { echo "nginx ayarında /evrota yönlendirmesi bulunamadı, hiçbir şey değişmedi"; exit 1; }
f=$(readlink -f "$f")
yedek=/root/$(basename "$f").yedek.$(date +%Y%m%d%H%M%S)
[ -w /root ] || yedek=/tmp/$(basename "$yedek")
cp -p "$f" "$yedek"
python3 - "$f" <<'P'
import re, sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
out, i, n = [], 0, 0
for m in re.finditer(r"(?m)^([ \t]*)location[^{#\n]*/evrota[^{\n]*\{", s):
    if m.start() < i:
        continue
    d, j = 1, m.end()
    while d and j < len(s):
        if s[j] == "#":                                   # açıklamadaki süslü parantez sayılmaz
            j = s.find("\n", j) if s.find("\n", j) > 0 else len(s)
            continue
        d += {"{": 1, "}": -1}.get(s[j], 0)
        j += 1
    body = s[m.end():j]
    new, k = re.subn(r"(?m)^([ \t]*)client_max_body_size[^;\n]*;", r"\1client_max_body_size 512k;", body)
    if not k:
        new = "\n" + m.group(1) + "    client_max_body_size 512k;" + body
    out += [s[i:m.end()], new]
    i, n = j, n + 1
out.append(s[i:])
if not n:
    sys.exit("yönlendirme bloğu okunamadı")
open(p, "w", encoding="utf-8").write("".join(out))
P
if nginx -t 2>/tmp/nginx_t.txt; then
  nginx -s reload
  echo "Tamam: $f güncellendi, nginx yenilendi. Yedek: $yedek"
else
  cat /tmp/nginx_t.txt; cp -p "$yedek" "$f"; echo "nginx ayarı kabul etmedi, eski hale döndürüldü"; exit 1
fi
