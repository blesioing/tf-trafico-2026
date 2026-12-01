#!/usr/bin/env python3
"""Generador de carga PROVISORIO del integrante 2 (lazo abierto y lazo cerrado).

El generador oficial es el del integrante 1. Este existe para poder probar el
servicio y correr H1, H3 y H4 sin esperarlo. Escribe el mismo tipo de datos: una
fila por pedido con instante programado, de envío real y de respuesta, más las
cabeceras del servicio. Si se adopta el del integrante 1, alcanza con que el
runner lo llame con los mismos parámetros y que su CSV tenga estas columnas.

Columnas de pedidos.csv (tiempos en ns de CLOCK_MONOTONIC, el mismo reloj que el
servicio, porque todos los contenedores comparten el kernel):
  k, fase (cal|med), t_prog_ns, t_env_ns, t_resp_ns, d_s, r_pedido, status,
  cpu_s, t_in_ns, t_out_ns, bytes_rx

Lazo abierto (H3, H4): llegadas de Poisson sorteadas DE ANTEMANO con la semilla;
cada pedido es una tarea independiente, el envío no espera respuestas.
  generador.py abierto --lam 30 --dur 120 --calent 10 --dist exp --media-d 0.02 \
      --r-media 0 --seed 123 --out /results/x/pedidos.csv

Lazo cerrado (H1): un pedido por vez por una sola conexión keep-alive.
  generador.py cerrado --n 2000 --calent-n 200 --d 0.01 --r 0 --out /results/x/pedidos.csv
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

URL = "http://198.18.3.10:8000/t"
CAMPOS = ["k", "fase", "t_prog_ns", "t_env_ns", "t_resp_ns", "d_s", "r_pedido",
          "status", "cpu_s", "t_in_ns", "t_out_ns", "bytes_rx"]


def h2_params(media, c2):
    p1 = 0.5 * (1 + math.sqrt((c2 - 1) / (c2 + 1)))
    return p1, media / (2 * p1), media / (2 * (1 - p1))


def sortear_d(rng, dist, media, n, c2):
    if dist == "det":
        return np.full(n, media)
    if dist == "exp":
        return rng.exponential(media, n)
    if dist == "h2":
        p1, m1, m2 = h2_params(media, c2)
        return np.where(rng.random(n) < p1, rng.exponential(m1, n), rng.exponential(m2, n))
    raise SystemExit(f"distribución desconocida: {dist}")


async def un_pedido(sesion, url, k, fase, t_prog, d, r, filas):
    t_env = time.monotonic_ns()
    fila = {"k": k, "fase": fase, "t_prog_ns": t_prog, "t_env_ns": t_env, "d_s": f"{d:.9f}",
            "r_pedido": r, "status": -1, "cpu_s": "", "t_in_ns": "", "t_out_ns": "",
            "t_resp_ns": "", "bytes_rx": 0}
    try:
        async with sesion.get(f"{url}?d={d:.9f}&r={r}") as resp:
            cuerpo = await resp.read()
            fila["t_resp_ns"] = time.monotonic_ns()
            h = resp.headers
            fila.update(status=resp.status, cpu_s=h.get("x-cpu-s", ""),
                        t_in_ns=h.get("x-t-in-ns", ""), t_out_ns=h.get("x-t-out-ns", ""),
                        bytes_rx=len(cuerpo))
    except Exception as e:                       # se anota y se sigue
        fila["t_resp_ns"] = time.monotonic_ns()
        fila["status"] = f"error:{type(e).__name__}"
    filas.append(fila)


async def esperar_hasta(t_obj_ns):
    """Espera híbrida: asyncio.sleep hasta ~1 ms antes y después sleep(0) en bucle."""
    while True:
        falta = t_obj_ns - time.monotonic_ns()
        if falta <= 0:
            return
        if falta > 1_500_000:
            await asyncio.sleep((falta - 1_000_000) / 1e9)
        else:
            await asyncio.sleep(0)


def nueva_sesion(conexiones):
    con = aiohttp.TCPConnector(limit=conexiones, limit_per_host=conexiones,
                               keepalive_timeout=600, force_close=False)
    return aiohttp.ClientSession(connector=con, timeout=aiohttp.ClientTimeout(total=300),
                                 auto_decompress=False)


async def abierto(a):
    rng = np.random.default_rng(a.seed)
    total = a.calent + a.dur
    n_max = int(a.lam * total + 10 * math.sqrt(a.lam * total) + 100)
    t = np.cumsum(rng.exponential(1 / a.lam, n_max))
    t = t[t < total]
    n = len(t)
    d = sortear_d(rng, a.dist, a.media_d, n, a.c2)
    r = (np.rint(rng.exponential(a.r_media, n)).astype(int) if a.r_media > 0
         else np.full(n, int(a.r), dtype=int))
    filas = []
    async with nueva_sesion(a.conexiones) as s:
        # Abrir todas las conexiones keep-alive antes de empezar (pedidos vacíos en paralelo).
        async def vacio():
            async with s.get(f"{a.url}?d=0&r=0") as resp:
                await resp.read()
        await asyncio.gather(*[vacio() for _ in range(a.conexiones)], return_exceptions=True)
        await asyncio.sleep(0.5)
        t0 = time.monotonic_ns() + 200_000_000
        tareas = []
        for k in range(n):
            t_prog = t0 + int(t[k] * 1e9)
            await esperar_hasta(t_prog)
            fase = "cal" if t[k] < a.calent else "med"
            tareas.append(asyncio.create_task(un_pedido(s, a.url, k, fase, t_prog, d[k], r[k], filas)))
        await asyncio.gather(*tareas)
    resumen = {"t0_ns": t0, "t_ini_med_ns": t0 + int(a.calent * 1e9),
               "t_fin_med_ns": t0 + int(total * 1e9), "n": n}
    return filas, resumen


async def cerrado(a):
    filas = []
    async with nueva_sesion(1) as s:
        await un_pedido(s, a.url, -1, "cal", 0, 0.0, 0, [])     # abre la conexión
        t_ini = None
        for k in range(a.calent_n + a.n):
            fase = "cal" if k < a.calent_n else "med"
            if k == a.calent_n:
                t_ini = time.monotonic_ns()
            await un_pedido(s, a.url, k, fase, time.monotonic_ns(), a.d, int(a.r), filas)
        t_fin = time.monotonic_ns()
    return filas, {"t_ini_med_ns": t_ini, "t_fin_med_ns": t_fin, "n": len(filas)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("modo", choices=["abierto", "cerrado"])
    p.add_argument("--url", default=URL)
    p.add_argument("--out", required=True)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--lam", type=float, help="pedidos/s (abierto)")
    p.add_argument("--dur", type=float, default=120)
    p.add_argument("--calent", type=float, default=10)
    p.add_argument("--dist", default="exp", choices=["det", "exp", "h2"])
    p.add_argument("--media-d", type=float, default=0.020)
    p.add_argument("--c2", type=float, default=4.0)
    p.add_argument("--r-media", type=float, default=0, help="E[R] en bytes, R exponencial")
    p.add_argument("--r", type=float, default=0, help="R fijo en bytes")
    p.add_argument("--conexiones", type=int, default=300)
    p.add_argument("--n", type=int, default=2000, help="pedidos medidos (cerrado)")
    p.add_argument("--calent-n", type=int, default=200)
    p.add_argument("--d", type=float, default=0.0, help="D fijo en s (cerrado)")
    a = p.parse_args()
    if a.modo == "abierto" and not a.lam:
        sys.exit("--lam es obligatorio en lazo abierto")

    filas, res = asyncio.run(abierto(a) if a.modo == "abierto" else cerrado(a))
    filas.sort(key=lambda f: f["k"])
    with open(a.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        w.writeheader()
        w.writerows(filas)
    errores = sum(1 for f in filas if f["status"] != 200)
    atraso = np.array([f["t_env_ns"] - f["t_prog_ns"] for f in filas if f["fase"] == "med"]) / 1e6
    res = {"param": vars(a)} | res | {"errores": errores, "python": sys.version}
    if a.modo == "abierto" and len(atraso):
        res["atraso_ms"] = {"media": float(atraso.mean()), "p50": float(np.percentile(atraso, 50)),
                            "p99": float(np.percentile(atraso, 99)), "max": float(atraso.max())}
    with open(a.out.rsplit(".", 1)[0] + "_gen.json", "w") as f:
        json.dump(res, f, indent=1, default=str)
    print(json.dumps({k: res[k] for k in ("n", "errores") if k in res} | {"atraso_ms": res.get("atraso_ms")}))


if __name__ == "__main__":
    main()
