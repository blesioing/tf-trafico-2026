#!/bin/sh
# Arranque de api1: misma preparación de red que init.sh y después el servicio.
# Uso: arranque_api.sh "198.18.0.0/15 via 198.18.3.2"
for i in $(ls /sys/class/net | grep -v '^lo$'); do
  ethtool -K "$i" gro off gso off tso off || echo "AVISO: no se pudieron cambiar offloads en $i"
done
ip route del default 2>/dev/null
for r in "$@"; do ip route add $r; done
echo "api lista, MODO=$MODO"
exec uvicorn servicio:app --app-dir /app --host 0.0.0.0 --port 8000 \
     --workers 1 --no-access-log --log-level warning --timeout-keep-alive 600
