"""Servicio PROVISORIO de la parte 2 (lo reemplaza el servicio.py de Agus).

Endpoint GET /t?d=D&r=R: consume D segundos de CPU y responde R bytes.
Modo de atención según la variable de entorno MODO:
  fifo -> handler async def: la quema bloquea el único event loop (de a uno, en orden).
  ps   -> handler def: FastAPI lo corre en su threadpool; los hilos se turnan el GIL.
Cabeceras de la respuesta:
  x-cpu-s    CPU que consumió el hilo dentro del handler (time.thread_time)
  x-t-in-ns  instante de entrada al handler (CLOCK_MONOTONIC, ns)
  x-t-out-ns instante de salida del handler (CLOCK_MONOTONIC, ns)
CLOCK_MONOTONIC es el mismo reloj del kernel en todos los contenedores, así que
el generador (en cli) puede comparar estos instantes con los suyos.
"""
import os
import sys
import time

from fastapi import FastAPI, Response

MODO = os.environ.get("MODO", "fifo").lower()
CUERPOS = {}  # cache de cuerpos de R bytes, para no armarlos en cada pedido


def quemar(d: float) -> float:
    """Gasta d segundos de CPU del hilo actual; devuelve la CPU realmente usada."""
    t0 = time.thread_time()
    x = 1
    while time.thread_time() - t0 < d:
        for _ in range(200):  # ~10 µs de trabajo aritmético entre consultas
            x = (x * 1103515245 + 12345) & 0xFFFFFFFF
    return time.thread_time() - t0


def cuerpo(r: int) -> bytes:
    if r not in CUERPOS:
        CUERPOS[r] = b"x" * r
    return CUERPOS[r]


def atender(d: float, r: int) -> Response:
    t_in = time.monotonic_ns()
    cpu = quemar(d)
    t_out = time.monotonic_ns()
    return Response(
        content=cuerpo(r),
        media_type="application/octet-stream",
        headers={"x-cpu-s": f"{cpu:.9f}", "x-t-in-ns": str(t_in), "x-t-out-ns": str(t_out)},
    )


app = FastAPI()

if MODO == "fifo":
    @app.get("/t")
    async def t(d: float = 0.0, r: int = 0):
        return atender(d, r)
elif MODO == "ps":
    sys.setswitchinterval(0.001)  # el GIL cambia de hilo cada 1 ms: se aproxima a PS

    @app.on_event("startup")
    async def subir_threadpool():
        import anyio.to_thread
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1000

    @app.get("/t")
    def t(d: float = 0.0, r: int = 0):
        return atender(d, r)
else:
    raise SystemExit(f"MODO desconocido: {MODO}")


@app.get("/modo")
async def modo():
    return {"modo": MODO, "switchinterval": sys.getswitchinterval()}
