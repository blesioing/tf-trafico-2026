#!/bin/sh
# Inicializa un nodo de la red emulada.
# 1) Apaga offloads (GRO, GSO, TSO) en todas las interfaces: tramas reales de 1514 B.
# 2) Quita la ruta por defecto: sin atajo por el host y sin Internet.
# 3) Agrega las rutas recibidas como argumentos, por ejemplo "198.18.0.0/15 via 198.18.1.2".

for i in $(ls /sys/class/net | grep -v '^lo$'); do
  ethtool -K "$i" gro off gso off tso off || echo "AVISO: no se pudieron cambiar offloads en $i"
done

ip route del default 2>/dev/null

for r in "$@"; do
  ip route add $r
done

echo "nodo listo"
exec sleep infinity