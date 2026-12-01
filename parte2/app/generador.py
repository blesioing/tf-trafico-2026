"""Generador de carga HTTP de la parte 2 (corre dentro del contenedor cli).

Dos modos:
  abierto: lazo abierto con llegadas de Poisson. Los instantes de llegada y las
           demandas D se sortean ANTES de empezar con np.random.default_rng(semilla);
           cada pedido es una tarea independiente que no espera a las demás.
  cerrado: pedidos de a uno (se manda el siguiente cuando llega la respuesta), para H1.

Por cada pedido guarda en un CSV (todos los instantes en ns de CLOCK_MONOTONIC, el
mismo reloj que usa el servicio en sus cabeceras):
  k, fase (calentamiento|medicion), d_pedida_s, t_prog_ns, t_env_ns, t_resp_ns,
  status, bytes, cpu_s, t_in_ns, t_out_ns, srv (servidor que atendió, en H5), error
"""
import argparse
import asyncio
import csv
import json
import math
import sys
import time

import aiohttp
import numpy as np

C2_H2 = 4.0  # c² de la hiperexponencial


def sortear_demandas(rng, n, media, dist):
    """n demandas con media 'media' (s) y la distribución pedida."""
    if dist == "det":
        return np.full(n, media)
    if dist == "exp":
        return rng.exponential(media, n)
    if dist == "h2":
        # H2 balanceada (cada rama aporta la mitad de la media) con c² = 4
        p1 = 0.5 * (1 + math.sqrt((C2_H2 - 1) / (C2_H2 + 1)))
        m1, m2 = media / (2 * p1), media / (2 * (1 - p1))
        rama1 = rng.random(n) < p1
        return np.where(rama1, rng.exponential(m1, n), rng.exponential(m2, n))
    raise ValueError(f"distribución desconocida: {dist}")


def sortear_llegadas(rng, lam, duracion):
    """Instantes de llegada de un Poisson de tasa lam en [0, duracion) (s)."""
    n_max = int(lam * duracion + 10 * math.sqrt(lam * duracion) + 100)
    t = np.cumsum(rng.exponential(1 / lam, n_max))
    while t[-1] < duracion:  # casi nunca hace falta
        t = np.concatenate([t, t[-1] + np.cumsum(rng.exponential(1 / lam, n_max))])
    return t[t < duracion]


async def esperar_hasta(t_obj_ns):
    """Espera híbrida: sleep hasta ~1 ms antes y después sleep(0) en bucle."""
    falta = (t_obj_ns - time.monotonic_ns()) / 1e9
    if falta > 0.001:
        await asyncio.sleep(falta - 0.001)
    while time.monotonic_ns() < t_obj_ns:
        await asyncio.sleep(0)


async def un_pedido(sesion, url, k, d, r, t_prog_ns, fase, filas):
    t_env = time.monotonic_ns()
    fila = {"k": k, "fase": fase, "d_pedida_s": f"{d:.9f}", "t_prog_ns": t_prog_ns,
            "t_env_ns": t_env, "t_resp_ns": "", "status": "", "bytes": "",
            "cpu_s": "", "t_in_ns": "", "t_out_ns": "", "srv": "", "error": ""}
    try:
        async with sesion.get(url, params={"d": f"{d:.9f}", "r": str(r)}) as resp:
            cuerpo = await resp.read()
            fila["t_resp_ns"] = time.monotonic_ns()
            fila["status"] = resp.status
            fila["bytes"] = len(cuerpo)
            fila["cpu_s"] = resp.headers.get("x-cpu-s", "")
            fila["t_in_ns"] = resp.headers.get("x-t-in-ns", "")
            fila["t_out_ns"] = resp.headers.get("x-t-out-ns", "")
            fila["srv"] = resp.headers.get("x-srv", "")  # lo agrega HAProxy en H5
    except Exception as e:  # un pedido fallido no frena la corrida
        fila["t_resp_ns"] = time.monotonic_ns()
        fila["error"] = repr(e)[:200]
    filas.append(fila)


async def abrir_conexiones(sesion, url, n):
    """Abre n conexiones keep-alive con n pedidos vacíos simultáneos."""
    async def vacio():
        async with sesion.get(url, params={"d": "0", "r": "0"}) as resp:
            await resp.read()
    await asyncio.gather(*(vacio() for _ in range(n)))


async def lazo_abierto(a):
    rng = np.random.default_rng(a.semilla)
    llegadas = sortear_llegadas(rng, a.lam, a.calentamiento + a.duracion)
    demandas = sortear_demandas(rng, len(llegadas), a.media, a.dist)

    conector = aiohttp.TCPConnector(limit=0, keepalive_timeout=600)
    timeout = aiohttp.ClientTimeout(total=a.timeout)
    filas = []
    async with aiohttp.ClientSession(connector=conector, timeout=timeout) as sesion:
        await abrir_conexiones(sesion, a.url, a.conexiones)
        await asyncio.sleep(0.5)
        t0 = time.monotonic_ns() + 200_000_000  # empieza en 0,2 s
        tareas = []
        for k, (t, d) in enumerate(zip(llegadas, demandas)):
            t_prog = t0 + int(t * 1e9)
            await esperar_hasta(t_prog)
            fase = "calentamiento" if t < a.calentamiento else "medicion"
            tareas.append(asyncio.create_task(
                un_pedido(sesion, a.url, k, float(d), a.r, t_prog, fase, filas)))
        await asyncio.gather(*tareas)
    return filas, {"t0_ns": t0, "n_sorteados": len(llegadas)}


async def lazo_cerrado(a):
    filas = []
    conector = aiohttp.TCPConnector(limit=1, keepalive_timeout=600)
    timeout = aiohttp.ClientTimeout(total=a.timeout)
    async with aiohttp.ClientSession(connector=conector, timeout=timeout) as sesion:
        await abrir_conexiones(sesion, a.url, 1)
        for k in range(a.calentamiento_n + a.n):
            fase = "calentamiento" if k < a.calentamiento_n else "medicion"
            t = time.monotonic_ns()
            await un_pedido(sesion, a.url, k, a.media, a.r, t, fase, filas)
            if a.pausa > 0:
                await asyncio.sleep(a.pausa)
    return filas, {}


def resumen(filas):
    med = [f for f in filas if f["fase"] == "medicion"]
    ok = [f for f in med if f["status"] == 200]
    atraso = np.array([(f["t_env_ns"] - f["t_prog_ns"]) / 1e6 for f in med])
    T = np.array([(f["t_resp_ns"] - f["t_env_ns"]) / 1e6 for f in ok])
    r = {"pedidos_medicion": len(med), "ok": len(ok), "errores": len(med) - len(ok)}
    if len(atraso):
        r["atraso_envio_ms"] = {"mediana": float(np.median(atraso)),
                                "p99": float(np.percentile(atraso, 99)),
                                "max": float(atraso.max())}
    if len(T):
        r["T_ms"] = {"media": float(T.mean()), "mediana": float(np.median(T)),
                     "p99": float(np.percentile(T, 99))}
    return r


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--modo", choices=["abierto", "cerrado"], default="abierto")
    p.add_argument("--url", default="http://198.18.3.11:8000/t")
    p.add_argument("--lam", type=float, help="tasa de llegadas (pedidos/s), lazo abierto")
    p.add_argument("--duracion", type=float, default=120, help="s medidos (sin calentamiento)")
    p.add_argument("--calentamiento", type=float, default=10, help="s de calentamiento")
    p.add_argument("--dist", choices=["det", "exp", "h2"], default="exp")
    p.add_argument("--media", type=float, default=0.010, help="E[D] en s (o D fija en cerrado)")
    p.add_argument("--r", type=int, default=100, help="bytes de la respuesta")
    p.add_argument("--semilla", type=int, default=1)
    p.add_argument("--conexiones", type=int, default=300, help="conexiones abiertas de antemano")
    p.add_argument("--timeout", type=float, default=60)
    p.add_argument("--n", type=int, default=1000, help="pedidos medidos (cerrado)")
    p.add_argument("--calentamiento-n", type=int, default=100, help="pedidos descartados (cerrado)")
    p.add_argument("--pausa", type=float, default=0.0, help="s entre pedidos (cerrado)")
    p.add_argument("--salida", required=True, help="ruta del CSV")
    a = p.parse_args()

    if a.modo == "abierto":
        if not a.lam:
            sys.exit("falta --lam")
        filas, extra = asyncio.run(lazo_abierto(a))
    else:
        filas, extra = asyncio.run(lazo_cerrado(a))

    filas.sort(key=lambda f: f["k"])
    with open(a.salida, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(filas[0].keys()))
        w.writeheader()
        w.writerows(filas)
    r = resumen(filas) | extra
    print(json.dumps(r))


if __name__ == "__main__":
    main()
