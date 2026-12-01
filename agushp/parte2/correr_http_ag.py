#!/usr/bin/env python3
"""Runner de H1, H3 y H4 (integrante 2, máquina AgusHP).

  python3 parte2/correr_http_ag.py h1 lista        muestra las corridas en el orden en que se harán
  python3 parte2/correr_http_ag.py h1 prueba       una corrida corta para probar la cadena
  python3 parte2/correr_http_ag.py h1              corre la serie completa (saltea las ya hechas)
  (igual con h3 y h4)

Lanzar desde el núcleo del host y sin dejar que la máquina se suspenda:
  systemd-inhibit --what=sleep:idle taskset -c 0,2 python3 parte2/correr_http_ag.py h3 | tee -a results/h3/serie.log

Una carpeta por corrida: results/<exp>/<serie>/<corrida>/ con
  meta.json         parámetros, semilla, máquina, límites de CPU, chequeos (se escribe al final)
  pedidos.csv       una fila por pedido (lo escribe el generador desde cli)
  pedidos_gen.json  resumen del generador (atraso de los envíos, ventana medida)
  cpu_muestras.csv  cpu.stat de api1, cli y routers cada 0,1 s (leído desde el host)
  tc_antes.txt / tc_despues.txt, y cola.txt en H4 (backlog del tbf cada 100 ms)

El runner no analiza: solo corre y guarda. El análisis es analizar_http_ag.py.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

# Raíz del repo: la carpeta que tiene compose.http.yaml (este archivo puede estar en
# la raíz o en parte2/). Se agrega al path para importar analisis_comun, maquina y sim.
RAIZ = Path(__file__).resolve().parent
if not (RAIZ / "compose.http.yaml").exists():
    RAIZ = RAIZ.parent
sys.path.insert(0, str(RAIZ))

from analisis_comun import semilla, ruta_cgroup, leer_cpu_stat, leer_cpu_max  # noqa: E402
from maquina import specs_maquina, limites_contenedor  # noqa: E402

RES = RAIZ / "results"
ENV = os.environ.get("TF_ENV", str(RAIZ / "agushp.env"))
COMPOSE = ["docker", "compose", "--env-file", ENV, "-f", str(RAIZ / "compose.http.yaml")]
CONTENEDORES = ["api1", "cli", "r_bn", "r_wan"]
ETA = 1448 / 1514
H_RESP = 200            # bytes aprox. de cabeceras HTTP de cada respuesta (para fijar E[R] en H4)
C_H4 = 25e6             # bit/s del tbf en H4
E_D = 0.020             # E[D] en H3 y H4 (máquina chica: 20 ms)


# ================================================================ diseño de las series
def serie_h1():
    c = []
    for modo in ("fifo", "ps"):
        for D in (0, 1, 2, 5, 10, 20):
            for rep in (1, 2, 3):
                c.append(dict(exp="h1", serie="base", modo=modo, D_ms=D, cupo=100, rep=rep))
    for cupo in (50, 25):
        for D in (1, 2, 5, 10, 20):
            for rep in (1, 2, 3):
                c.append(dict(exp="h1", serie="cupo", modo="fifo", D_ms=D, cupo=cupo, rep=rep))
    for x in c:
        x["nombre"] = f"{x['modo']}_d{x['D_ms']}_q{x['cupo']}_r{x['rep']}"
        # Ventana medida de al menos ~15 s (con D chico, 2000 pedidos duran 1-2 s y la CPU
        # del cgroup, muestreada cada 0,1 s, quedaría mal resuelta), y como máximo ~40 s.
        pared = x["D_ms"] / 1000 / (x["cupo"] / 100) + 0.001
        n = max(2000, 15 / pared)
        if n * pared > 45:
            n = max(300, 40 / pared)
        x["n"] = int(n)
    return c


def serie_h3():
    c = []
    for rho in (0.5, 0.7, 0.9):
        for dist in ("det", "exp", "h2"):
            for rep in (1, 2):
                c.append(dict(exp="h3", serie="serie1", modo="ps", rho=rho, dist=dist, rep=rep,
                              dur=120, calent=10, nombre=f"ps_{dist}_rho{rho}_r{rep}"))
    return c


def serie_h4():
    c = []
    for rc in (0.5, 0.7):
        for rr in (0.5, 0.7):
            for rep in (1, 2):
                c.append(dict(exp="h4", serie="serie1", modo="fifo", rho_cpu=rc, rho_red=rr,
                              dist="exp", rep=rep, dur=120, calent=10,
                              nombre=f"cpu{rc}_red{rr}_r{rep}"))
    return c


SERIES = {"h1": serie_h1, "h3": serie_h3, "h4": serie_h4}


# ================================================================ utilidades
def sh(*args, check=True, **kw):
    r = subprocess.run(args, capture_output=True, text=True, **kw)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(args)}\n{r.stderr.strip()}")
    return r.stdout


def dexec(cont, *args, check=True):
    return sh("docker", "exec", cont, *args, check=check)


def parametros_h1():
    p = RES / "h1" / "analisis" / "parametros.json"
    if not p.exists():
        return None
    return json.loads(p.read_text())


def interfaz(cont, ip):
    for linea in dexec(cont, "ip", "-o", "-4", "addr", "show").splitlines():
        partes = linea.split()
        if any(x.startswith(ip + "/") for x in partes):
            return partes[1]
    raise RuntimeError(f"{cont}: no encuentro la interfaz de {ip}")


def limpiar_tc():
    for cont in ("r_bn", "r_wan"):
        for dev in dexec(cont, "ls", "/sys/class/net").split():
            if dev != "lo":
                dexec(cont, "tc", "qdisc", "del", "dev", dev, "root", check=False)


def poner_tbf(rate_bps, limit_bytes):
    dev = interfaz("r_bn", "198.18.2.3")         # salida de r_bn hacia el cliente
    dexec("r_bn", "tc", "qdisc", "replace", "dev", dev, "root", "tbf",
          "rate", f"{int(rate_bps)}bit", "burst", "15140", "limit", str(int(limit_bytes)))
    return dev


def tc_estado():
    return "".join(f"== {c}\n" + dexec(c, "tc", "-s", "qdisc", "show", check=False)
                   for c in ("r_bn", "r_wan"))


def modo_actual():
    return dexec("api1", "printenv", "MODO", check=False).strip()


def asegurar_modo(modo):
    if modo_actual() == modo:
        return False
    env = dict(os.environ, MODO=modo)
    subprocess.run(COMPOSE + ["up", "-d", "--force-recreate", "api1"], env=env, check=True,
                   capture_output=True)
    for _ in range(60):
        r = subprocess.run(["docker", "exec", "cli", "python3", "-c",
                            "import urllib.request,sys;print(urllib.request.urlopen("
                            "'http://198.18.3.10:8000/salud',timeout=1).read().decode())"],
                           capture_output=True, text=True)
        if r.returncode == 0 and f'"modo":"{modo}"' in r.stdout.replace(" ", ""):
            return True
        time.sleep(0.5)
    raise RuntimeError(f"api1 no respondió en modo {modo}")


def poner_cupo(cupo_pct):
    q = int(10000 * cupo_pct / 100)
    sh("docker", "update", "--cpu-period", "10000", "--cpu-quota", str(q), "api1")


def ocupacion_cpus(segundos=2.0):
    """Fracción ocupada de cada CPU lógica durante `segundos` (desde /proc/stat)."""
    def leer():
        d = {}
        for linea in Path("/proc/stat").read_text().splitlines():
            if linea.startswith("cpu") and linea[3].isdigit():
                p = linea.split()
                v = list(map(int, p[1:]))
                d[p[0]] = (sum(v), v[3] + v[4])     # total, idle + iowait
        return d
    a = leer(); time.sleep(segundos); b = leer()
    return {k: round(1 - (b[k][1] - a[k][1]) / max(1, b[k][0] - a[k][0]), 3) for k in a}


def chequeo_carga(env):
    """El load average incluye el generador y el servicio de la corrida anterior, así
    que no sirve para detectar carga ajena. Se mira la ocupación real de las CPU
    del servicio y de su hermana, que con el sistema en reposo debe ser ~0."""
    cpus = [f"cpu{env['CPUSET_API']}", f"cpu{env['CPU_HERMANA_LIBRE']}"]
    for intento in range(6):
        occ = ocupacion_cpus()
        malas = {c: occ[c] for c in cpus if occ.get(c, 0) > 0.05}
        if not malas:
            return occ, True
        print(f"   ! CPU del servicio ocupadas {malas}; espero 10 s (intento {intento + 1})")
        time.sleep(10)
    return occ, False


def leer_env():
    d = {}
    for linea in Path(ENV).read_text().splitlines():
        linea = linea.split("#", 1)[0].strip()
        if "=" in linea:
            k, v = linea.split("=", 1)
            d[k.strip()] = v.strip()
    return d


class MuestreoCPU(threading.Thread):
    """Lee cpu.stat de cada contenedor cada `dt` s y lo guarda con el instante
    CLOCK_MONOTONIC (el mismo reloj que usan generador y servicio)."""

    def __init__(self, archivo, dt=0.1):
        super().__init__(daemon=True)
        self.rutas = {c: ruta_cgroup(c) for c in CONTENEDORES}
        self.f = open(archivo, "w")
        self.f.write("t_ns,contenedor,usage_usec,nr_periods,nr_throttled,throttled_usec\n")
        self.dt, self.fin = dt, threading.Event()

    def muestra(self):
        t = time.monotonic_ns()
        for c, p in self.rutas.items():
            s = leer_cpu_stat(p)
            self.f.write(f"{t},{c},{s['usage_usec']},{s.get('nr_periods', 0)},"
                         f"{s.get('nr_throttled', 0)},{s.get('throttled_usec', 0)}\n")

    def run(self):
        while not self.fin.is_set():
            self.muestra()
            self.fin.wait(self.dt)
        self.muestra()
        self.f.close()

    def parar(self):
        self.fin.set()
        self.join()


# ================================================================ una corrida
def correr(c, carpeta: Path, params_h1, prueba=False):
    carpeta.mkdir(parents=True, exist_ok=True)
    env = leer_env()
    seed = semilla(f"{c['exp']}/{c['serie']}/{c['nombre']}")
    meta = {"corrida": c, "semilla": seed, "inicio": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reloj": {"monotonic_ns": time.monotonic_ns(), "realtime_ns": time.time_ns()}}

    recreado = asegurar_modo(c["modo"])
    poner_cupo(c.get("cupo", 100))
    limpiar_tc()
    if c["exp"] == "h4":
        meta["tbf"] = {"dev": poner_tbf(C_H4, 5_000_000), "rate_bps": C_H4, "limit": 5_000_000, "burst": 15140}
    if recreado:
        time.sleep(2)

    rel = carpeta.relative_to(RES)
    out_cont = f"/results/{rel}/pedidos.csv"
    gen = ["docker", "exec", "cli", "python3", "/app/generador.py"]

    s0 = None
    if c["exp"] == "h1":
        gen += ["cerrado", "--n", str(c["n"] if not prueba else 200), "--calent-n", "200",
                "--d", str(c["D_ms"] / 1000), "--out", out_cont]
    else:
        if params_h1 is None:
            raise RuntimeError("falta results/h1/analisis/parametros.json: correr H1 y "
                               "analizar_http_ag.py h1 antes que H3/H4")
        s0 = params_h1[f"s0_{c['modo']}_s"]
        bD = params_h1.get(f"b_{c['modo']}", 1.0)
        ES = s0 + bD * E_D                       # modelo de servicio de H1: S = s0 + b·D
        lam = c.get("rho", c.get("rho_cpu")) / ES
        dur = 20 if prueba else c["dur"]
        gen += ["abierto", "--lam", f"{lam:.6f}", "--dur", str(dur), "--calent", str(c["calent"]),
                "--dist", c["dist"], "--media-d", str(E_D), "--seed", str(seed),
                "--conexiones", "300", "--out", out_cont]
        meta["modelo"] = {"E_D": E_D, "s0": s0, "b": bD, "E_S_nominal": ES, "lam": lam}
        if c["exp"] == "h4":
            ER = c["rho_red"] * ETA * C_H4 / (8 * lam) - H_RESP
            gen += ["--r-media", f"{ER:.1f}"]
            meta["modelo"].update(E_R=ER, H_resp=H_RESP, C=C_H4)

    meta["ocupacion_previa"], meta["carga_ok"] = chequeo_carga(env)
    meta["loadavg_previo"] = os.getloadavg()
    meta["maquina"] = specs_maquina()
    meta["limites"] = {k: limites_contenedor(k) for k in CONTENEDORES}
    meta["cpu_max_api1"] = leer_cpu_max(ruta_cgroup("api1"))
    (carpeta / "tc_antes.txt").write_text(tc_estado())

    if c["exp"] == "h4":
        dev = meta["tbf"]["dev"]
        dexec("r_bn", "sh", "-c", "rm -f /tmp/stop /tmp/cola.txt")
        dexec("r_bn", "sh", "-c", "nohup sh -c 'while [ ! -f /tmp/stop ]; do echo \"$(date +%s.%N) "
              f"$(tc -s -j qdisc show dev {dev})\"; sleep 0.1; done > /tmp/cola.txt' >/dev/null 2>&1 &")

    mon = MuestreoCPU(carpeta / "cpu_muestras.csv")
    mon.start()
    t_a = time.monotonic()
    r = subprocess.run(gen, capture_output=True, text=True)
    meta["duracion_pared_s"] = time.monotonic() - t_a
    mon.parar()
    meta["generador_stdout"] = r.stdout.strip()[-2000:]
    meta["generador_stderr"] = r.stderr.strip()[-2000:]
    (carpeta / "tc_despues.txt").write_text(tc_estado())
    if c["exp"] == "h4":
        dexec("r_bn", "touch", "/tmp/stop"); time.sleep(0.3)
        sh("docker", "cp", "-q", "r_bn:/tmp/cola.txt", str(carpeta / "cola.txt"), check=False)
    if r.returncode:
        raise RuntimeError(f"el generador terminó con código {r.returncode}: {r.stderr[-500:]}")

    meta["chequeos"] = chequeos(c, carpeta, meta)
    meta["fin"] = time.strftime("%Y-%m-%d %H:%M:%S")
    meta["ok"] = all(v["ok"] for v in meta["chequeos"].values())
    (carpeta / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False, default=str))
    return meta


def chequeos(c, carpeta, meta):
    """Chequeos de cordura rápidos (sin análisis): errores HTTP, cantidad de pedidos,
    utilización ≤ 1 y CPU del cgroup del servicio razonable."""
    import csv
    filas = list(csv.DictReader(open(carpeta / "pedidos.csv")))
    gen = json.loads((carpeta / "pedidos_gen.json").read_text())
    med = [f for f in filas if f["fase"] == "med"]
    err = sum(1 for f in filas if f["status"] != "200")
    ch = {"errores_http": {"valor": err, "ok": err == 0}}
    # CPU del servicio dentro de la ventana medida
    import numpy as np
    muestras = list(csv.DictReader(open(carpeta / "cpu_muestras.csv")))
    api = np.array([(int(x["t_ns"]), int(x["usage_usec"])) for x in muestras
                    if x["contenedor"] == "api1"], dtype=float)
    t0, t1 = gen["t_ini_med_ns"], gen["t_fin_med_ns"]
    uso = np.interp([t0, t1], api[:, 0], api[:, 1])
    rho_cg = (uso[1] - uso[0]) * 1e3 / (t1 - t0)
    ch["rho_cgroup"] = {"valor": round(float(rho_cg), 4), "ok": bool(0 <= rho_cg <= 1.0)}
    if c["exp"] != "h1":
        esperado = meta["modelo"]["lam"] * (t1 - t0) / 1e9
        ch["pedidos"] = {"valor": len(med), "esperado": round(esperado),
                         "ok": bool(abs(len(med) - esperado) < 5 * esperado ** 0.5 + 5)}
        ch["atraso_p99_ms"] = {"valor": gen.get("atraso_ms", {}).get("p99"),
                               "ok": bool((gen.get("atraso_ms", {}).get("p99") or 0) < 5)}
    else:
        ch["pedidos"] = {"valor": len(med), "ok": len(med) > 0}
    ch["carga_previa"] = {"valor": meta["ocupacion_previa"], "ok": meta["carga_ok"]}
    return ch


# ================================================================ main
def main():
    if len(sys.argv) < 2 or sys.argv[1] not in SERIES:
        sys.exit(__doc__)
    exp = sys.argv[1]
    accion = sys.argv[2] if len(sys.argv) > 2 else "correr"
    corridas = SERIES[exp]()
    random.Random(semilla(f"orden-{exp}")).shuffle(corridas)      # orden aleatorio reproducible

    if accion == "lista":
        for i, c in enumerate(corridas, 1):
            hecho = (RES / exp / c["serie"] / c["nombre"] / "meta.json").exists()
            print(f"{i:3d}  {c['serie']}/{c['nombre']}  {'(hecha)' if hecho else ''}")
        return

    params = parametros_h1()
    if accion == "prueba":
        c = corridas[0]
        carpeta = RES / exp / "prueba" / c["nombre"]
        m = correr(c, carpeta, params, prueba=True)
        print(json.dumps(m["chequeos"], indent=1, default=str))
        return

    (RES / exp).mkdir(parents=True, exist_ok=True)
    (RES / exp / "orden.txt").write_text("\n".join(f"{c['serie']}/{c['nombre']}" for c in corridas) + "\n")
    for i, c in enumerate(corridas, 1):
        carpeta = RES / exp / c["serie"] / c["nombre"]
        if (carpeta / "meta.json").exists():
            continue
        print(f"[{time.strftime('%H:%M:%S')}] {i}/{len(corridas)} {c['serie']}/{c['nombre']}", flush=True)
        try:
            m = correr(c, carpeta, params)
            malos = {k: v["valor"] for k, v in m["chequeos"].items() if not v["ok"]}
            print(f"   ok={m['ok']}  rho_cgroup={m['chequeos']['rho_cgroup']['valor']}"
                  + (f"  FALLAN: {malos}" if malos else ""), flush=True)
        except Exception:                       # una corrida fallida no frena la serie
            (carpeta / "error.txt").write_text(traceback.format_exc())
            print("   ERROR (ver error.txt)", flush=True)
    print("serie terminada")


if __name__ == "__main__":
    main()
