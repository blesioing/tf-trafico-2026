#!/usr/bin/env python3
"""T4 - Runner de las corridas oficiales (perdida aleatoria).

Uso:
    python3 correr_t4.py rtt20             # 36 corridas: Reno y Cubic x 6 valores de p x 3 rep, RTT 20 ms
    python3 correr_t4.py rtt100            # 36 corridas, RTT 100 ms
    python3 correr_t4.py todo              # las dos series, una despues de la otra
    python3 correr_t4.py todo --corta      # prueba: 10 s por corrida y 1 repeticion, en otra carpeta

Cada corrida queda en results/t4/<serie>/<nombre>/ con:
    meta.json    parametros, hora, maquina, CPU de cada contenedor, errores
    iperf.json   salida de iperf3 -J --get-server-output (goodput y ventana)
    cola.txt     sonda de la cola del tbf cada ~50 ms
    t0.txt       instante exacto de inicio de iperf3
    tc_antes.json / tc_despues.json   estado de tc (netem de r_wan incluido: drops = perdidas)

Si una corrida ya tiene meta.json se saltea: si la maquina se corta, se vuelve
a lanzar el mismo comando y sigue donde quedo. El runner no analiza nada.
"""
import argparse
import json
import random
import subprocess
import time
import zlib
from datetime import datetime
from pathlib import Path

# --- parametros fijos del T4 ----------------------------------------------
C_MBIT = 100
BURST = 3028                         # 2 tramas, igual que en el T3
SRV_IP = "198.18.3.10"
CONTENEDORES = ["cli", "r_wan", "r_bn", "srv"]
PAUSA = 2                            # s entre corridas
OMIT = 3
PERDIDAS = (0.01, 0.1, 0.5, 1, 2, 5)  # %

SERIES = {f"rtt{r}": [dict(alg=a, rtt=r, p=p) for a in ("reno", "cubic") for p in PERDIDAS]
          for r in (20, 100)}


def bdp(rtt_ms):
    """BDP en bytes: el buffer del tbf es igual al BDP (b = 1)."""
    return round(C_MBIT * 1e6 * rtt_ms / 1000 / 8)


def duracion(p, corta):
    if corta:
        return 10
    # con RTT 100 ms y p = 0,01 % hay ~1 perdida cada 8 s: se alarga la corrida
    return 120 if (p["rtt"] == 100 and p["p"] == 0.01) else 60


# Interfaces de cada router, buscadas por su direccion IP y no por el nombre:
# Docker no garantiza que eth0/eth1 queden en el mismo orden al recrear los
# contenedores. Se completan al empezar cada serie (detectar_interfaces).
IF = {}


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw).stdout.strip()


def dex(cont, cmd):
    return sh(f"docker exec {cont} {cmd}")


def nombre_corrida(p, rep):
    return f"{p['alg']}_p{p['p']}_r{rep}"


def cpu_usec():
    """CPU consumida por cada contenedor (cgroup v2), en microsegundos."""
    res = {}
    for c in CONTENEDORES:
        cid = sh(f"docker inspect -f '{{{{.Id}}}}' {c}")
        for ruta in (f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/cpu.stat",
                     f"/sys/fs/cgroup/docker/{cid}/cpu.stat"):
            try:
                for linea in Path(ruta).read_text().splitlines():
                    k, v = linea.split()
                    if k == "usage_usec":
                        res[c] = int(v)
                break
            except OSError:
                continue
        else:
            res[c] = None
    return res


def interfaz(cont, red):
    """Nombre de la interfaz de cont que tiene una direccion en la red dada (p. ej. '198.18.1.')."""
    for linea in dex(cont, "ip -o -4 addr show").splitlines():
        partes = linea.split()
        if any(x.startswith(red) for x in partes):
            return partes[1]
    raise RuntimeError(f"{cont} no tiene interfaz en {red}0/24")


def detectar_interfaces():
    IF["wan_cli"] = interfaz("r_wan", "198.18.1.")   # r_wan hacia cli: sentido de los datos
    IF["wan_core"] = interfaz("r_wan", "198.18.2.")  # r_wan hacia r_bn: sentido de los ACKs
    IF["bn_cli"] = interfaz("r_bn", "198.18.2.")     # r_bn hacia r_wan/cli: cuello de botella
    print(f"interfaces: r_wan hacia cli = {IF['wan_cli']}, r_wan hacia r_bn = {IF['wan_core']}, "
          f"r_bn hacia cli = {IF['bn_cli']}")


def estado_tc():
    return {"r_bn": json.loads(dex("r_bn", f"tc -s -j qdisc show dev {IF['bn_cli']}") or "[]"),
            "r_wan_hacia_cli": json.loads(dex("r_wan", f"tc -s -j qdisc show dev {IF['wan_cli']}") or "[]"),
            "r_wan_hacia_bn": json.loads(dex("r_wan", f"tc -s -j qdisc show dev {IF['wan_core']}") or "[]")}


def maquina():
    leer = lambda r: sh(f"cat {r} 2>/dev/null")
    return {"kernel": sh("uname -r"),
            "docker": sh("docker --version"),
            "governor": leer("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
            "epp": leer("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"),
            "boost": leer("/sys/devices/system/cpu/cpufreq/boost"),
            "algoritmos_srv": dex("srv", "sysctl -n net.ipv4.tcp_available_congestion_control")}


def poner_netem(rtt, perdida):
    """RTT/2 en cada sentido; la perdida solo hacia cli (sentido de los datos)."""
    medio = f"{rtt / 2:g}ms"
    loss = f" loss {perdida}%" if perdida else ""
    dex("r_wan", f"tc qdisc replace dev {IF['wan_cli']} root netem delay {medio} limit 10000{loss}")
    dex("r_wan", f"tc qdisc replace dev {IF['wan_core']} root netem delay {medio} limit 10000")


def una_corrida(dirc, p, rep, dur):
    dirc.mkdir(parents=True, exist_ok=True)
    limit = bdp(p["rtt"])
    meta = {"serie_param": p, "rep": rep, "rtt_ms": p["rtt"], "loss_pct": p["p"],
            "limit_B": limit, "burst_B": BURST, "C_mbit": C_MBIT, "duracion_s": dur,
            "omit_s": OMIT, "inicio": datetime.now().isoformat(timespec="seconds"),
            "maquina": maquina(), "interfaces": dict(IF), "error": None}

    # red de esta corrida: replace reinicia colas y contadores
    poner_netem(p["rtt"], p["p"])
    dex("r_bn", f"tc qdisc replace dev {IF['bn_cli']} root tbf rate {C_MBIT}mbit burst {BURST} limit {limit}")

    dex("srv", "pkill -x iperf3")
    time.sleep(0.3)
    sh("docker exec -d srv iperf3 -s -J -i 0.1")
    time.sleep(0.5)

    (dirc / "tc_antes.json").write_text(json.dumps(estado_tc()))
    cpu0 = cpu_usec()

    t_sonda = dur + OMIT + 3
    sonda_cmd = ("docker exec r_bn sh -c 'end=$(($(date +%s)+" + str(t_sonda) + ")); "
                 "while [ $(date +%s) -lt $end ]; do echo \"$(date +%s.%N) "
                 "$(tc -s -j qdisc show dev " + IF["bn_cli"] + ")\"; sleep 0.05; done'")
    with open(dirc / "cola.txt", "w") as f_cola:
        sonda = subprocess.Popen(sonda_cmd, shell=True, stdout=f_cola)
        cmd = (f"docker exec cli iperf3 -c {SRV_IP} -R -C {p['alg']} -t {dur} -O {OMIT} "
               f"-i 0.1 -J --get-server-output")
        (dirc / "t0.txt").write_text(f"{time.time():.6f}")
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        (dirc / "iperf.json").write_text(r.stdout)
        sonda.wait()

    cpu1 = cpu_usec()
    (dirc / "tc_despues.json").write_text(json.dumps(estado_tc()))
    meta["cpu_usec"] = {c: (cpu1[c] - cpu0[c]) if cpu0[c] is not None and cpu1[c] is not None
                        else None for c in CONTENEDORES}
    meta["fin"] = datetime.now().isoformat(timespec="seconds")

    try:
        j = json.loads(r.stdout)
        if "error" in j:
            meta["error"] = j["error"]
        else:
            meta["goodput_mbit"] = round(j["end"]["sum_received"]["bits_per_second"] / 1e6, 3)
            meta["retransmisiones"] = j["end"]["sum_sent"].get("retransmits")
            # chequeo de cordura: nada puede pasar mas rapido que eta*C por el tbf
            if meta["goodput_mbit"] > 1.01 * (1448 / 1514) * C_MBIT:
                meta["error"] = (f"goodput {meta['goodput_mbit']} Mbit/s mayor que eta*C: "
                                 "el trafico no paso por el tbf")
    except (json.JSONDecodeError, KeyError) as e:
        meta["error"] = f"salida de iperf3 ilegible: {e}; stderr: {r.stderr[-300:]}"

    (dirc / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return meta


def correr_serie(serie, corta):
    raiz = Path("results") / ("t4_corta" if corta else "t4") / serie
    reps = 1 if corta else 3
    corridas = [(p, rep) for p in SERIES[serie] for rep in range(1, reps + 1)]
    random.Random(zlib.crc32(serie.encode())).shuffle(corridas)   # orden aleatorio reproducible
    raiz.mkdir(parents=True, exist_ok=True)
    (raiz / "orden.txt").write_text("\n".join(nombre_corrida(p, r) for p, r in corridas) + "\n")

    detectar_interfaces()
    total = len(corridas)
    try:
        for i, (p, rep) in enumerate(corridas, 1):
            nombre = nombre_corrida(p, rep)
            dirc = raiz / nombre
            if (dirc / "meta.json").exists():
                print(f"[{i:2}/{total}] {nombre:20} ya estaba, se saltea")
                continue
            dur = duracion(p, corta)
            print(f"[{i:2}/{total}] {nombre:20} RTT {p['rtt']:>3} ms  p = {p['p']:>5} %  {dur:>3} s ...",
                  end=" ", flush=True)
            try:
                meta = una_corrida(dirc, p, rep, dur)
                if meta["error"]:
                    print(f"ERROR: {meta['error']}")
                else:
                    print(f"{meta['goodput_mbit']:7.2f} Mbit/s  retrans {meta['retransmisiones']}")
            except Exception as e:  # una corrida fallida no frena la serie
                print(f"FALLO: {e}")
                (dirc / "fallo.txt").write_text(repr(e))
            time.sleep(PAUSA)
    finally:
        poner_netem(20, 0)   # deja la red sin perdida, con el RTT del T3
        print("netem de r_wan vuelto a RTT 20 ms sin perdida")


def main():
    ap = argparse.ArgumentParser(description="Runner del T4 (perdida aleatoria)")
    ap.add_argument("serie", choices=["rtt20", "rtt100", "todo"])
    ap.add_argument("--corta", action="store_true", help="10 s y 1 repeticion, en results/t4_corta")
    a = ap.parse_args()
    series = ["rtt20", "rtt100"] if a.serie == "todo" else [a.serie]
    t = time.time()
    for s in series:
        print(f"=== serie {s} ===")
        correr_serie(s, a.corta)
    print(f"terminado en {(time.time() - t) / 60:.1f} min")


if __name__ == "__main__":
    main()
