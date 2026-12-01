#!/bin/bash
# Serie T2a: ventana fija. Llama a t2_corrida.sh en orden aleatorio y saltea lo ya hecho.
# Uso: ./parte1/t2_serie.sh          -> corre todo
#      ./parte1/t2_serie.sh lista    -> solo muestra el orden, no mide
cd "$(dirname "$0")/.."
DIR=results/t2/ventana
mkdir -p $DIR

# 1. Armar la lista de las 180 corridas
for ALGO in reno cubic; do
  for W in 32K 64K 128K 256K 512K 1024K; do
    for RTT in 10 20 50 100 200; do
      for REP in 1 2 3; do
        echo "$ALGO $W $RTT $REP"
      done
    done
  done
done > /tmp/t2_lista.txt

# 2. Mezclarla con semilla fija (siempre sale el mismo orden)
shuf --random-source=<(yes 2026) /tmp/t2_lista.txt > $DIR/orden.txt
if [ "$1" = "lista" ]; then head $DIR/orden.txt; wc -l $DIR/orden.txt; exit; fi

# 3. Correr una por una
TOTAL=$(wc -l < $DIR/orden.txt); i=0
while read ALGO W RTT REP; do
  i=$((i+1))
  N="${ALGO}_w${W,,}_rtt${RTT}_r${REP}"
  if [ -s $DIR/$N.json ] && ! grep -q '"error"' $DIR/$N.json; then
    echo "[$i/$TOTAL] $N ya hecha, la salteo"; continue
  fi
  echo "[$i/$TOTAL] $(date +%H:%M:%S) $N"
  grep MHz /proc/cpuinfo | awk '{print $4}' | tr '\n' ' ' > $DIR/$N.cpu.txt
  free -m | awk '/Mem/{print "\ndisponible_MB", $7}' >> $DIR/$N.cpu.txt
  ./parte1/t2_corrida.sh $ALGO $W $RTT $REP $DIR > /dev/null < /dev/null || echo "   FALLÓ $N"
  sleep 2
done < $DIR/orden.txt
echo "Serie terminada: $(ls $DIR/*.json | wc -l) JSON en $DIR"

