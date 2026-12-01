#!/usr/bin/env bash
# Corre sin supervisión la H5 (balanceo con HAProxy) en jesiblesio:
#   0) prepara la máquina, reconstruye la imagen (agrega HAProxy) y levanta el perfil h5
#   1) dos corridas de prueba de 20 s (K=4 central y K=2 random(2) con ρ=0,9);
#      si alguna falla, se detiene sin lanzar la serie
#   2) serie completa: 40 corridas (~1 h 40 min)
# Todo queda en results/correr_todo_h5_<fecha>.log. Uso:  ./correr_todo_h5.sh
set -u
cd "$(dirname "$0")"

if [ -z "${TF_INHIBIDO:-}" ]; then
  exec env TF_INHIBIDO=1 systemd-inhibit --what=sleep:idle --who=tf-p2 \
       --why="corridas H5" "$0" "$@"
fi

mkdir -p results
LOG="results/correr_todo_h5_$(date +%F_%H%M).log"
exec > >(tee -a "$LOG") 2>&1
paso() { echo; echo "=== $(date +%H:%M:%S) $* ==="; }
abortar() { echo; echo "*** DETENIDO: $* ***"; echo "Log completo en $LOG"; exit 1; }
COMPOSE="docker compose -f compose.http.yaml --env-file .env.jesiblesio --profile h5"

paso "0. Preparación"
otros=$(docker ps --format '{{.Names}}' | grep -vxE 'cli|r_wan|r_bn|api[1-4]|lb' || true)
if [ -n "$otros" ]; then
  echo "Freno contenedores ajenos a la parte 2 (se vuelven a prender con docker start):" $otros
  docker stop $otros >/dev/null
fi
powerprofilesctl set performance 2>/dev/null || echo "AVISO: no pude poner el perfil performance"
echo "Perfil de energía: $(powerprofilesctl get 2>/dev/null)"
ac=$(cat /sys/class/power_supply/A*/online 2>/dev/null | head -1)
[ "$ac" = "1" ] || abortar "la notebook no está enchufada"
echo "Enchufada: sí"

echo "Reconstruyo la imagen tf-http (ahora con HAProxy)..."
docker build -q -t tf-http -f Dockerfile.http . || abortar "falló docker build"
MODO=fifo $COMPOSE up -d --force-recreate || abortar "no levantó la red"
sleep 5
for a in 11 12 13 14; do
  docker exec cli curl -s -m 5 "http://198.18.3.$a:8000/modo" >/dev/null || abortar "api en 198.18.3.$a no responde"
done
docker exec lb haproxy -v | head -1 || abortar "HAProxy no está en la imagen"
docker ps --format '{{.Names}}: {{.Status}}'

paso "1. Pruebas cortas de H5"
python3 correr_http.py h5 prueba || abortar "falló el runner en la prueba"
python3 - <<'PY' || abortar "alguna prueba de H5 no pasó los chequeos (ver results/h5/prueba)"
import json, glob, sys
bien = True
for p in sorted(glob.glob("results/h5/prueba/*/meta.json")):
    m = json.load(open(p))
    print(m["nombre"])
    for k, v in m.get("chequeos", {}).items():
        print(f"  {k}: {'OK' if v['ok'] else 'FALLA'} ({v['valor']})")
    if "excepcion" in m:
        print("  excepción:", m["excepcion"])
    bien &= bool(m.get("ok"))
sys.exit(0 if bien else 1)
PY

paso "2. Serie completa de H5 (~100 min, fin estimado $(date -d '+105 min' +%H:%M))"
python3 correr_http.py h5 lista | tail -5
python3 correr_http.py h5 correr

paso "Resumen"
python3 - <<'PY'
import json, glob
metas = sorted(glob.glob("results/h5/serie1/*/meta.json"))
mal, altas = [], []
for p in metas:
    m = json.load(open(p))
    if not m.get("ok"):
        mal.append((m["nombre"], m.get("excepcion") or [k for k, v in m.get("chequeos", {}).items() if not v["ok"]]))
    if m.get("carga_alta"):
        altas.append(m["nombre"])
print(f"Corridas H5 con meta.json: {len(metas)} de 40; con problemas: {len(mal)}")
for n, motivo in mal:
    print("  ", n, motivo)
print("Arrancaron con CPU ajenas ocupadas (> 5 %):", altas or "ninguna")
PY
echo "Terminado. Log en $LOG"
