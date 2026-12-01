"""Servicio de la Parte 2: GET /t?d=D&r=R consume D segundos de CPU y responde R bytes.

Modos (variable de entorno MODO):
  fifo  handler `async def`: la quema bloquea el único event loop, así que los
        pedidos se atienden de a uno y en orden de llegada (M/G/1 FIFO).
  ps    handler `def`: FastAPI lo corre en su threadpool; los hilos se turnan el
        GIL cada sys.setswitchinterval() = 1 ms, lo que aproxima Processor Sharing.

Cabeceras de la respuesta (mismos nombres que usa el generador):
  x-cpu-s     CPU que consumió el hilo dentro del handler (time.thread_time), en s
  x-t-in-ns   instante de entrada al handler, CLOCK_MONOTONIC en ns
  x-t-out-ns  instante de salida del handler, CLOCK_MONOTONIC en ns
CLOCK_MONOTONIC es del kernel, así que es el mismo reloj en todos los contenedores
de la máquina: el generador puede restar sus instantes de estos.

Uso dentro del contenedor:
  MODO=fifo uvicorn servicio:app --host 0.0.0.0 --port 8000 --no-access-log
"""
import os
import sys
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import Response

MODO = os.environ.get("MODO", "fifo").lower()
HILOS = int(os.environ.get("HILOS", "1000"))      # límite del threadpool (por defecto 40)
SWITCH = float(os.environ.get("SWITCH_S", "0.001"))
R_MAX = 64 * 1024 * 1024                          # tope de la respuesta: 64 MiB

# Buffer de respuesta armado una sola vez: cortar un memoryview no copia ni gasta CPU
# proporcional a R dentro del handler (sí la gasta el envío por el socket, fuera).
_BUF = b"x" * R_MAX

sys.setswitchinterval(SWITCH)


@asynccontextmanager
async def _arranque(app):
    if MODO == "ps":
        # Starlette corre los `def` con anyio.to_thread.run_sync, que usa un
        # CapacityLimiter de 40 hilos: con más pedidos simultáneos, el 41.º espera
        # y el servidor deja de ser PS. Se sube a HILOS.
        import anyio.to_thread
        anyio.to_thread.current_default_thread_limiter().total_tokens = HILOS
    yield


app = FastAPI(lifespan=_arranque)


def quemar(d: float) -> float:
    """Gasta d segundos de CPU del hilo actual. Devuelve la CPU realmente gastada.

    time.thread_time() solo avanza mientras este hilo corre: si el hilo pierde el
    GIL o lo frena CFS, el reloj se detiene y la quema dura más en tiempo de pared,
    pero la CPU entregada sigue siendo d. Se consulta el reloj cada ~10 µs
    (unas 200 sumas por vuelta en un i5-7200U; el valor exacto no importa).
    """
    t0 = time.thread_time()
    fin = t0 + d
    x = 0
    while time.thread_time() < fin:
        for i in range(200):
            x += i * i
    return time.thread_time() - t0


def _respuesta(r: int, cpu: float, t_in: int) -> Response:
    t_out = time.monotonic_ns()
    r = max(0, min(int(r), R_MAX))
    return Response(
        content=_BUF[:r],
        media_type="application/octet-stream",
        headers={"x-cpu-s": f"{cpu:.9f}", "x-t-in-ns": str(t_in),
                 "x-t-out-ns": str(t_out), "x-modo": MODO},
    )


if MODO == "fifo":
    @app.get("/t")
    async def t_fifo(d: float = Query(0.0, ge=0.0, le=10.0), r: int = Query(0, ge=0)):
        t_in = time.monotonic_ns()
        cpu = quemar(d) if d > 0 else 0.0
        return _respuesta(r, cpu, t_in)

elif MODO == "ps":
    @app.get("/t")
    def t_ps(d: float = Query(0.0, ge=0.0, le=10.0), r: int = Query(0, ge=0)):
        t_in = time.monotonic_ns()
        cpu = quemar(d) if d > 0 else 0.0
        return _respuesta(r, cpu, t_in)

else:
    raise SystemExit(f"MODO desconocido: {MODO!r} (usar fifo o ps)")


@app.get("/salud")
async def salud():
    import anyio.to_thread
    return {"modo": MODO, "switch_s": sys.getswitchinterval(),
            "hilos": anyio.to_thread.current_default_thread_limiter().total_tokens,
            "pid": os.getpid()}
