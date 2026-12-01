#!/bin/bash
# Una corrida del T2 con respaldo completo.
# Uso: ./parte1/t2_corrida.sh ALGO W RTT_ms REP CARPETA
# Ej:  ./parte1/t2_corrida.sh reno 64K 50 1 results/t2/prueba2
set -e
ALGO=$1; W=$2; RTT=$3; REP=$4; DIR=$5
N="${ALGO}_w${W,,}_rtt${RTT}_r${REP}"
mkdir -p "$DIR"; cd "$DIR"

# 1. Configurar la red: C = 100 Mbit/s con buffer de 4 MB, y RTT/2 en cada sentido
docker exec r_bn  tc qdisc replace dev eth0 root tbf rate 100mbit burst 15140 limit 4000000
docker exec r_wan tc qdisc replace dev eth0 root netem limit 100000 delay $((RTT/2))ms
docker exec r_wan tc qdisc replace dev eth1 root netem limit 100000 delay $((RTT/2))ms

# 2. Guardar el estado de la red antes de medir
(docker exec r_bn tc -s qdisc show dev eth0; docker exec r_wan tc -s qdisc show) > $N.tc_antes.txt
docker exec cli ping -c 20 -i 0.2 198.18.3.10 > $N.ping.txt

# 3. Arrancar la captura en srv (sin timeout: la cortamos nosotros al final)
docker exec srv pkill -x tcpdump || true
docker exec srv rm -f /tmp/srv.pcap
docker exec -d srv tcpdump -i eth0 -s 100 -U -w /tmp/srv.pcap tcp port 5201
sleep 2

# 4. Medir
docker exec srv pkill -x iperf3 || true
docker exec -d srv iperf3 -s -1 -J -i 0.5
sleep 1
docker exec cli iperf3 -c 198.18.3.10 -R -C $ALGO -w $W -t 20 -O 3 -i 0.5 -J --get-server-output > $N.json

# 5. Estado después, cerrar la captura y traerla
(docker exec r_bn tc -s qdisc show dev eth0; docker exec r_wan tc -s qdisc show) > $N.tc_despues.txt
sleep 1
docker exec srv pkill -INT -x tcpdump
sleep 1
docker cp -q srv:/tmp/srv.pcap $N.pcap
ls -lh $N.*
