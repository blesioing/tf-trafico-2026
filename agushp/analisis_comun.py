"""Funciones estadísticas y de utilería que comparten los dos integrantes.

Si el integrante 1 ya tiene su propio analisis_comun.py, unir los dos: los nombres
de esta versión son ic_t, medias_lotes, clopper_pearson, semilla, h2_params,
leer_cpu_stat y ruta_cgroup.
"""
from __future__ import annotations

import math
import subprocess
import zlib
from pathlib import Path

import numpy as np
from scipy import stats


# ---------------------------------------------------------------- semillas
def semilla(nombre: str) -> int:
    """Semilla reproducible derivada del nombre de la corrida (no usar hash())."""
    return zlib.crc32(nombre.encode("utf-8"))


# ---------------------------------------------------------------- IC
def ic_t(valores, conf: float = 0.95):
    """IC t de Student entre repeticiones independientes.

    Devuelve (media, semiancho, n). Con n = 1 el semiancho es nan.
    """
    x = np.asarray(valores, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return math.nan, math.nan, 0
    m = float(x.mean())
    if n == 1:
        return m, math.nan, 1
    h = stats.t.ppf(0.5 + conf / 2, n - 1) * x.std(ddof=1) / math.sqrt(n)
    return m, float(h), n


def medias_lotes(serie, k: int = 20, conf: float = 0.95):
    """Medias por lotes (batch means) para una serie correlacionada.

    Parte la serie, en orden de llegada, en k lotes contiguos de igual tamaño y
    trata las k medias como independientes. Devuelve un dict con la media, el
    semiancho del IC, la autocorrelación de lag 1 de las medias (si es grande, los
    lotes son cortos y la corrida no alcanza) y el semiancho ingenuo s/√n, para
    mostrar cuánto lo subestima.
    """
    x = np.asarray(serie, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x) // k * k
    if n < 2 * k:
        return {"media": float(np.mean(x)) if len(x) else math.nan,
                "semiancho": math.nan, "rho1_lotes": math.nan,
                "semiancho_ingenuo": math.nan, "k": k, "n": len(x)}
    lotes = x[:n].reshape(k, -1).mean(axis=1)
    m = float(lotes.mean())
    h = stats.t.ppf(0.5 + conf / 2, k - 1) * lotes.std(ddof=1) / math.sqrt(k)
    r1 = autocorr1(lotes)
    ing = stats.norm.ppf(0.5 + conf / 2) * x.std(ddof=1) / math.sqrt(len(x))
    return {"media": m, "semiancho": float(h), "rho1_lotes": r1,
            "semiancho_ingenuo": float(ing), "k": k, "n": len(x)}


def autocorr1(x) -> float:
    x = np.asarray(x, dtype=float)
    if len(x) < 3:
        return math.nan
    x = x - x.mean()
    d = float((x * x).sum())
    return float((x[:-1] * x[1:]).sum() / d) if d > 0 else math.nan


def clopper_pearson(k: int, n: int, conf: float = 0.95):
    """IC exacto de una proporción k/n."""
    a = 1 - conf
    lo = 0.0 if k == 0 else stats.beta.ppf(a / 2, k, n - k + 1)
    hi = 1.0 if k == n else stats.beta.ppf(1 - a / 2, k + 1, n - k)
    return float(lo), float(hi)


def error_pct(medido, teorico) -> float:
    return 100.0 * (medido - teorico) / teorico


# ---------------------------------------------------------------- demandas
def h2_params(media: float, c2: float):
    """Hiperexponencial balanceada: devuelve (p1, media1, media2)."""
    p1 = 0.5 * (1 + math.sqrt((c2 - 1) / (c2 + 1)))
    return p1, media / (2 * p1), media / (2 * (1 - p1))


def sortear_demanda(rng, dist: str, media: float, n: int, c2: float = 4.0):
    if dist == "det":
        return np.full(n, media)
    if dist == "exp":
        return rng.exponential(media, n)
    if dist == "h2":
        p1, m1, m2 = h2_params(media, c2)
        elige = rng.random(n) < p1
        return np.where(elige, rng.exponential(m1, n), rng.exponential(m2, n))
    raise ValueError(dist)


# ---------------------------------------------------------------- cgroups v2
_RAICES = ["/sys/fs/cgroup/system.slice/docker-{id}.scope",   # driver systemd
           "/sys/fs/cgroup/docker/{id}",                       # driver cgroupfs
           "/sys/fs/cgroup/docker.slice/docker-{id}.scope"]


def ruta_cgroup(contenedor: str) -> Path:
    """Carpeta del cgroup v2 de un contenedor, vista desde el host."""
    cid = subprocess.run(["docker", "inspect", "-f", "{{.Id}}", contenedor],
                         capture_output=True, text=True, check=True).stdout.strip()
    for r in _RAICES:
        p = Path(r.format(id=cid))
        if (p / "cpu.stat").exists():
            return p
    hits = list(Path("/sys/fs/cgroup").rglob(f"*{cid}*/cpu.stat"))
    if hits:
        return hits[0].parent
    raise FileNotFoundError(f"no encuentro el cgroup de {contenedor} ({cid[:12]})")


def leer_cpu_stat(carpeta) -> dict:
    """Lee cpu.stat: usage_usec, user_usec, system_usec, nr_periods, nr_throttled,
    throttled_usec (y lo que traiga el kernel)."""
    d = {}
    for linea in Path(carpeta, "cpu.stat").read_text().split("\n"):
        if linea.strip():
            k, v = linea.split()
            d[k] = int(v)
    return d


def leer_cpu_max(carpeta) -> str:
    """cpu.max: 'cupo período' en µs, o 'max período'."""
    return Path(carpeta, "cpu.max").read_text().strip()
