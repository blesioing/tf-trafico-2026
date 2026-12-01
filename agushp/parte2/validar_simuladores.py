#!/usr/bin/env python3
"""Valida los simuladores de sim/colas.py con datos sintéticos contra las fórmulas.

  - PS contra M/M/1-PS, M/D/1-PS y M/H2/1-PS: E[T] = E[S]/(1-ρ) en los tres
    (insensibilidad) y E[T|S] = S/(1-ρ) (pendiente 1/(1-ρ)).
  - Lindley contra M/M/1 y M/D/1 (P-K).
  - Tándem contra Jackson (dos M/M/1 en serie).

Cada caso usa 400 000 pedidos y descarta los primeros 10 000. El IC es de medias
por lotes (20 lotes). Un simulador pasa si la fórmula cae dentro del IC o el
error es menor que 2 %.

Uso: python3 parte2/validar_simuladores.py [carpeta_salida]   (por defecto results/validacion)
"""
import sys
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Raíz del repo: la carpeta que tiene compose.http.yaml (este archivo puede estar en
# la raíz o en parte2/). Se agrega al path para importar analisis_comun, maquina y sim.
RAIZ = Path(__file__).resolve().parent
if not (RAIZ / "compose.http.yaml").exists():
    RAIZ = RAIZ.parent
sys.path.insert(0, str(RAIZ))

from analisis_comun import medias_lotes, sortear_demanda, semilla  # noqa: E402
from sim.colas import lindley, ps, tandem, pk, mm1_ps, jackson2  # noqa: E402

N, CAL, ES = 400_000, 10_000, 1.0
out = Path(sys.argv[1]) if len(sys.argv) > 1 else RAIZ / "results" / "validacion"
out.mkdir(parents=True, exist_ok=True)
filas, ok_total = [], True


def fila(caso, rho, med, teo):
    global ok_total
    err = 100 * (med["media"] - teo) / teo
    dentro = abs(med["media"] - teo) <= med["semiancho"]
    ok = dentro or abs(err) < 2
    ok_total &= ok
    filas.append(f"| {caso} | {rho} | {teo:.3f} | {med['media']:.3f} ± {med['semiancho']:.3f} "
                 f"| {err:+.2f} % | {'sí' if ok else '**NO**'} |")


pend = []
for rho in (0.5, 0.7, 0.9):
    lam = rho / ES
    for dist in ("det", "exp", "h2"):
        rng = np.random.default_rng(semilla(f"val-{dist}-{rho}"))
        a = np.cumsum(rng.exponential(1 / lam, N))
        s = sortear_demanda(rng, dist, ES, N, c2=4.0)
        # PS
        _, T = ps(a, s)
        fila(f"PS M/{dist}/1", rho, medias_lotes(T[CAL:]), mm1_ps(lam, ES))
        if dist != "det":
            sl = np.polyfit(s[CAL:], T[CAL:], 1)[0]
            pend.append((dist, rho, sl, 1 / (1 - rho)))
        # Lindley (solo det y exp: M/D/1, M/M/1; H2 también vale con P-K)
        _, T = lindley(a, s)
        ES2 = {"det": ES**2, "exp": 2 * ES**2, "h2": (1 + 4.0) * ES**2}[dist]
        fila(f"FIFO M/{dist}/1", rho, medias_lotes(T[CAL:]), pk(lam, ES, ES2))

# Tándem M/M/1 -> M/M/1
for r1, r2 in ((0.5, 0.5), (0.5, 0.7), (0.7, 0.5), (0.7, 0.7)):
    lam = 1.0
    rng = np.random.default_rng(semilla(f"val-tandem-{r1}-{r2}"))
    a = np.cumsum(rng.exponential(1 / lam, N))
    s1 = rng.exponential(r1 / lam, N)
    s2 = rng.exponential(r2 / lam, N)
    for e2 in ("fifo", "ps"):
        _, _, T = tandem(a, s1, s2, etapa2=e2)
        fila(f"Tándem M/M/1→{e2.upper()}", f"{r1}/{r2}", medias_lotes(T[CAL:]),
             jackson2(lam, r1 / lam, r2 / lam))

# Gráfico: E[T|S] en PS con H2, ρ = 0.9
rho = 0.9
rng = np.random.default_rng(semilla("val-fig"))
a = np.cumsum(rng.exponential(1 / rho, N))
s = sortear_demanda(rng, "h2", ES, N)
_, T = ps(a, s)
bordes = np.quantile(s[CAL:], np.linspace(0, 1, 21))
idx = np.digitize(s[CAL:], bordes[1:-1])
xs = [s[CAL:][idx == i].mean() for i in range(20)]
ys = [T[CAL:][idx == i].mean() for i in range(20)]
fig, ax = plt.subplots(figsize=(6, 4))
ax.plot(xs, ys, "o", label="simulación PS (H₂, ρ=0.9)")
xx = np.linspace(0, max(xs), 50)
ax.plot(xx, xx / (1 - rho), "-", label="S/(1−ρ)")
ax.set_xlabel("S (unidades de E[S])"); ax.set_ylabel("E[T | S]")
ax.legend(); ax.grid(alpha=.3); fig.tight_layout()
fig.savefig(out / "ps_ET_dado_S.png", dpi=130)

txt = ["# Validación de simuladores con datos sintéticos", "",
       f"{N} pedidos por caso, se descartan {CAL}; IC 95 % de medias por lotes (20 lotes); E[S] = 1.", "",
       "| Caso | ρ | Fórmula | Simulación | Error | Pasa |", "|---|---|---|---|---|---|", *filas, "",
       "## Pendiente de E[T|S] en PS", "", "| Distribución | ρ | Pendiente | 1/(1−ρ) |", "|---|---|---|---|",
       *[f"| {d} | {r} | {p:.3f} | {t:.3f} |" for d, r, p, t in pend], "",
       f"Resultado: {'todos pasan' if ok_total else 'HAY CASOS QUE NO PASAN'}."]
(out / "resumen.md").write_text("\n".join(txt) + "\n")
print("\n".join(txt))
sys.exit(0 if ok_total else 1)
