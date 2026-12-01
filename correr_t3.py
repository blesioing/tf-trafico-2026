#!/usr/bin/env python3
"""T3 - Runner de las corridas oficiales (tamano del buffer).

Uso:
    python3 correr_t3.py un_flujo            # 36 corridas: Reno y Cubic x 6 b x 3 rep
    python3 correr_t3.py n_flujos            # 24 corridas: Reno, N = 4 y 16 x 4 b x 3 rep
    python3 correr_t3.py todo                # las dos series, una despues de la otra
    python3 correr_t3.py pacing              # 36 corridas como un_flujo, con fq (pacing) en srv
    python3 correr_t3.py un_flujo --corta    # prueba rapida: 10 s por corrida, otra carpeta

Cada corrida queda en results/t3/<serie>/<nombre>/ con:
    meta.json    parametros, hora, maquina, CPU de cada contenedor, errores
    iperf.json   salida de iperf3 -J --get-server-output (goodput y ventana)
    cola.txt     sonda de la cola del tbf cada ~50 ms
    t0.txt       instante exacto de inicio de iperf3
    tc_antes.json / tc_despues.json   estado de tc en r_bn y r_wan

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

# --- parametros fijos del T3 ----------------------------------------------
C_MBIT = 100
RTT0 = 0.020                         # s, 10 ms por sentido en r_wan
BDP = C_MBIT * 1e6 * RTT0 / 8        # 250 000 B
BURST = 3028                         # 2 tramas
SRV_IP = "198.18.3.10"
CONTENEDORES = ["cli", "r_wan", "r_bn", "srv"]
REPETICIONES = 3
PAUSA = 2                            # s entre corridas
OMIT = 3

SERIES = {
    "un_flujo": [dict(alg=a, n=1, b=b) for a in ("reno", "cubic")
                 for b in (0.05, 0.1, 0.25, 0.5, 1, 2)],
    "n_flujos": [dict(alg="reno", n=n, b=b) for n in (4, 16)
                 for b in (0.1, 0.25, 0.5, 1)],
}
# Serie con pacing: mismas corridas que un_flujo, pero srv sale por una cola fq.
# Con fq, Linux espacia los paquetes de cada conexion segun su pacing_rate
# (~1,2 cwnd/srtt) en vez de mandarlos en rafagas.
SERIES["pacing"] = [dict(p, pacing=True) for p in SERIES["un_flujo"]]


def sh(cmd, **kw):
    """Corre un comando y devuelve su salida como texto."""
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw).stdout.strip()


def dex(cont, cmd):
    return sh(f"docker exec {cont} {cmd}")


def nombre_corrida(p, rep):
    base = p["alg"] if p["n"] == 1 else f"{p['alg']}_N{p['n']}"
    return f"{base}_b{p['b']}_r{rep}"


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


def estado_tc():
    return {"srv": json.loads(dex("srv", "tc -s -j qdisc show dev eth0") or "[]"),
            "r_bn": json.loads(dex("r_bn", "tc -s -j qdisc show dev eth0") or "[]"),
            "r_wan_eth0": json.loads(dex("r_wan", "tc -s -j qdisc show dev eth0") or "[]"),
            "r_wan_eth1": json.loads(dex("r_wan", "tc -s -j qdisc show dev eth1") or "[]")}


def maquina():
    leer = lambda r: sh(f"cat {r} 2>/dev/null")
    return {"kernel": sh("uname -r"),
            "docker": sh("docker --version"),
            "governor": leer("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
            "epp": leer("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"),
            "boost": leer("/sys/devices/system/cpu/cpufreq/boost"),
            "algoritmos_srv": dex("srv", "sysctl -n net.ipv4.tcp_available_congestion_control")}


def preparar_red():
    """RTT fijo de 20 ms en r_wan; se deja igual para toda la serie."""
    for dev in ("eth0", "eth1"):
        dex("r_wan", f"tc qdisc replace dev {dev} root netem delay 10ms limit 10000")


def una_corrida(dirc, p, rep, dur):
    dirc.mkdir(parents=True, exist_ok=True)
    limit = round(p["b"] * BDP)
    meta = {"serie_param": p, "rep": rep, "pacing_fq_srv": p.get("pacing", False), "limit_B": limit, "burst_B": BURST,
            "C_mbit": C_MBIT, "rtt0_ms": RTT0 * 1000, "duracion_s": dur, "omit_s": OMIT,
            "inicio": datetime.now().isoformat(timespec="seconds"), "maquina": maquina(),
            "error": None}

    # cuello de botella: replace reinicia la cola y los contadores
    dex("r_bn", f"tc qdisc replace dev eth0 root tbf rate {C_MBIT}mbit burst {BURST} limit {limit}")

    # servidor iperf3 nuevo en JSON, informe cada 0,1 s
    dex("srv", "pkill -x iperf3")
    time.sleep(0.3)
    sh("docker exec -d srv iperf3 -s -J -i 0.1")
    time.sleep(0.5)

    (dirc / "tc_antes.json").write_text(json.dumps(estado_tc()))
    cpu0 = cpu_usec()

    # sonda de cola: corre sola dentro de r_bn el tiempo de la corrida + 3 s
    t_sonda = dur + OMIT + 3
    sonda_cmd = ("docker exec r_bn sh -c 'end=$(($(date +%s)+" + str(t_sonda) + ")); "
                 "while [ $(date +%s) -lt $end ]; do echo \"$(date +%s.%N) "
                 "$(tc -s -j qdisc show dev eth0)\"; sleep 0.05; done'")
    with open(dirc / "cola.txt", "w") as f_cola:
        sonda = subprocess.Popen(sonda_cmd, shell=True, stdout=f_cola)

        cmd = (f"docker exec cli iperf3 -c {SRV_IP} -R -C {p['alg']} -t {dur} -O {OMIT} "
               f"-i 0.1 -J --get-server-output")
        if p["n"] > 1:
            cmd += f" -P {p['n']}"
        (dirc / "t0.txt").write_text(f"{time.time():.6f}")
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        (dirc / "iperf.json").write_text(r.stdout)
        sonda.wait()

    cpu1 = cpu_usec()
    (dirc / "tc_despues.json").write_text(json.dumps(estado_tc()))
    meta["cpu_usec"] = {c: (cpu1[c] - cpu0[c]) if cpu0[c] is not None and cpu1[c] is not None
                        else None for c in CONTENEDORES}
    meta["fin"] = datetime.now().isoformat(timespec="seconds")

    # chequeos de cordura: que iperf3 haya terminado y traiga resultados
    try:
        j = json.loads(r.stdout)
        if "error" in j:
            meta["error"] = j["error"]
        else:
            meta["goodput_mbit"] = round(j["end"]["sum_received"]["bits_per_second"] / 1e6, 3)
    except (json.JSONDecodeError, KeyError) as e:
        meta["error"] = f"salida de iperf3 ilegible: {e}; stderr: {r.stderr[-300:]}"

    (dirc / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return meta


def correr_serie(serie, corta):
    raiz = Path("results") / ("t3_corta" if corta else "t3") / serie
    dur = 10 if corta else 60
    corridas = [(p, rep) for p in SERIES[serie] for rep in range(1, REPETICIONES + 1)]
    # orden aleatorio reproducible: la semilla sale del nombre de la serie
    random.Random(zlib.crc32(serie.encode())).shuffle(corridas)
    (raiz).mkdir(parents=True, exist_ok=True)
    (raiz / "orden.txt").write_text("\n".join(nombre_corrida(p, r) for p, r in corridas) + "\n")

    preparar_red()
    pacing = serie == "pacing"
    if pacing:
        dex("srv", "tc qdisc replace dev eth0 root fq")
        print("pacing: fq instalado en srv eth0 ->", dex("srv", "tc qdisc show dev eth0"))
    try:
        _correr_lista(raiz, corridas, dur)
    finally:
        if pacing:  # dejar srv como estaba aunque la serie se corte
            dex("srv", "tc qdisc del dev eth0 root")
            print("pacing: fq quitado de srv")


def _correr_lista(raiz, corridas, dur):
    total = len(corridas)
    for i, (p, rep) in enumerate(corridas, 1):
        nombre = nombre_corrida(p, rep)
        dirc = raiz / nombre
        if (dirc / "meta.json").exists():
            print(f"[{i:2}/{total}] {nombre:22} ya estaba, se saltea")
            continue
        print(f"[{i:2}/{total}] {nombre:22} limit = {round(p['b']*BDP):>6} B ...", end=" ", flush=True)
        try:
            meta = una_corrida(dirc, p, rep, dur)
            if meta["error"]:
                print(f"ERROR: {meta['error']}")
            else:
                print(f"{meta['goodput_mbit']:.2f} Mbit/s")
        except Exception as e:  # una corrida fallida no frena la serie
            print(f"FALLO: {e}")
            (dirc / "fallo.txt").write_text(repr(e))
        time.sleep(PAUSA)


def main():
    ap = argparse.ArgumentParser(description="Runner del T3 (tamano del buffer)")
    ap.add_argument("serie", choices=["un_flujo", "n_flujos", "pacing", "todo"])
    ap.add_argument("--corta", action="store_true", help="10 s por corrida, en results/t3_corta")
    a = ap.parse_args()
    series = ["un_flujo", "n_flujos"] if a.serie == "todo" else [a.serie]
    t = time.time()
    for s in series:
        print(f"=== serie {s} ===")
        correr_serie(s, a.corta)
    print(f"terminado en {(time.time() - t) / 60:.1f} min")


if __name__ == "__main__":
    main()
