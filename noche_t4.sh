#!/bin/bash
# T4 - Corridas oficiales de una noche, sin intervencion.
#
# Uso (desde ~/tf-trafico):
#     chmod +x noche_t4.sh
#     nohup ./noche_t4.sh > results/noche_t4.out 2>&1 &
#     tail -f results/noche_t4.out          # para mirar como va (Ctrl+C solo deja de mirar)
#
# Hace, en orden:
#   1. levanta los contenedores (si estan apagados);
#   2. muestra la direccion IP de cada interfaz de los routers;
#   3. corre las dos series del T4 (rtt20 y rtt100, 72 corridas, ~89 min)
#      con systemd-inhibit para que la notebook no se suspenda;
#   4. cuenta corridas terminadas y errores;
#   5. guarda una copia comprimida de los resultados del T3 y el T4.
# Si se corta, se vuelve a lanzar igual: el runner saltea lo que ya esta hecho.

cd ~/tf-trafico || exit 1
inicio=$(date '+%Y-%m-%d %H:%M:%S')
echo "=== noche T4: inicio $inicio ==="

echo "--- 1. contenedores"
docker compose up -d
sleep 3

echo "--- 2. interfaces de los routers"
docker exec r_wan ip -br addr
docker exec r_bn ip -br addr

echo "--- 3. corridas oficiales del T4"
systemd-inhibit --what=idle:sleep --why="Corridas del T4" \
    python3 -u correr_t4.py todo 2>&1 | tee results/log_t4.txt

echo "--- 4. resumen"
terminadas=$(find results/t4 -name meta.json | wc -l)
errores=$(grep -c -E "ERROR|FALLO" results/log_t4.txt)
echo "corridas con meta.json: $terminadas de 72"
echo "lineas con ERROR o FALLO: $errores"
grep -E "ERROR|FALLO" results/log_t4.txt

echo "--- 5. copia de seguridad"
copia=~/tf_resultados_$(date '+%Y-%m-%d').tar.gz
tar czf "$copia" results *.py *.sh compose.yaml
ls -lh "$copia"

echo "=== noche T4: inicio $inicio, fin $(date '+%Y-%m-%d %H:%M:%S') ==="
