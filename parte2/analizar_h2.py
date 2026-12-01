#!/usr/bin/env python3
"""Análisis de H2 (M/G/1 FIFO) en jesiblesio. Solo lee lo que guardó el runner.

  python3 analizar_h2.py validar                       # valida el simulador de Lindley (sintético)
  python3 analizar_h2.py results/h2/serie1             # analiza la serie y guarda figuras
  python3 analizar_h2.py results/h2/serie1 --ver       # además abre las figuras interactivas

Para cada corrida (solo pedidos de la fase "medicion"):
  S_k   = (t_out - t_in) del handler + s0 de esa corrida, donde
          s0 = (CPU del cgroup de api1 - Σ CPU de los handlers) / pedidos atendidos
  T_k   = t_resp - t_env, el tiempo de respuesta que ve el cliente
  c0    = parte de T que queda fuera del servidor (red + cliente), de la H1 corta
  P-K   = E[S] + λ E[S²] / (2(1-ρ)) + c0, con λ, E[S], E[S²] MEDIDOS en la corrida
  Lindley: libre = max(a_k, libre) + S_k con a_k = t_env, más c0 (sobre todos los pedidos,
           calentamiento incluido, y se promedia la fase de medición)
IC dentro de la corrida: medias por lotes (20 lotes). IC entre repeticiones: t de Student.
Salida en <serie>/analisis/: resumen.md, corridas.csv, celdas.csv y figuras PNG.
"""
import csv
import json
import sys
from pathlib import Path

import matplotlib
import numpy as np
from scipy import stats

if "--ver" not in sys.argv:
    matplotlib.use("Agg")
import matplotlib.pyplot as plt

N_LOTES = 20
CONEXIONES_PREVIAS = 300   # pedidos vacíos con que el generador abre las conexiones
C2_TEORICO = {"det": 0.0, "exp": 1.0, "h2": 4.0}
COLOR = {"det": "#257de0", "exp": "#f47230", "h2": "#00b894"}   # orden fijo de la paleta
NOMBRE = {"det": "determinista", "exp": "exponencial", "h2": "H₂ (c² = 4)"}
TXT2 = "#666666"

plt.rcParams.update({
    "figure.dpi": 110, "savefig.dpi": 150, "font.size": 10,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": TXT2, "axes.labelcolor": "#191919",
    "xtick.color": TXT2, "ytick.color": TXT2,
    "axes.grid": True, "grid.color": "#e6e6e6", "grid.linewidth": 0.8,
    "lines.linewidth": 2, "lines.markersize": 7, "legend.frameon": False,
})


# ---------------- herramientas comunes ----------------

def lindley(a, s):
    """Tiempo en el sistema de cada pedido en una FIFO de un servidor."""
    T = np.empty(len(a))
    libre = -np.inf
    for k in range(len(a)):
        libre = max(a[k], libre) + s[k]
        T[k] = libre - a[k]
    return T


def pk(lam, es, es2):
    rho = lam * es
    return es + lam * es2 / (2 * (1 - rho)) if rho < 1 else np.inf


def medias_por_lotes(x, n_lotes=N_LOTES):
    """Media, semiancho del IC 95 % y autocorrelación lag 1 de las medias de lotes."""
    m = len(x) // n_lotes
    lotes = x[: m * n_lotes].reshape(n_lotes, m).mean(axis=1)
    se = lotes.std(ddof=1) / np.sqrt(n_lotes)
    r1 = np.corrcoef(lotes[:-1], lotes[1:])[0, 1]
    return lotes.mean(), stats.t.ppf(0.975, n_lotes - 1) * se, r1


def ic_t(valores):
    v = np.asarray(valores, float)
    if len(v) < 2:
        return v.mean(), np.nan
    return v.mean(), stats.t.ppf(0.975, len(v) - 1) * v.std(ddof=1) / np.sqrt(len(v))


def leer_pedidos(ruta):
    with open(ruta) as fh:
        filas = list(csv.DictReader(fh))
    ok = [f for f in filas if f["status"] == "200"]
    col = lambda nombre, fs: np.array([float(f[nombre]) for f in fs])
    return {
        "n_total": len(filas),
        "errores": len(filas) - len(ok),
        "cpu_total_handlers": col("cpu_s", ok).sum(),
        "ok": ok,
        "med": [f for f in ok if f["fase"] == "medicion"],
        "col": col,
        "t_primero": min(int(f["t_env_ns"]) for f in filas),
        "t_ultimo": max(int(f["t_resp_ns"]) for f in ok),
    }


def delta_cpu_api1(meta):
    a = meta["cpu_stat_antes"]["api1"]
    d = meta["cpu_stat_despues"]["api1"]
    return (d["usage_usec"] - a["usage_usec"]) / 1e6, d["nr_throttled"] - a["nr_throttled"]


# ---------------- c0 desde la H1 corta ----------------

def calibracion_h1c(raiz):
    s0s, c0s = [], []
    for p in sorted(Path(raiz).glob("h1c/*/h1c_d0ms_r*/meta.json")):
        meta = json.loads(p.read_text())
        if not meta.get("ok"):
            continue
        ped = leer_pedidos(p.parent / "pedidos.csv")
        cpu, _ = delta_cpu_api1(meta)
        s0 = (cpu - ped["cpu_total_handlers"]) / (ped["n_total"] + 1)
        med = ped["med"]
        col = ped["col"]
        T = (col("t_resp_ns", med) - col("t_env_ns", med)) / 1e9
        h = (col("t_out_ns", med) - col("t_in_ns", med)) / 1e9
        s0s.append(s0)
        c0s.append(np.mean(T - h) - s0)
    if not s0s:
        sys.exit("No encontré la H1 corta (results/h1c/...). Se necesita para c0.")
    return float(np.mean(s0s)), float(np.mean(c0s)), len(s0s)


# ---------------- una corrida ----------------

def analizar_corrida(dir_corrida, c0):
    meta = json.loads((dir_corrida / "meta.json").read_text())
    p = meta["params"]
    ped = leer_pedidos(dir_corrida / "pedidos.csv")
    med, col = ped["med"], ped["col"]
    cpu, throttled = delta_cpu_api1(meta)
    atendidos = ped["n_total"] + CONEXIONES_PREVIAS
    s0 = (cpu - ped["cpu_total_handlers"]) / atendidos

    # Lindley se corre sobre TODOS los pedidos (también el calentamiento), para que llegue
    # a la fase de medición con la misma cola que tuvo el servidor real.
    todos = ped["ok"]
    a_todos = col("t_env_ns", todos) / 1e9
    s_todos = (col("t_out_ns", todos) - col("t_in_ns", todos)) / 1e9 + s0
    es_med = np.array([f["fase"] == "medicion" for f in todos])
    o = np.argsort(a_todos, kind="stable")
    T_lindley_todos = lindley(a_todos[o] - a_todos[o][0], s_todos[o]) + c0
    T_lindley = T_lindley_todos[es_med[o]]

    t_env = col("t_env_ns", med) / 1e9
    t_prog = col("t_prog_ns", med) / 1e9
    T = (col("t_resp_ns", med) - col("t_env_ns", med)) / 1e9
    S = (col("t_out_ns", med) - col("t_in_ns", med)) / 1e9 + s0
    orden = np.argsort(t_env, kind="stable")
    t_env, t_prog, T, S = t_env[orden], t_prog[orden], T[orden], S[orden]
    t_in = (col("t_in_ns", med) / 1e9)[orden]

    duracion = t_env[-1] - t_env[0]
    lam = (len(t_env) - 1) / duracion
    es, es2 = S.mean(), (S ** 2).mean()
    rho = lam * es
    c2 = max(es2 / es ** 2 - 1, 0.0)
    rho_cg = cpu / ((ped["t_ultimo"] - ped["t_primero"]) / 1e9)

    a = t_env - t_env[0]
    mT, hT, r1 = medias_por_lotes(T)
    mL = T_lindley.mean()
    interllegadas = np.diff(t_env)

    return {
        "nombre": meta["nombre"], "dist": p["dist"], "rho_nominal": p["rho"], "rep": p["rep"],
        "pedidos": len(T), "errores": ped["errores"],
        "lambda_medida": lam, "lambda_pedida": p["lam"],
        "s0_ms": s0 * 1e3, "E_S_ms": es * 1e3, "c2_S": c2,
        "rho_medido": rho, "rho_cgroup": rho_cg, "nr_throttled": throttled,
        "E_T_ms": mT * 1e3, "IC95_lotes_ms": hT * 1e3, "r1_lotes": r1,
        "PK_ms": (pk(lam, es, es2) + c0) * 1e3,
        "PK_nominal_ms": (pk(p["lam"], p["E_S_s"], p["E_S_s"] ** 2 * (1 + C2_TEORICO[p["dist"]])) + c0) * 1e3,
        "Lindley_ms": mL * 1e3,
        "fuera_de_orden_pc": 100 * np.mean(np.diff(t_in) < 0),
        "atraso_mediana_ms": np.median(t_env - t_prog) * 1e3,
        "atraso_p99_ms": np.percentile(t_env - t_prog, 99) * 1e3,
        "_T": T, "_a": a, "_inter": interllegadas, "_atraso": t_env - t_prog, "_TL": T_lindley,
    }


# ---------------- tablas ----------------

def tabla_md(filas, columnas, formatos):
    enc = "| " + " | ".join(c for c, _ in columnas) + " |"
    sep = "|" + "|".join("---" for _ in columnas) + "|"
    cuerpo = ["| " + " | ".join(formatos.get(k, "{}").format(f[k]) for _, k in columnas) + " |"
              for f in filas]
    return "\n".join([enc, sep] + cuerpo)


def imprimir(titulo, texto):
    print("\n" + titulo)
    print("=" * len(titulo))
    print(texto)


# ---------------- figuras ----------------

def fig_et_vs_rho(celdas, salida):
    fig, ejes = plt.subplots(1, 3, figsize=(13, 4.2), sharey=False)
    rr = np.linspace(0.3, 0.95, 200)
    for ax, dist in zip(ejes, ["det", "exp", "h2"]):
        cs = sorted([c for c in celdas if c["dist"] == dist], key=lambda c: c["rho"])
        x = [c["rho_medido"] for c in cs]
        es = np.mean([c["E_S_ms"] for c in cs])
        c2 = C2_TEORICO[dist]
        ax.plot(rr, es * (1 + rr / (1 - rr) * (1 + c2) / 2), color=TXT2, lw=1.2, ls="--",
                label=f"P-K con c² = {c2:g} y E[S] = {es:.2f} ms")
        x = np.array(x)
        ax.plot(x + 0.008, [c["Lindley_ms"] for c in cs], "s", mfc="white", mec=COLOR[dist], mew=2,
                ms=8, label="Lindley con la traza")
        ax.plot(x - 0.008, [c["PK_ms"] for c in cs], "D", color=TXT2, ms=6, label="P-K con S medido")
        ax.errorbar(x, [c["E_T_ms"] for c in cs], yerr=[c["IC95_rep_ms"] for c in cs],
                    fmt="o", color=COLOR[dist], ms=8, capsize=4, lw=1.5, label="medido (IC 95 % reps)")
        ax.set_title(NOMBRE[dist], loc="left", fontsize=11)
        ax.set_xlabel("ρ medido = λ·E[S]")
        ax.set_xlim(0.45, 0.95)
        ax.set_ylim(0, None)
    ejes[0].set_ylabel("E[T] (ms)")
    ejes[0].legend(loc="upper left", fontsize=8.5)
    fig.suptitle("H2 – Tiempo de respuesta medio contra ρ", x=0.01, ha="left", fontsize=12)
    fig.tight_layout()
    fig.savefig(salida / "fig1_ET_vs_rho.png")
    return fig


def fig_error(corridas, salida):
    fig, ejes = plt.subplots(1, 2, figsize=(11, 4), sharey=True)
    for ax, ref, titulo in [(ejes[0], "PK_ms", "Medido contra P-K (S medido)"),
                            (ejes[1], "Lindley_ms", "Medido contra Lindley (traza)")]:
        ax.axhline(0, color=TXT2, lw=1)
        for dist in ["det", "exp", "h2"]:
            cs = [c for c in corridas if c["dist"] == dist]
            ax.plot([c["rho_medido"] for c in cs],
                    [100 * (c["E_T_ms"] / c[ref] - 1) for c in cs], "o",
                    color=COLOR[dist], label=NOMBRE[dist])
        ax.set_title(titulo, loc="left", fontsize=11)
        ax.set_xlabel("ρ medido")
    ejes[0].set_ylabel("error relativo (%)")
    ejes[0].legend(fontsize=9)
    fig.suptitle("H2 – Desvío de cada corrida respecto del modelo", x=0.01, ha="left", fontsize=12)
    fig.tight_layout()
    fig.savefig(salida / "fig2_error_vs_modelo.png")
    return fig


def fig_c2(corridas, salida):
    """Espera normalizada E[W]/E[S] contra ρ/(1-ρ): P-K predice rectas de pendiente (1+c²)/2."""
    fig, ax = plt.subplots(figsize=(6.5, 4.5))
    xmax = 0
    for dist in ["det", "exp", "h2"]:
        cs = [c for c in corridas if c["dist"] == dist]
        x = np.array([c["rho_medido"] / (1 - c["rho_medido"]) for c in cs])
        y = np.array([(c["E_T_ms"] - c["E_S_ms"] - c["c0_ms"]) / c["E_S_ms"] for c in cs])
        xmax = max(xmax, x.max())
        pend = np.mean([(1 + c["c2_S"]) / 2 for c in cs])
        xx = np.linspace(0, x.max() * 1.05, 50)
        ax.plot(xx, pend * xx, color=COLOR[dist], lw=1.2, ls="--")
        ax.plot(x, y, "o", color=COLOR[dist],
                label=f"{NOMBRE[dist]}: c² medido ≈ {abs(np.mean([c['c2_S'] for c in cs])):.2f}")
    ax.set_xlabel("ρ / (1 − ρ)")
    ax.set_ylabel("E[W] / E[S]  (espera en servicios medios)")
    ax.set_title("H2 – Efecto de c²: P-K predice pendiente (1 + c²)/2", loc="left", fontsize=11)
    ax.legend(fontsize=9)
    ax.set_xlim(0, xmax * 1.08)
    ax.set_ylim(0, None)
    fig.tight_layout()
    fig.savefig(salida / "fig3_efecto_c2.png")
    return fig


def fig_generador(corr, salida):
    fig, ejes = plt.subplots(1, 2, figsize=(11, 4))
    at = np.sort(corr["_atraso"] * 1e3)
    ejes[0].plot(at, np.arange(1, len(at) + 1) / len(at), color=COLOR["exp"])
    ejes[0].set_xlabel("atraso del envío respecto del instante sorteado (ms)")
    ejes[0].set_ylabel("proporción acumulada")
    ejes[0].set_title(f"Atraso de los envíos ({corr['nombre']})", loc="left", fontsize=11)
    inter = np.sort(corr["_inter"] * 1e3)
    q = stats.expon.ppf((np.arange(1, len(inter) + 1) - 0.5) / len(inter), scale=inter.mean())
    ejes[1].plot(q, inter, ".", color=COLOR["exp"], ms=3)
    lim = max(q.max(), inter.max())
    ejes[1].plot([0, lim], [0, lim], color=TXT2, lw=1, ls="--")
    ejes[1].set_xlabel("cuantil exponencial teórico (ms)")
    ejes[1].set_ylabel("interllegada real (ms)")
    ejes[1].set_title("Q-Q de las interllegadas reales", loc="left", fontsize=11)
    fig.tight_layout()
    fig.savefig(salida / "fig4_generador.png")
    return fig


def fig_traza(corr, salida):
    fig, ax = plt.subplots(figsize=(11, 3.8))
    ax.plot(corr["_a"], corr["_T"] * 1e3, lw=0.6, color=COLOR[corr["dist"]], label="medido")
    ax.plot(corr["_a"], corr["_TL"] * 1e3, lw=0.6, color=TXT2, alpha=0.8, label="Lindley con la traza")
    ax.set_xlabel("tiempo desde el fin del calentamiento (s)")
    ax.set_ylabel("T (ms)")
    ax.set_title(f"Tiempo de respuesta de cada pedido – {corr['nombre']}", loc="left", fontsize=11)
    ax.legend(fontsize=9, loc="upper right")
    fig.tight_layout()
    fig.savefig(salida / "fig5_traza_rho09.png")
    return fig


# ---------------- validación del simulador ----------------

def validar():
    rng = np.random.default_rng(2026)
    n, es = 1_000_000, 1.0
    filas = []
    for nombre, c2 in [("M/M/1", 1.0), ("M/D/1", 0.0)]:
        for rho in [0.5, 0.7, 0.8, 0.9]:
            a = np.cumsum(rng.exponential(es / rho, n))
            s = rng.exponential(es, n) if c2 == 1 else np.full(n, es)
            T = lindley(a, s)[n // 10:]
            teo = es * (1 + rho / (1 - rho) * (1 + c2) / 2)
            m, h, _ = medias_por_lotes(T)
            filas.append({"modelo": nombre, "rho": rho, "teo": teo, "sim": m, "ic": h,
                          "err": 100 * (m / teo - 1), "dentro": "sí" if abs(m - teo) <= h else "no"})
    tabla = tabla_md(filas, [("Modelo", "modelo"), ("ρ", "rho"), ("E[T] teórico", "teo"),
                             ("E[T] Lindley", "sim"), ("IC 95 % (lotes)", "ic"),
                             ("error %", "err"), ("¿teórico dentro del IC?", "dentro")],
                     {"rho": "{:.1f}", "teo": "{:.3f}", "sim": "{:.3f}", "ic": "±{:.3f}",
                      "err": "{:+.2f}"})
    imprimir("Validación del simulador de Lindley (10⁶ pedidos, E[S] = 1, primeros 10 % descartados)",
             tabla)


# ---------------- principal ----------------

def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if sys.argv[1] == "validar":
        validar()
        return
    serie = Path(sys.argv[1])
    raiz = serie.parents[1]          # .../results
    salida = serie / "analisis"
    salida.mkdir(exist_ok=True)

    s0_h1, c0, n_h1 = calibracion_h1c(raiz)
    imprimir("Calibración (H1 corta, D = 0, lazo cerrado)",
             f"s0 = {s0_h1*1e3:.3f} ms   c0 = {c0*1e3:.3f} ms   ({n_h1} repeticiones)")

    corridas = []
    for d in sorted(serie.iterdir()):
        if (d / "meta.json").exists() and (d / "pedidos.csv").exists():
            c = analizar_corrida(d, c0)
            c["c0_ms"] = c0 * 1e3
            corridas.append(c)
    corridas.sort(key=lambda c: (c["dist"], c["rho_nominal"], c["rep"]))

    cols = [("Corrida", "nombre"), ("pedidos", "pedidos"), ("ρ medido", "rho_medido"),
            ("ρ cgroup", "rho_cgroup"), ("s0 (ms)", "s0_ms"), ("E[S] (ms)", "E_S_ms"),
            ("c² de S", "c2_S"), ("E[T] (ms)", "E_T_ms"), ("IC 95 % lotes", "IC95_lotes_ms"),
            ("r1 lotes", "r1_lotes"), ("P-K (ms)", "PK_ms"), ("Lindley (ms)", "Lindley_ms")]
    fmt = {"rho_medido": "{:.3f}", "rho_cgroup": "{:.3f}", "s0_ms": "{:.3f}", "E_S_ms": "{:.2f}",
           "c2_S": "{:.2f}", "E_T_ms": "{:.1f}", "IC95_lotes_ms": "±{:.1f}", "r1_lotes": "{:+.2f}",
           "PK_ms": "{:.1f}", "Lindley_ms": "{:.1f}"}
    t_corridas = tabla_md(corridas, cols, fmt)
    imprimir("Corridas (fase de medición)", t_corridas)

    # celdas: media de las repeticiones
    celdas = []
    for dist in ["det", "exp", "h2"]:
        for rho in sorted({c["rho_nominal"] for c in corridas}):
            cs = [c for c in corridas if c["dist"] == dist and c["rho_nominal"] == rho]
            if not cs:
                continue
            m, h = ic_t([c["E_T_ms"] for c in cs])
            cel = {"dist": dist, "rho": rho, "reps": len(cs),
                   "rho_medido": np.mean([c["rho_medido"] for c in cs]),
                   "E_S_ms": np.mean([c["E_S_ms"] for c in cs]),
                   "c2_S": np.mean([c["c2_S"] for c in cs]),
                   "E_T_ms": m, "IC95_rep_ms": h,
                   "PK_ms": np.mean([c["PK_ms"] for c in cs]),
                   "PK_nominal_ms": np.mean([c["PK_nominal_ms"] for c in cs]),
                   "Lindley_ms": np.mean([c["Lindley_ms"] for c in cs])}
            cel["err_PK"] = 100 * (cel["E_T_ms"] / cel["PK_ms"] - 1)
            cel["err_Lindley"] = 100 * (cel["E_T_ms"] / cel["Lindley_ms"] - 1)
            cel["err_PK_nominal"] = 100 * (cel["E_T_ms"] / cel["PK_nominal_ms"] - 1)
            celdas.append(cel)
    cols_c = [("Dist.", "dist"), ("ρ", "rho"), ("ρ medido", "rho_medido"), ("c² de S", "c2_S"),
              ("E[T] medido (ms)", "E_T_ms"), ("IC 95 % reps", "IC95_rep_ms"),
              ("P-K S medido", "PK_ms"), ("error", "err_PK"),
              ("Lindley", "Lindley_ms"), ("error", "err_Lindley"),
              ("P-K nominal", "PK_nominal_ms"), ("error", "err_PK_nominal")]
    fmt_c = {"rho": "{:.1f}", "rho_medido": "{:.3f}", "c2_S": "{:.2f}", "E_T_ms": "{:.1f}",
             "IC95_rep_ms": "±{:.1f}", "PK_ms": "{:.1f}", "Lindley_ms": "{:.1f}",
             "PK_nominal_ms": "{:.1f}", "err_PK": "{:+.1f} %", "err_Lindley": "{:+.1f} %",
             "err_PK_nominal": "{:+.1f} %"}
    t_celdas = tabla_md(celdas, cols_c, fmt_c)
    imprimir("Celdas (media de las 2 repeticiones)", t_celdas)

    # generador y orden FIFO
    gen = [{"nombre": c["nombre"], "atraso_mediana_ms": c["atraso_mediana_ms"],
            "atraso_p99_ms": c["atraso_p99_ms"], "fuera_de_orden_pc": c["fuera_de_orden_pc"],
            "nr_throttled": c["nr_throttled"],
            "ks_p": stats.kstest(c["_inter"], "expon", args=(0, c["_inter"].mean())).pvalue,
            "cv2_inter": c["_inter"].var() / c["_inter"].mean() ** 2}
           for c in corridas]
    t_gen = tabla_md(gen, [("Corrida", "nombre"), ("atraso mediana (ms)", "atraso_mediana_ms"),
                           ("atraso p99 (ms)", "atraso_p99_ms"),
                           ("c² interllegadas", "cv2_inter"), ("p KS*", "ks_p"),
                           ("% fuera de orden", "fuera_de_orden_pc"), ("nr_throttled", "nr_throttled")],
                     {"atraso_mediana_ms": "{:.3f}", "atraso_p99_ms": "{:.3f}", "cv2_inter": "{:.3f}",
                      "ks_p": "{:.3f}", "fuera_de_orden_pc": "{:.2f}"})
    imprimir("Generador y servicio", t_gen +
             "\n* KS con la media estimada de la misma muestra: es aproximado (correspondería Lilliefors).")

    # archivos
    with open(salida / "corridas.csv", "w", newline="") as fh:
        claves = [k for k in corridas[0] if not k.startswith("_")]
        w = csv.DictWriter(fh, fieldnames=claves)
        w.writeheader()
        w.writerows({k: c[k] for k in claves} for c in corridas)
    with open(salida / "celdas.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(celdas[0]))
        w.writeheader()
        w.writerows(celdas)
    (salida / "resumen.md").write_text(
        f"# H2 – M/G/1 FIFO: resumen\n\nCalibración (H1 corta): s0 = {s0_h1*1e3:.3f} ms, "
        f"c0 = {c0*1e3:.3f} ms.\n\n## Celdas\n\n{t_celdas}\n\n## Corridas\n\n{t_corridas}\n\n"
        f"## Generador y servicio\n\n{t_gen}\n")

    figs = [fig_et_vs_rho(celdas, salida), fig_error(corridas, salida), fig_c2(corridas, salida)]
    alta = max([c for c in corridas if c["dist"] == "exp"], key=lambda c: c["rho_medido"])
    figs.append(fig_generador(alta, salida))
    figs.append(fig_traza(max([c for c in corridas if c["dist"] == "h2"],
                              key=lambda c: c["rho_medido"]), salida))
    print(f"\nTablas y figuras guardadas en {salida}/")
    if "--ver" in sys.argv:
        plt.show()


if __name__ == "__main__":
    main()
