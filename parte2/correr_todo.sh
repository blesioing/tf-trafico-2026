#!/usr/bin/env bash
# Corre sin supervisión todo lo que hoy está listo de la parte 2 en jesiblesio:
#   0) prepara la máquina (frena otros contenedores, perfil performance, espera carga baja)
#   1) H1 corta (s0 y c0)
#   2) prueba corta de H2 (20 s); si falla, se detiene sin lanzar la serie
#   3) serie completa de H2 (24 corridas, ~55 min)
# Todo queda en results/correr_todo_<fecha>.log. Uso:  ./correr_todo.sh
set -u
cd "$(dirname "$0")"

# Vuelve a lanzarse a sí mismo bajo systemd-inhibit: la notebook no se suspende
# ni por inactividad mientras corre (igual NO hay que cerrar la tapa).
if [ -z "${TF_INHIBIDO:-}" ]; then
  exec env TF_INHIBIDO=1 systemd-inhibit --what=sleep:idle --who=tf-p2 \
       --why="corridas H1c y H2" "$0" "$@"
fi

mkdir -p results
LOG="results/correr_todo_$(date +%F_%H%M).log"
exec > >(tee -a "$LOG") 2>&1
paso() { echo; echo "=== $(date +%H:%M:%S) $* ==="; }
abortar() { echo; echo "*** DETENIDO: $* ***"; echo "Log completo en $LOG"; exit 1; }

paso "0. Preparación"
otros=$(docker ps --format '{{.Names}}' | grep -vxE 'cli|r_wan|r_bn|api1' || true)
if [ -n "$otros" ]; then
  echo "Freno contenedores ajenos a la parte 2 (se vuelven a prender con docker start):" $otros
  docker stop $otros >/dev/null
fi
powerprofilesctl set performance 2>/dev/null || echo "AVISO: no pude poner el perfil performance"
echo "Perfil de energía: $(powerprofilesctl get 2>/dev/null)"
ac=$(cat /sys/class/power_supply/A*/online 2>/dev/null | head -1)
[ "$ac" = "1" ] || abortar "la notebook no está enchufada"
echo "Enchufada: sí"

MODO=fifo docker compose -f compose.http.yaml --env-file .env.jesiblesio up -d || abortar "no levantó la red"
sleep 5
modo=$(docker exec cli curl -s -m 5 http://198.18.3.11:8000/modo) || abortar "api1 no responde"
echo "api1: $modo"

echo "Espero que la carga baje de 0,3 (máximo 5 min)..."
for i in $(seq 60); do
  l=$(cut -d' ' -f1 /proc/loadavg)
  awk "BEGIN{exit !($l < 0.3)}" && break
  sleep 5
done
echo "loadavg: $(cat /proc/loadavg)"

paso "1. H1 corta"
python3 correr_http.py h1c || abortar "falló la H1 corta"

paso "2. Prueba corta de H2"
python3 correr_http.py h2 prueba || abortar "falló el runner en la prueba"
python3 - <<'PY' || abortar "la prueba de H2 no pasó los chequeos (ver meta.json de results/h2/prueba)"
import json, sys
m = json.load(open("results/h2/prueba/h2_exp_rho0.7_r1/meta.json"))
for k, v in m.get("chequeos", {}).items():
    print(f"  {k}: {'OK' if v['ok'] else 'FALLA'} ({v['valor']})")
if "excepcion" in m:
    print("  excepción:", m["excepcion"])
sys.exit(0 if m.get("ok") else 1)
PY

paso "3. Serie completa de H2 (~55 min, fin estimado $(date -d '+60 min' +%H:%M))"
python3 correr_http.py h2 lista | tail -2
python3 correr_http.py h2 correr

paso "Resumen"
python3 - <<'PY'
import json, glob
metas = sorted(glob.glob("results/h2/serie1/*/meta.json"))
mal = []
for p in metas:
    m = json.load(open(p))
    if not m.get("ok"):
        fallas = [k for k, v in m.get("chequeos", {}).items() if not v["ok"]]
        mal.append((m["nombre"], m.get("excepcion") or fallas))
print(f"Corridas H2 con meta.json: {len(metas)} de 24; con problemas: {len(mal)}")
for n, motivo in mal:
    print("  ", n, motivo)
altas = [json.load(open(p))["nombre"] for p in metas if json.load(open(p)).get("carga_alta")]
print("Arrancaron con carga alta:", altas or "ninguna")
PY
echo "Terminado. Log en $LOG"
