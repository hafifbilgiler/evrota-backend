# Türkiye araba yolları (© OpenStreetMap katkıcıları, ODbL). Yalnızca veri taşır; API pod'u açılırken kopyalar.
FROM docker.io/library/busybox:1.36
COPY yol.db /veri/yol.db
USER 10001
CMD ["cp", "/veri/yol.db", "/yol/yol.db"]
