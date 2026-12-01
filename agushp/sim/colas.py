"""Simuladores de traza y fórmulas cerradas para H1, H3 y H4.

Simuladores (alimentados con una traza: llegadas a[k] y servicios s[k] medidos):
  lindley(a, s)        FIFO de un servidor (recursión de Lindley, exacta).
  ps(a, s)             Processor Sharing de un servidor (exacto, con heapq).
  tandem(a, s1, s2)    Dos etapas en serie: CPU (FIFO) -> enlace (FIFO o PS).
  enlace_tbf(...)      Enlace FIFO detrás del token bucket de tc tbf (con su burst).

Fórmulas:
  pk, mm1, mm1_ps, jackson2, cfs_tiempo_pared.

El Lindley de referencia es el del integrante 1; este es el mismo algoritmo, para
que H4 no dependa de importar su archivo.
"""
from __future__ import annotations

import heapq
import math

import numpy as np


# ======================================================================= FIFO
def lindley(a, s):
    """FIFO de un servidor. Devuelve (salidas d, tiempos de respuesta T).

    d_k = max(a_k, d_{k-1}) + s_k. Requiere a ordenado (no decreciente).
    """
    a = np.asarray(a, dtype=float)
    s = np.asarray(s, dtype=float)
    d = np.empty_like(a)
    libre = -math.inf
    for k in range(len(a)):
        libre = max(a[k], libre) + s[k]
        d[k] = libre
    return d, d - a


# ========================================================================= PS
def ps(a, s):
    """Processor Sharing exacto de un servidor de tasa 1.

    Con n trabajos presentes, cada uno recibe 1/n del servidor. Se usa el "tiempo
    virtual" V(t), que avanza a ritmo 1/n(t): todos los trabajos presentes acumulan
    servicio a ese ritmo, así que el trabajo k termina cuando V llega a
    V(a_k) + s_k. Esos valores van en un heap; el menor es el próximo en salir.

    Devuelve (salidas d, tiempos de respuesta T), en el orden de la traza.
    """
    a = np.asarray(a, dtype=float)
    s = np.asarray(s, dtype=float)
    N = len(a)
    d = np.empty(N)
    heap = []                 # (V de fin, índice)
    V = 0.0                   # tiempo virtual
    t = a[0] if N else 0.0    # tiempo real del último evento
    k = 0
    while k < N or heap:
        n = len(heap)
        if n:
            t_fin = t + (heap[0][0] - V) * n      # cuándo sale el primero si no llega nadie
        else:
            t_fin = math.inf
        if k < N and a[k] <= t_fin:
            if n:
                V += (a[k] - t) / n
            t = a[k]
            heapq.heappush(heap, (V + s[k], k))
            k += 1
        else:
            vf, j = heapq.heappop(heap)
            V = vf
            t = t_fin
            d[j] = t
    return d, d - a


# ===================================================================== tándem
def tandem(a, s1, s2, etapa2: str = "fifo", retardo_entre: float = 0.0):
    """Dos colas en serie: CPU (FIFO) y luego el enlace.

    a: llegadas al servidor; s1: servicio de CPU; s2: servicio en el enlace
    (bytes en la trama · 8 / C). La salida de la etapa 1 (más un retardo fijo, si
    se quiere) es la llegada a la etapa 2. etapa2 = "fifo" (respuesta como bloque)
    o "ps" (tramas de varias respuestas intercaladas en la cola del tbf).
    Devuelve (T1, T2, T) por pedido.
    """
    d1, T1 = lindley(a, s1)
    a2 = d1 + retardo_entre
    orden = np.argsort(a2, kind="stable")          # en FIFO ya viene ordenado
    sim = lindley if etapa2 == "fifo" else ps
    d2o, _ = sim(a2[orden], np.asarray(s2, float)[orden])
    d2 = np.empty_like(d2o)
    d2[orden] = d2o
    T2 = d2 - a2
    return T1, T2, d2 - np.asarray(a, float)


def enlace_tbf(a2, bytes_cable, C, burst):
    """Enlace FIFO (por respuesta) detrás de un token bucket de tc tbf.

    Mientras el enlace está ocioso el balde se llena a C/8 bytes/s hasta `burst`
    bytes; una respuesta que llega con el enlace ocioso manda esos bytes sin
    esperar (la veth no tiene límite) y el resto a tasa C. Con cola, el balde está
    vacío y todo sale a tasa C. a2 debe venir ordenado. Devuelve las salidas.
    """
    a2 = np.asarray(a2, float)
    W = np.asarray(bytes_cable, float)
    d = np.empty_like(a2)
    libre, tok = -math.inf, float(burst)
    for k in range(len(a2)):
        if a2[k] > libre:                                  # enlace ocioso: se recarga el balde
            if libre > -math.inf:
                tok = min(burst, tok + (a2[k] - libre) * C / 8)
            inicio = a2[k]
        else:
            inicio = libre
        usa = min(tok, W[k])
        tok -= usa
        libre = inicio + (W[k] - usa) * 8 / C
        d[k] = libre
    return d


# ==================================================================== fórmulas
def pk(lam: float, ES: float, ES2: float) -> float:
    """M/G/1 FIFO, Pollaczek-Khinchine: E[T]."""
    rho = lam * ES
    return ES + lam * ES2 / (2 * (1 - rho)) if rho < 1 else math.inf


def mm1(lam: float, ES: float) -> float:
    rho = lam * ES
    return ES / (1 - rho) if rho < 1 else math.inf


def mm1_ps(lam: float, ES: float) -> float:
    """M/G/1-PS: E[T] = E[S]/(1-ρ), sea cual sea la distribución de S."""
    return mm1(lam, ES)


def jackson2(lam: float, ES1: float, ES2: float) -> float:
    """Tándem de dos M/M/1 (Jackson + Burke): suma de dos M/M/1 aisladas."""
    return mm1(lam, ES1) + mm1(lam, ES2)


def cfs_tiempo_pared(D: float, cupo: float, periodo: float = 0.010, fase: float = 0.0,
                     presupuesto0: float | None = None) -> float:
    """Tiempo de pared para obtener D de CPU bajo un cupo de CFS (modelo simple).

    En cada período de largo `periodo` el cgroup puede usar cupo·periodo de CPU;
    al agotarlo queda frenado (throttled) hasta el próximo período, donde se
    recarga el presupuesto. El pedido arranca en la `fase` (0 ≤ fase < periodo)
    del período actual con `presupuesto0` de CPU disponible (por defecto el que
    quede si el cgroup estuvo corriendo desde el inicio del período:
    max(0, cupo·periodo − fase)). No modela el reparto en rebanadas de 5 ms ni el
    burst; sirve para ver de dónde sale la cola de la distribución.
    """
    q = cupo * periodo
    if cupo >= 1:
        return D
    b = max(0.0, q - fase) if presupuesto0 is None else presupuesto0
    t = 0.0
    resto = D
    pos = fase
    while True:
        usable = min(b, periodo - pos)          # no se puede usar más allá del fin del período
        if resto <= usable:
            return t + resto
        resto -= usable
        t += periodo - pos                      # se usa `usable` y se espera al fin del período
        pos = 0.0
        b = q
