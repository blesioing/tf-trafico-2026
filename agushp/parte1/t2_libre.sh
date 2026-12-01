#!/bin/bash
# Una corrida del T2b: ventana libre, buffer del tbf = BDP.
# Uso: ./parte1/t2_libre.sh ALGO RTT_ms REP DURACION_s CARPETA
# Ej:  ./parte1/t2_libre.sh reno 50 1 60 results/t2/prueba_libre
set -e
ALGO=$1; RTT=$2; REP=$3; DUR=$4; DIR=$5
N="${ALGO}_rtt${RTT}_r${REP}"
B=$((100000000 / 8 * RTT / 1000))          # BDP en bytes = C·RTT
mkdir -p "$DIR"; cd "$DIR"

# 1. Red: C = 100 Mbit/s con buffer B = BDP, y RTT/2 por sentido
docker exec r_bn  tc qdisc replace dev eth0 root tbf rate 100mbit burst 15140 limit $B
docker exec r_wan tc qdisc replace dev eth0 root netem limit 100000 delay $((RTT/2))ms
docker exec r_wan tc qdisc replace dev eth1 root netem limit 100000 delay $((RTT/2))ms
docker exec srv ip tcp_metrics flush all
(docker exec r_bn tc -s qdisc show dev eth0; docker exec r_wan tc -s qdisc show) > $N.tc_antes.txt
docker exec cli ping -c 20 -i 0.2 198.18.3.10 > $N.ping.txt

# 2. Muestrear la cola del tbf cada 100 ms (hasta que aparezca /tmp/stop)
docker exec r_bn sh -c 'rm -f /tmp/stop /tmp/cola.txt'
docker exec -d r_bn sh -c 'while [ ! -f /tmp/stop ]; do echo "$(date +%s.%N) $(tc -s -j qdisc show dev eth0)"; sleep 0.1; done > /tmp/cola.txt'

# 3. Captura en srv (solo cabeceras)
docker exec srv pkill -x tcpdump || true
docker exec srv rm -f /tmp/srv.pcap
docker exec -d srv tcpdump -i eth0 -s 100 -U -w /tmp/srv.pcap tcp port 5201
sleep 2

# 4. Medir, SIN -w
docker exec srv pkill -x iperf3 || true
docker exec -d srv iperf3 -s -1 -J -i 0.5
sleep 1
docker exec cli iperf3 -c 198.18.3.10 -R -C $ALGO -t $DUR -O 5 -i 0.5 -J --get-server-output > $N.json

# 5. Cerrar todo y traer los archivos
(docker exec r_bn tc -s qdisc show dev eth0; docker exec r_wan tc -s qdisc show) > $N.tc_despues.txt
docker exec r_bn touch /tmp/stop
docker exec srv pkill -INT -x tcpdump
sleep 1
docker cp -q r_bn:/tmp/cola.txt $N.cola.txt
docker cp -q srv:/tmp/srv.pcap $N.pcap
ls -lh $N.*
