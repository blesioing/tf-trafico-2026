#!/bin/bash
# Serie T2b: ventana libre, buffer del tbf = BDP.
# Llama a t2_libre.sh en orden aleatorio y saltea las corridas ya hechas.
# Uso: ./parte1/t2_serie_libre.sh          -> corre todo
#      ./parte1/t2_serie_libre.sh lista    -> solo muestra el orden, no mide
cd "$(dirname "$0")/.."
DIR=results/t2/libre
mkdir -p $DIR

# 0. Chequeos antes de empezar: si algo no está listo, no mide nada
fallo=0
for c in cli r_wan r_bn srv; do
  docker ps --format '{{.Names}}' | grep -qx $c || { echo "ERROR: el contenedor $c no está corriendo (docker compose up -d)"; fallo=1; }
done
if [ $fallo = 0 ]; then
  grep -qw bbr /proc/sys/net/ipv4/tcp_available_congestion_control || { echo "ERROR: falta BBR (sudo modprobe tcp_bbr)"; fallo=1; }
  docker exec cli cat /proc/sys/net/ipv4/tcp_rmem | grep -q 16777216 || { echo "ERROR: tcp_rmem de cli no llega a 16 MB (revisar compose.yaml)"; fallo=1; }
  docker exec srv cat /proc/sys/net/ipv4/tcp_wmem | grep -q 16777216 || { echo "ERROR: tcp_wmem de srv no llega a 16 MB (revisar compose.yaml)"; fallo=1; }
  docker exec srv ethtool -k eth0 | grep -q "generic-receive-offload: on" && { echo "ERROR: offloads encendidos en srv"; fallo=1; }
fi
[ $fallo = 1 ] && exit 1
echo "Chequeos OK"

# 1. Lista de las 36 corridas, mezclada con Python y semilla fija (reproducible)
python3 - > $DIR/orden.txt <<'EOF'
import random
corridas = [(a, r, rep) for a in ("reno", "cubic", "bbr")
                        for r in (10, 20, 50, 100)
                        for rep in (1, 2, 3)]
random.Random(2026).shuffle(corridas)
for a, r, rep in corridas:
    print(a, r, rep)
EOF

if [ "$1" = "lista" ]; then
  cat -n $DIR/orden.txt
  # Posición media de cada algoritmo: si está bien mezclado, las tres dan cerca de 18,5
  awk '{s[$1]+=NR; n[$1]++} END {for (a in s) printf "posición media de %s: %.1f\n", a, s[a]/n[a]}' $DIR/orden.txt
  exit
fi

# 2. Correr una por una
TOTAL=$(wc -l < $DIR/orden.txt); i=0
while read ALGO RTT REP; do
  i=$((i+1))
  N="${ALGO}_rtt${RTT}_r${REP}"
  case $RTT in
    10|20) DUR=60 ;;
    50)    DUR=120 ;;
    100)   DUR=300 ;;
  esac
  # Saltear si ya hay un JSON válido y sin error
  if [ -s $DIR/$N.json ] && python3 -c "import json,sys; d=json.load(open(sys.argv[1])); sys.exit('error' in d)" $DIR/$N.json 2>/dev/null; then
    echo "[$i/$TOTAL] $N ya hecha, la salteo"; continue
  fi
  echo "[$i/$TOTAL] $(date +%H:%M:%S) $N (${DUR} s)"
  # Frecuencia de CPU y memoria antes de medir...
  { echo "antes: $(grep MHz /proc/cpuinfo | awk '{print $4}' | tr '\n' ' ')"
    free -m | awk '/Mem/{print "disponible_MB", $7}'; } > $DIR/$N.cpu.txt
  # ...y a mitad de la medición, con la CPU trabajando
  ( sleep $((DUR / 2 + 10)); echo "durante: $(grep MHz /proc/cpuinfo | awk '{print $4}' | tr '\n' ' ')" >> $DIR/$N.cpu.txt ) < /dev/null &
  ./parte1/t2_libre.sh $ALGO $RTT $REP $DUR $DIR > /dev/null < /dev/null || echo "   FALLÓ $N"
  wait
  sleep 2
done < $DIR/orden.txt
echo "Serie terminada: $(ls $DIR/*.json | wc -l) JSON en $DIR"
