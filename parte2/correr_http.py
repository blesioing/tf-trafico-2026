#!/usr/bin/env python3
"""Runner de la parte 2 en jesiblesio: H1 corta, H2 y H5 (corre en el host).

  python3 correr_http.py specs                 # muestra lo que se guarda de la máquina
  python3 correr_http.py h1c                   # calibración: s0 y c0 (lazo cerrado, D = 0)
  python3 correr_http.py h2 lista|prueba|correr
  python3 correr_http.py h5 lista|prueba|correr

Cada corrida queda en results/<exp>/<serie>/<nombre>/ con:
  meta.json   parámetros, semilla, máquina, carga, cpu.stat antes/después, tc, resumen
  pedidos.csv lo que escribe el generador (un renglón por pedido)
  haproxy.cfg (solo H5) la configuración del balanceador en esa corrida
El runner NO analiza: solo hace chequeos de cordura. Saltea las corridas que ya tienen
meta.json con "ok": true, así una serie interrumpida se retoma con el mismo comando.
Solo usa la biblioteca estándar de Python.
"""
import datetime as dt
import glob
import json
import os
import random
import subprocess
import sys
import time
import zlib
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
RESULTS = RAIZ / "results"
TODOS = ["cli", "r_wan", "r_bn", "api1", "api2", "api3", "api4", "lb"]
APIS = {"api1": "198.18.3.11", "api2": "198.18.3.12", "api3": "198.18.3.13", "api4": "198.18.3.14"}
URL_API1 = "http://198.18.3.11:8000/t"
URL_LB = "http://198.18.3.20:8000/t"
CPUS_HOST = {0, 1}         # núcleo 0: host (las dos hermanas)
SEMILLA_ORDEN = 2026
CALENT = 10                # s de calentamiento que se descartan

# Diseño de H2 (enunciado §5 y reparto de tareas)
H2_RHO = [0.5, 0.7, 0.8, 0.9]
H2_DIST = ["det", "exp", "h2"]
H2_REP = 2
H2_MEDIA_D = 0.010
H2_DURACION = 120

# Diseño de H5
H5_K = [2, 4]
# "random" de HAProxy hace 2 sorteos por defecto (es random(2)); "random1" = random(1) es el
# despacho al azar de la teoría. Se agregó después de la primera serie.
H5_POL = ["random", "roundrobin", "leastconn", "random2", "central", "random1"]
H5_RHO = [0.6, 0.9]
H5_REP = 2
H5_MEDIA_D = 0.010         # D ~ Exp(10 ms)
H5_DURACION = 120
H5_CONEXIONES = 500


def sh(cmd, check=True):
    r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"falló {cmd}: {r.stderr.strip()}")
    return r.stdout.strip()


def leer(ruta, defecto=None):
    try:
        return Path(ruta).read_text().strip()
    except OSError:
        return defecto


def corriendo():
    nombres = sh("docker ps --format '{{.Names}}'", check=False).split()
    return [c for c in TODOS if c in nombres]


# ---------- máquina, carga y CPU ----------

def cpus_asignadas():
    usadas = set()
    for c in corriendo():
        cs = sh(["docker", "inspect", "-f", "{{.HostConfig.CpusetCpus}}", c], check=False)
        for parte in cs.split(","):
            if "-" in parte:
                a, b = parte.split("-")
                usadas |= set(range(int(a), int(b) + 1))
            elif parte:
                usadas.add(int(parte))
    return usadas


def specs_maquina():
    lscpu = sh("LC_ALL=C lscpu")
    campo = lambda k: next((l.split(":", 1)[1].strip() for l in lscpu.splitlines()
                            if l.startswith(k + ":")), None)
    pol = "/sys/devices/system/cpu/cpufreq/policy0/"
    ac = [leer(p) for p in glob.glob("/sys/class/power_supply/A*/online")]
    mem = next(l for l in leer("/proc/meminfo").splitlines() if l.startswith("MemTotal"))
    cont = {}
    for c in corriendo():
        f = sh(["docker", "inspect", "-f",
                "{{.HostConfig.CpusetCpus}}|{{.HostConfig.CpuPeriod}}|{{.HostConfig.CpuQuota}}", c],
               check=False).split("|")
        if len(f) == 3:
            cont[c] = {"cpuset": f[0], "cpu_period": int(f[1] or 0), "cpu_quota": int(f[2] or 0)}
    return {
        "host": os.uname().nodename,
        "cpu": campo("Model name"),
        "nucleos_fisicos": int(campo("Core(s) per socket")) * int(campo("Socket(s)")),
        "hilos_por_nucleo": int(campo("Thread(s) per core")),
        "driver": leer(pol + "scaling_driver"),
        "governor": leer(pol + "scaling_governor"),
        "epp": leer(pol + "energy_performance_preference"),
        "boost": leer("/sys/devices/system/cpu/cpufreq/boost"),
        "perfil_energia": sh("powerprofilesctl get", check=False),
        "enchufada": ac[0] == "1" if ac else None,
        "kernel": os.uname().release,
        "memoria": mem.split(":", 1)[1].strip(),
        "docker": sh("docker --version", check=False),
        "contenedores": cont,
    }


def frecuencias_mhz():
    out = {}
    for p in sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"),
                    key=lambda s: int(s.split("/cpu")[2].split("/")[0])):
        out[p.split("/")[5]] = int(leer(p, "0")) // 1000
    return out


def tiempos_cpu():
    t = {}
    for l in leer("/proc/stat").splitlines():
        if l.startswith("cpu") and l[3].isdigit():
            p = l.split()
            v = list(map(int, p[1:]))
            t[int(p[0][3:])] = (sum(v), v[3] + v[4])  # total, idle + iowait
    return t


def ocupacion_cpus_ajenas(segundos=2.0):
    """Ocupación media de las CPU que no usa ningún contenedor ni el host.

    Reemplaza al load average como chequeo de carga externa: el load average es de
    todo el sistema y cuenta también al generador y al servicio de la corrida anterior.
    """
    ajenas = set(range(os.cpu_count())) - cpus_asignadas() - CPUS_HOST
    a = tiempos_cpu()
    time.sleep(segundos)
    b = tiempos_cpu()
    occ = {}
    for c in sorted(ajenas):
        tot = b[c][0] - a[c][0]
        occ[c] = 1 - (b[c][1] - a[c][1]) / tot if tot else 0.0
    media = sum(occ.values()) / len(occ) if occ else 0.0
    return media, occ


def cgroup_cpu_stat(contenedor):
    cid = sh(["docker", "inspect", "-f", "{{.Id}}", contenedor])
    rutas = glob.glob(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/cpu.stat") or \
        glob.glob(f"/sys/fs/cgroup/**/*{cid}*/cpu.stat", recursive=True)
    if not rutas:
        raise RuntimeError(f"no encuentro cpu.stat de {contenedor}")
    return {k: int(v) for k, v in (l.split() for l in leer(rutas[0]).splitlines())}


def cpu_stats():
    return {c: cgroup_cpu_stat(c) for c in corriendo()}


def estado_tc():
    return {r: sh(["docker", "exec", r, "tc", "-s", "qdisc", "show"], check=False)
            for r in ("r_wan", "r_bn")}


def red_sin_tc():
    """H1c, H2 y H5 miden colas de CPU: los routers solo rutean, sin netem ni tbf."""
    for r in ("r_wan", "r_bn"):
        for i in ("eth0", "eth1"):
            sh(["docker", "exec", r, "tc", "qdisc", "del", "dev", i, "root"], check=False)


def curl_json(url):
    return json.loads(sh(["docker", "exec", "cli", "curl", "-s", "-m", "5", url]))


def chequear_apis(apis, modo_esperado="fifo"):
    for c in ["cli", "r_wan", "r_bn"] + apis:
        if sh(["docker", "inspect", "-f", "{{.State.Running}}", c], check=False) != "true":
            raise RuntimeError(f"el contenedor {c} no está corriendo")
    out = {}
    for a in apis:
        m = curl_json(f"http://{APIS[a]}:8000/modo")
        if m["modo"] != modo_esperado:
            raise RuntimeError(f"{a} está en modo {m['modo']}, se esperaba {modo_esperado}")
        out[a] = m
    return out


def generador(args, salida_rel):
    cmd = ["docker", "exec", "cli", "python3", "/app/generador.py",
           "--salida", f"/results/{salida_rel}/pedidos.csv"] + [str(x) for x in args]
    t_ini = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True)
    t_fin = time.time()
    if r.returncode != 0:
        raise RuntimeError(f"el generador falló: {r.stderr.strip()[-500:]}")
    return json.loads(r.stdout.strip().splitlines()[-1]), t_ini, t_fin


def una_corrida(exp, serie, nombre, params, args_gen, preparar, chequeo):
    """preparar(dir_corrida) deja el sistema listo y devuelve info del servicio."""
    rel = f"{exp}/{serie}/{nombre}"
    d = RESULTS / rel
    meta_p = d / "meta.json"
    if meta_p.exists() and json.loads(meta_p.read_text()).get("ok"):
        print(f"  {nombre}: ya hecha, la salteo")
        return json.loads(meta_p.read_text())
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o777)  # el generador escribe como root dentro del contenedor

    meta = {"exp": exp, "serie": serie, "nombre": nombre, "params": params,
            "generador_args": [str(x) for x in args_gen], "ok": False}
    try:
        meta["servicio"] = preparar(d)
        red_sin_tc()
        meta["loadavg_antes"] = os.getloadavg()
        occ, occ_cpu = ocupacion_cpus_ajenas()
        meta["ocupacion_cpus_ajenas"] = {"media": occ, "por_cpu": occ_cpu}
        meta["carga_alta"] = occ > 0.05
        meta["maquina"] = specs_maquina()
        meta["frecuencias_antes_mhz"] = frecuencias_mhz()
        meta["tc_antes"] = estado_tc()
        meta["hora_inicio"] = dt.datetime.now().isoformat(timespec="seconds")
        meta["cpu_stat_antes"] = cpu_stats()
        res, t_ini, t_fin = generador(args_gen, rel)
        meta["cpu_stat_despues"] = cpu_stats()
        meta["frecuencias_despues_mhz"] = frecuencias_mhz()
        meta["tc_despues"] = estado_tc()
        meta["hora_fin"] = dt.datetime.now().isoformat(timespec="seconds")
        meta["duracion_pared_s"] = t_fin - t_ini
        meta["resumen_generador"] = res
        meta["chequeos"] = chequeo(meta)
        meta["ok"] = all(v["ok"] for v in meta["chequeos"].values())
    except Exception as e:  # una corrida fallida no frena la serie
        meta["excepcion"] = repr(e)
    meta_p.write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    return meta


def delta_cpu_s(meta, c="api1"):
    return (meta["cpu_stat_despues"][c]["usage_usec"] - meta["cpu_stat_antes"][c]["usage_usec"]) / 1e6


def delta_throttled(meta, c="api1"):
    return meta["cpu_stat_despues"][c]["nr_throttled"] - meta["cpu_stat_antes"][c]["nr_throttled"]


def orden_aleatorio(corridas):
    random.Random(SEMILLA_ORDEN).shuffle(corridas)
    return corridas


def imprimir_corrida(m, extra=""):
    if "excepcion" in m:
        print(f"    ERROR: {m['excepcion']}", flush=True)
        return
    r = m["resumen_generador"]
    mal = [k for k, v in m["chequeos"].items() if not v["ok"]]
    print(f"    pedidos = {r['pedidos_medicion']}, errores = {r['errores']}, "
          f"E[T] cliente = {r['T_ms']['media']:.1f} ms, {extra}"
          f"atraso p99 = {r['atraso_envio_ms']['p99']:.3f} ms, "
          f"CPU ajenas = {100*m['ocupacion_cpus_ajenas']['media']:.1f} %"
          + (f"  CHEQUEOS FALLIDOS: {mal}" if mal else ""), flush=True)


# ---------- H1 corta: s0 y c0 ----------

H1C_N = 3000
H1C_CALENT = 200


def h1c():
    serie = dt.date.today().isoformat()
    print(f"H1 corta en results/h1c/{serie}/ (lazo cerrado, modo FIFO)")
    for d_s, rep in [(0.0, 1), (0.0, 2), (0.0, 3), (0.010, 1)]:
        nombre = f"h1c_d{int(d_s*1000)}ms_r{rep}"
        args = ["--modo", "cerrado", "--url", URL_API1, "--media", d_s, "--n", H1C_N,
                "--calentamiento-n", H1C_CALENT, "--r", 100]

        def chequeo(m, d_s=d_s):
            r = m["resumen_generador"]
            total = H1C_N + H1C_CALENT + 1  # +1: el pedido que abre la conexión
            s_por_pedido = delta_cpu_s(m) / total
            return {"sin_errores": {"ok": r["errores"] == 0, "valor": r["errores"]},
                    "cpu_por_pedido_s": {"ok": s_por_pedido < d_s + 0.005, "valor": s_por_pedido}}

        m = una_corrida("h1c", serie, nombre, {"d_s": d_s, "n": H1C_N, "rep": rep},
                        args, lambda d: chequear_apis(["api1"]), chequeo)
        if "excepcion" in m:
            print(f"  {nombre}: ERROR {m['excepcion']}")
            continue
        s_pp = m["chequeos"]["cpu_por_pedido_s"]["valor"]
        T = m["resumen_generador"]["T_ms"]
        print(f"  {nombre}: CPU del cgroup por pedido = {s_pp*1e3:.3f} ms "
              f"(s0 ≈ {(s_pp - d_s)*1e3:.3f} ms), T medio cliente = {T['media']:.3f} ms, "
              f"mediana = {T['mediana']:.3f} ms")
    print("s0 y c0 definitivos los calcula el análisis; para lanzar H2 alcanza con el s0 de arriba.")


def s0_de_calibracion(argv):
    if "--s0" in argv:
        return float(argv[argv.index("--s0") + 1])
    vals = []
    for p in sorted(RESULTS.glob("h1c/*/h1c_d0ms_r*/meta.json")):
        m = json.loads(p.read_text())
        if m.get("ok"):
            vals.append(m["chequeos"]["cpu_por_pedido_s"]["valor"])
    if not vals:
        sys.exit("No hay H1 corta: correr primero 'python3 correr_http.py h1c' o pasar --s0.")
    return sum(vals) / len(vals)


# ---------- H2: M/G/1 FIFO ----------

def h2_diseno(s0):
    corridas = []
    for rho in H2_RHO:
        for dist in H2_DIST:
            for rep in range(1, H2_REP + 1):
                nombre = f"h2_{dist}_rho{rho:.1f}_r{rep}"
                es = H2_MEDIA_D + s0
                corridas.append({"nombre": nombre, "rho": rho, "dist": dist, "rep": rep,
                                 "media_d_s": H2_MEDIA_D, "s0_s": s0, "E_S_s": es,
                                 "lam": rho / es, "semilla": zlib.crc32(nombre.encode())})
    return orden_aleatorio(corridas)


def h2_chequeo(duracion):
    def chequeo(m):
        r = m["resumen_generador"]
        esperados = m["params"]["lam"] * duracion
        rho_cg = delta_cpu_s(m) / m["duracion_pared_s"]
        return {
            "sin_errores": {"ok": r["errores"] == 0, "valor": r["errores"]},
            "cantidad_pedidos": {"ok": abs(r["pedidos_medicion"] - esperados) < 5 * esperados ** 0.5,
                                 "valor": r["pedidos_medicion"], "esperado": esperados},
            "rho_cgroup_aprox": {"ok": rho_cg < 1.0, "valor": rho_cg,
                                 "nota": "CPU de api1 / duración de pared (incluye calentamiento y arranque)"},
            "nr_throttled": {"ok": True, "valor": delta_throttled(m)},
            "atraso_envio_p99_ms": {"ok": r["atraso_envio_ms"]["p99"] < 2.0,
                                    "valor": r["atraso_envio_ms"]["p99"]},
        }
    return chequeo


def h2(argv):
    accion = argv[0] if argv else "lista"
    s0 = s0_de_calibracion(argv)
    corridas = h2_diseno(s0)
    print(f"H2: s0 = {s0*1e3:.3f} ms, E[S] = {(H2_MEDIA_D+s0)*1e3:.3f} ms, {len(corridas)} corridas")
    if accion == "lista":
        for i, c in enumerate(corridas, 1):
            print(f"  {i:2d} {c['nombre']:24s} λ = {c['lam']:6.2f}/s  semilla = {c['semilla']}")
        pos = {d: sum(i for i, c in enumerate(corridas, 1) if c["dist"] == d) / 8 for d in H2_DIST}
        print("  posición media por distribución:", {k: round(v, 1) for k, v in pos.items()})
        print(f"  duración estimada: {len(corridas) * (H2_DURACION + CALENT + 8) / 60:.0f} min")
        return
    if accion == "prueba":
        corridas = [c for c in corridas if c["nombre"] == "h2_exp_rho0.7_r1"]
        serie, dur = "prueba", 20
    elif accion == "correr":
        serie, dur = "serie1", H2_DURACION
    else:
        sys.exit(f"acción desconocida: {accion}")
    (RESULTS / "h2" / serie).mkdir(parents=True, exist_ok=True)
    (RESULTS / "h2" / serie / "orden.txt").write_text("\n".join(c["nombre"] for c in corridas) + "\n")
    for i, c in enumerate(corridas, 1):
        args = ["--modo", "abierto", "--url", URL_API1, "--lam", f"{c['lam']:.6f}",
                "--duracion", dur, "--calentamiento", CALENT, "--dist", c["dist"],
                "--media", H2_MEDIA_D, "--semilla", c["semilla"], "--r", 100]
        params = c | {"duracion_s": dur, "calentamiento_s": CALENT}
        print(f"[{i}/{len(corridas)}] {dt.datetime.now():%H:%M:%S} {c['nombre']} λ = {c['lam']:.2f}/s",
              flush=True)
        m = una_corrida("h2", serie, c["nombre"], params, args,
                        lambda d: chequear_apis(["api1"]), h2_chequeo(dur))
        if "chequeos" in m:
            imprimir_corrida(m, f"ρ cgroup ≈ {m['chequeos']['rho_cgroup_aprox']['valor']:.3f}, ")
        else:
            imprimir_corrida(m)


# ---------- H5: balanceo con HAProxy ----------

BALANCE = {"random": "random", "roundrobin": "roundrobin", "leastconn": "leastconn",
           "random2": "random(2)", "central": "leastconn", "random1": "random(1)"}


def haproxy_cfg(k, politica):
    """Configuración de HAProxy para K servidores y una política."""
    maxconn_srv = " maxconn 1" if politica == "central" else ""
    servidores = "\n".join(f"    server api{i} {APIS[f'api{i}']}:8000{maxconn_srv}"
                           for i in range(1, k + 1))
    return f"""# Generado por correr_http.py: K = {k}, política = {politica}
global
    nbthread 1
    maxconn 4000

defaults
    mode http
    maxconn 4000
    option http-keep-alive
    timeout connect 5s
    timeout client 600s
    timeout server 600s
    timeout queue 600s
    timeout http-keep-alive 600s

frontend fe
    bind 198.18.3.20:8000
    default_backend be

backend be
    balance {BALANCE[politica]}
    http-response set-header x-srv %[srv_name]
{servidores}
"""


def preparar_h5(k, politica):
    def preparar(d):
        cfg = haproxy_cfg(k, politica)
        (RAIZ / "config" / "haproxy.cfg").write_text(cfg)
        (d / "haproxy.cfg").write_text(cfg)
        sh(["docker", "restart", "-t", "2", "lb"])
        for _ in range(50):  # espera que HAProxy atienda (hasta ~10 s)
            r = subprocess.run(["docker", "exec", "cli", "curl", "-s", "-m", "1",
                                "http://198.18.3.20:8000/modo"], capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.startswith("{"):
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("HAProxy no respondió después de reiniciarlo")
        info = chequear_apis([f"api{i}" for i in range(1, k + 1)])
        info["haproxy"] = sh(["docker", "exec", "lb", "haproxy", "-v"], check=False).splitlines()[0]
        return info
    return preparar


def h5_diseno(s0):
    corridas = []
    es = H5_MEDIA_D + s0
    for k in H5_K:
        for pol in H5_POL:
            for rho in H5_RHO:
                for rep in range(1, H5_REP + 1):
                    nombre = f"h5_k{k}_{pol}_rho{rho:.1f}_r{rep}"
                    corridas.append({"nombre": nombre, "k": k, "politica": pol, "rho": rho,
                                     "rep": rep, "dist": "exp", "media_d_s": H5_MEDIA_D,
                                     "s0_s": s0, "E_S_s": es, "lam": rho * k / es,
                                     "semilla": zlib.crc32(nombre.encode())})
    return orden_aleatorio(corridas)


def h5_chequeo(duracion, k):
    def chequeo(m):
        r = m["resumen_generador"]
        esperados = m["params"]["lam"] * duracion
        rho_cg = {f"api{i}": delta_cpu_s(m, f"api{i}") / m["duracion_pared_s"] for i in range(1, k + 1)}
        return {
            "sin_errores": {"ok": r["errores"] == 0, "valor": r["errores"]},
            "cantidad_pedidos": {"ok": abs(r["pedidos_medicion"] - esperados) < 5 * esperados ** 0.5,
                                 "valor": r["pedidos_medicion"], "esperado": esperados},
            "rho_cgroup_aprox": {"ok": all(v < 1.0 for v in rho_cg.values()), "valor": rho_cg},
            "cpu_lb_s": {"ok": True, "valor": delta_cpu_s(m, "lb")},
            "nr_throttled": {"ok": True, "valor": {a: delta_throttled(m, a) for a in rho_cg}},
            "atraso_envio_p99_ms": {"ok": r["atraso_envio_ms"]["p99"] < 3.0,
                                    "valor": r["atraso_envio_ms"]["p99"]},
        }
    return chequeo


def h5(argv):
    accion = argv[0] if argv else "lista"
    s0 = s0_de_calibracion(argv)
    corridas = h5_diseno(s0)
    print(f"H5: s0 = {s0*1e3:.3f} ms, E[S] = {(H5_MEDIA_D+s0)*1e3:.3f} ms, {len(corridas)} corridas")
    if accion == "lista":
        for i, c in enumerate(corridas, 1):
            print(f"  {i:2d} {c['nombre']:30s} λ = {c['lam']:6.1f}/s  semilla = {c['semilla']}")
        for campo, valores in [("k", H5_K), ("politica", H5_POL), ("rho", H5_RHO)]:
            pos = {v: round(sum(i for i, c in enumerate(corridas, 1) if c[campo] == v)
                            / sum(1 for c in corridas if c[campo] == v), 1) for v in valores}
            print(f"  posición media por {campo}:", pos)
        print(f"  duración estimada: {len(corridas) * (H5_DURACION + CALENT + 15) / 60:.0f} min")
        return
    if accion == "prueba":
        corridas = [c for c in corridas if c["nombre"] in ("h5_k4_central_rho0.9_r1",
                                                           "h5_k2_random2_rho0.9_r1")]
        serie, dur = "prueba", 20
    elif accion == "correr":
        serie, dur = "serie1", H5_DURACION
    else:
        sys.exit(f"acción desconocida: {accion}")
    (RESULTS / "h5" / serie).mkdir(parents=True, exist_ok=True)
    (RESULTS / "h5" / serie / "orden.txt").write_text("\n".join(c["nombre"] for c in corridas) + "\n")
    for i, c in enumerate(corridas, 1):
        args = ["--modo", "abierto", "--url", URL_LB, "--lam", f"{c['lam']:.6f}",
                "--duracion", dur, "--calentamiento", CALENT, "--dist", "exp",
                "--media", H5_MEDIA_D, "--semilla", c["semilla"], "--r", 100,
                "--conexiones", H5_CONEXIONES]
        params = c | {"duracion_s": dur, "calentamiento_s": CALENT}
        print(f"[{i}/{len(corridas)}] {dt.datetime.now():%H:%M:%S} {c['nombre']} λ = {c['lam']:.1f}/s",
              flush=True)
        m = una_corrida("h5", serie, c["nombre"], params, args,
                        preparar_h5(c["k"], c["politica"]), h5_chequeo(dur, c["k"]))
        extra = ""
        if "chequeos" in m:
            rc = m["chequeos"]["rho_cgroup_aprox"]["valor"]
            extra = "ρ cgroup ≈ " + " ".join(f"{v:.2f}" for v in rc.values()) + ", "
        imprimir_corrida(m, extra)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "specs":
        print(json.dumps(specs_maquina(), indent=1, ensure_ascii=False))
    elif cmd == "h1c":
        h1c()
    elif cmd == "h2":
        h2(sys.argv[2:])
    elif cmd == "h5":
        h5(sys.argv[2:])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
