#!/bin/sh
# Inicializa un nodo de la parte 2 y, si se le pasa, arranca un programa.
# Uso: nodo.sh "ruta1" "ruta2" ... [-- programa args...]
# 1) Apaga offloads (GRO, GSO, TSO): tramas reales de 1514 B.
# 2) Quita la ruta por defecto: sin Internet ni atajo por el host.
# 3) Agrega las rutas (argumentos antes de --).
# 4) Ejecuta el programa que viene después de --; si no hay, queda en espera.

for i in $(ls /sys/class/net | grep -v '^lo$'); do
  ethtool -K "$i" gro off gso off tso off || echo "AVISO: no se pudieron cambiar offloads en $i"
done

ip route del default 2>/dev/null

while [ $# -gt 0 ] && [ "$1" != "--" ]; do
  ip route add $1
  shift
done
[ "$1" = "--" ] && shift

echo "nodo listo"
if [ $# -gt 0 ]; then
  exec "$@"
else
  exec sleep infinity
fi
