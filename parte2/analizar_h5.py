#!/usr/bin/env python3
"""Análisis de H5 (balanceo con HAProxy) en jesiblesio. Solo lee lo que guardó el runner.

  python3 analizar_h5.py validar                       # valida los simuladores (sintético)
  python3 analizar_h5.py results/h5/serie1             # analiza la serie y guarda figuras
  python3 analizar_h5.py results/h5/serie1 --ver       # además abre las figuras interactivas

Por corrida (fase de medición):
  T_k  = t_resp - t_env (cliente); los pedidos con error (timeout de 60 s) se cuentan aparte
  S_k  = (t_out - t_in) del handler + s0 del servidor que lo atendió
  reparto: qué fracción de pedidos atendió cada servidor (cabecera x-srv de HAProxy)
Modelos y simulaciones con la traza (llegadas = t_env medidos, servicios = S medidos):
  sim_<política>   simulación de cada política sobre la misma traza (random1, roundrobin,
                   leastconn = JSQ, random2, central = M/G/K FIFO)
  sim_asignacion   cada pedido al servidor que eligió HAProxy, una FIFO (Lindley) por servidor
  P-K igual        K colas M/G/1 con λ/K (random teórico)
  P-K reparto      K colas M/G/1 con la fracción real de cada servidor
  Erlang C         M/M/K con E[S] medido (cola central)
Todas las simulaciones y fórmulas suman c0 (H1 corta). Salida en <serie>/analisis/.
"""
import csv
import heapq
import json
import math
import sys
from collections import deque
from pathlib import Path

import matplotlib
import numpy as np
from scipy import stats

if "--ver" not in sys.argv:
    matplotlib.use("Agg")
import matplotlib.pyplot as plt

N_LOTES = 20
POLITICAS = ["random1", "random", "random2", "roundrobin", "leastconn", "central"]
NOMBRE = {"random1": "random(1)", "random": "random (HAProxy)", "random2": "random(2)",
          "roundrobin": "roundrobin", "leastconn": "leastconn", "central": "cola central"}
SIM_DE = {"random1": "random1", "random": "random2", "random2": "random2",
          "roundrobin": "roundrobin", "leastconn": "leastconn", "central": "central"}
COLOR = {"medido": "#257de0", "sim": "#f47230", "formula": "#666666"}
TXT2 = "#666666"
plt.rcParams.update({
    "figure.dpi": 110, "savefig.dpi": 150, "font.size": 10,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": TXT2, "xtick.color": TXT2, "ytick.color": TXT2,
    "axes.grid": True, "grid.color": "#e6e6e6", "grid.linewidth": 0.8,
    "lines.linewidth": 2, "lines.markersize": 7, "legend.frameon": False,
})


# ---------------- fórmulas ----------------

def pk(lam, es, es2):
    rho = lam * es
    return es + lam * es2 / (2 * (1 - rho)) if rho < 1 else math.inf


def erlang_c(k, a):
    rho = a / k
    if rho >= 1:
        return 1.0
    suma = sum(a ** i / math.factorial(i) for i in range(k))
    cola = a ** k / math.factorial(k) / (1 - rho)
    return cola / (suma + cola)


def t_erlang_c(k, lam, es):
    a = lam * es
    return es + erlang_c(k, a) * es / (k * (1 - a / k)) if a < k else math.inf


# ---------------- simuladores de despacho ----------------

def simular(politica, a, s, k, rng):
    """Tiempo en el sistema de cada pedido. a ordenado; cada servidor atiende FIFO."""
    n = len(a)
    T = np.empty(n)
    if politica == "central":
        libres = [0.0] * k  # instante en que se libera cada servidor (heap)
        heapq.heapify(libres)
        for i in range(n):
            t = heapq.heappop(libres)
            fin = max(a[i], t) + s[i]
            heapq.heappush(libres, fin)
            T[i] = fin - a[i]
        return T
    libre = np.zeros(k)
    salidas = [deque() for _ in range(k)]  # salidas pendientes de cada servidor
    sorteos = rng.integers(0, k, size=(n, 2))
    for i in range(n):
        if politica in ("leastconn", "random2"):
            for q in salidas:
                while q and q[0] <= a[i]:
                    q.popleft()
        if politica == "random1":
            j = sorteos[i, 0]
        elif politica == "roundrobin":
            j = i % k
        elif politica == "leastconn":
            largos = [len(q) for q in salidas]
            m = min(largos)
            candidatos = [x for x in range(k) if largos[x] == m]
            j = candidatos[i % len(candidatos)]
        elif politica == "random2":
            x, y = sorteos[i]
            if x == y:
                y = (x + 1 + rng.integers(0, k - 1)) % k
            j = x if len(salidas[x]) <= len(salidas[y]) else y
        else:
            raise ValueError(politica)
        fin = max(a[i], libre[j]) + s[i]
        libre[j] = fin
        salidas[j].append(fin)
        T[i] = fin - a[i]
    return T


def simular_asignacion(a, s, srv):
    T = np.empty(len(a))
    libre = {}
    for i in range(len(a)):
        fin = max(a[i], libre.get(srv[i], -np.inf)) + s[i]
        libre[srv[i]] = fin
        T[i] = fin - a[i]
    return T


def medias_por_lotes(x, n_lotes=N_LOTES):
    m = len(x) // n_lotes
    lotes = x[: m * n_lotes].reshape(n_lotes, m).mean(axis=1)
    se = lotes.std(ddof=1) / np.sqrt(n_lotes)
    return lotes.mean(), stats.t.ppf(0.975, n_lotes - 1) * se, np.corrcoef(lotes[:-1], lotes[1:])[0, 1]


def ic_t(v):
    v = np.asarray(v, float)
    return v.mean(), (stats.t.ppf(0.975, len(v) - 1) * v.std(ddof=1) / np.sqrt(len(v))
                      if len(v) > 1 else np.nan)


# ---------------- validación ----------------

def validar():
    rng = np.random.default_rng(2026)
    n, es = 400_000, 1.0
    filas = []
    for k in (2, 4):
        for rho in (0.6, 0.9):
            a = np.cumsum(rng.exponential(es / (rho * k), n))
            s = rng.exponential(es, n)
            for pol, teo, nombre in [("central", t_erlang_c(k, rho * k / es, es), "M/M/K (Erlang C)"),
                                     ("random1", es / (1 - rho), "K × M/M/1 (random)")]:
                T = simular(pol, a, s, k, np.random.default_rng(1))[n // 10:]
                m, h, _ = medias_por_lotes(T)
                filas.append((nombre, k, rho, teo, m, h))
    print("\nValidación de los simuladores de H5 (4·10⁵ pedidos, E[S] = 1, primeros 10 % descartados)")
    print("| Modelo | K | ρ | E[T] teórico | E[T] simulado | IC 95 % (lotes) | error % | ¿teórico dentro del IC? |")
    print("|---|---|---|---|---|---|---|---|")
    for nombre, k, rho, teo, m, h in filas:
        print(f"| {nombre} | {k} | {rho} | {teo:.3f} | {m:.3f} | ±{h:.3f} | {100*(m/teo-1):+.2f} | "
              f"{'sí' if abs(m-teo) <= h else 'no'} |")


# ---------------- una corrida ----------------

def c0_h1c(raiz):
    vals = []
    for p in sorted(Path(raiz).glob("h1c/*/h1c_d0ms_r*/meta.json")):
        m = json.loads(p.read_text())
        if not m.get("ok"):
            continue
        with open(p.parent / "pedidos.csv") as fh:
            f = [r for r in csv.DictReader(fh) if r["status"] == "200"]
        cpu = (m["cpu_stat_despues"]["api1"]["usage_usec"] - m["cpu_stat_antes"]["api1"]["usage_usec"]) / 1e6
        s0 = (cpu - sum(float(r["cpu_s"]) for r in f)) / (len(f) + 1)
        med = [r for r in f if r["fase"] == "medicion"]
        T = np.array([int(r["t_resp_ns"]) - int(r["t_env_ns"]) for r in med]) / 1e9
        h = np.array([int(r["t_out_ns"]) - int(r["t_in_ns"]) for r in med]) / 1e9
        vals.append(np.mean(T - h) - s0)
    return float(np.mean(vals)) if vals else 0.00014


def analizar_corrida(d, c0):
    meta = json.loads((d / "meta.json").read_text())
    p = meta["params"]
    k = p["k"]
    with open(d / "pedidos.csv") as fh:
        filas = list(csv.DictReader(fh))
    ok = [f for f in filas if f["status"] == "200"]
    apis = [f"api{i}" for i in range(1, k + 1)]

    # s0 de cada servidor: CPU del cgroup menos la CPU de sus handlers, por pedido atendido
    cpu_h = {a: 0.0 for a in apis}
    n_srv = {a: 0 for a in apis}
    for f in ok:
        cpu_h[f["srv"]] += float(f["cpu_s"])
        n_srv[f["srv"]] += 1
    previas = int(dict(zip(meta["generador_args"][::2], meta["generador_args"][1::2])).get("--conexiones", 500))
    s0 = {}
    for a in apis:
        cg = (meta["cpu_stat_despues"][a]["usage_usec"] - meta["cpu_stat_antes"][a]["usage_usec"]) / 1e6
        s0[a] = (cg - cpu_h[a]) / (n_srv[a] + previas / k)

    ok.sort(key=lambda f: int(f["t_env_ns"]))
    t_env = np.array([int(f["t_env_ns"]) for f in ok]) / 1e9
    S = np.array([(int(f["t_out_ns"]) - int(f["t_in_ns"])) / 1e9 + s0[f["srv"]] for f in ok])
    srv = [f["srv"] for f in ok]
    med = np.array([f["fase"] == "medicion" for f in ok])
    T = np.array([(int(f["t_resp_ns"]) - int(f["t_env_ns"])) / 1e9 for f in ok])
    a = t_env - t_env[0]
    errores = sum(1 for f in filas if f["fase"] == "medicion" and f["status"] != "200")

    Tm = T[med]
    mT, hT, r1 = medias_por_lotes(Tm)
    dur = t_env[med][-1] - t_env[med][0]
    lam = (med.sum() - 1) / dur
    es, es2 = S[med].mean(), (S[med] ** 2).mean()
    reparto = {x: sum(1 for i in np.flatnonzero(med) if srv[i] == x) / med.sum() for x in apis}

    sims = {}
    for pol in ["random1", "roundrobin", "leastconn", "random2", "central"]:
        sims[pol] = (simular(pol, a, S, k, np.random.default_rng(meta["params"]["semilla"]))[med].mean() + c0)
    sim_asig = simular_asignacion(a, S, srv)[med].mean() + c0

    pk_igual = pk(lam / k, es, es2) + c0
    pk_rep = sum(reparto[x] * pk(lam * reparto[x], es, es2) for x in apis) + c0

    # Tiempo de cada servidor entre el fin de un handler y el comienzo del siguiente, cuando el
    # pedido siguiente ya había llegado (antes del fin). Incluye el costo fijo del pedido; con
    # maxconn 1 incluye además el viaje HAProxy -> servidor, que es tiempo ocioso del servidor.
    huecos = []
    for x in apis:
        idx = [i for i in range(len(ok)) if srv[i] == x]
        tin = np.array([int(ok[i]["t_in_ns"]) for i in idx]) / 1e9
        tout = np.array([int(ok[i]["t_out_ns"]) for i in idx]) / 1e9
        llega = t_env[idx]
        o = np.argsort(tin)
        tin, tout, llega = tin[o], tout[o], llega[o]
        esperaba = llega[1:] + c0 / 2 < tout[:-1]
        huecos.extend((tin[1:] - tout[:-1])[esperaba])
    huecos = np.array(huecos)

    return {
        "nombre": meta["nombre"], "k": k, "politica": p["politica"], "rho_nominal": p["rho"],
        "rep": p["rep"], "pedidos": int(med.sum()), "errores": errores,
        "lambda": lam, "E_S_ms": es * 1e3, "rho_medido": lam * es / k,
        "s0_medio_ms": 1e3 * float(np.mean(list(s0.values()))),
        "E_T_ms": mT * 1e3, "IC95_lotes_ms": hT * 1e3, "r1_lotes": r1,
        "sim_politica_ms": sims[SIM_DE[p["politica"]]] * 1e3,
        "sim_asignacion_ms": sim_asig * 1e3,
        "PK_igual_ms": pk_igual * 1e3, "PK_reparto_ms": pk_rep * 1e3,
        "ErlangC_ms": (t_erlang_c(k, lam, es) + c0) * 1e3,
        **{f"sim_{q}_ms": v * 1e3 for q, v in sims.items()},
        "reparto": reparto,
        "rho_servidores": {x: (meta["cpu_stat_despues"][x]["usage_usec"] - meta["cpu_stat_antes"][x]["usage_usec"])
                           / 1e6 / meta["duracion_pared_s"] for x in apis},
        "hueco_medio_ms": float(huecos.mean() * 1e3) if len(huecos) else float("nan"),
        "hueco_mediana_ms": float(np.median(huecos) * 1e3) if len(huecos) else float("nan"),
        "pedidos_con_espera_pc": 100 * len(huecos) / med.sum(),
    }


# ---------------- salida ----------------

def tabla(filas, cols, fmt):
    out = ["| " + " | ".join(c for c, _ in cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for f in filas:
        out.append("| " + " | ".join(fmt.get(k, "{}").format(f[k]) for _, k in cols) + " |")
    return "\n".join(out)


def imprimir(titulo, texto):
    print("\n" + titulo + "\n" + "=" * len(titulo) + "\n" + texto)


def fig_politicas(celdas, salida):
    fig, ejes = plt.subplots(2, 2, figsize=(12, 8))
    for ax, (k, rho) in zip(ejes.flat, [(2, 0.6), (4, 0.6), (2, 0.9), (4, 0.9)]):
        cs = [c for c in celdas if c["k"] == k and c["rho"] == rho]
        cs.sort(key=lambda c: POLITICAS.index(c["politica"]))
        x = np.arange(len(cs))
        ax.errorbar(x, [c["E_T_ms"] for c in cs], yerr=[c["IC95_rep_ms"] for c in cs], fmt="o",
                    color=COLOR["medido"], capsize=4, lw=1.5, ms=8, label="medido (IC 95 % reps)")
        ax.plot(x + 0.15, [c["sim_politica_ms"] for c in cs], "s", mfc="white", mec=COLOR["sim"],
                mew=2, ms=8, label="simulación de la política")
        ax.plot(x - 0.15, [c["sim_asignacion_ms"] for c in cs], "D", color=COLOR["formula"], ms=6,
                label="simulación con la asignación de HAProxy")
        ec = np.mean([c["ErlangC_ms"] for c in cs])
        mm1 = np.mean([c["PK_igual_ms"] for c in cs])
        ax.axhline(ec, color=TXT2, lw=1, ls="--")
        ax.text(len(cs) - 0.5, ec, " Erlang C", va="bottom", ha="right", color=TXT2, fontsize=8.5)
        ax.axhline(mm1, color=TXT2, lw=1, ls=":")
        ax.text(len(cs) - 0.5, mm1, " K × M/M/1", va="bottom", ha="right", color=TXT2, fontsize=8.5)
        ax.set_yscale("log")
        ax.yaxis.set_major_formatter(matplotlib.ticker.ScalarFormatter())
        ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
        ax.set_xticks(x, [NOMBRE[c["politica"]] for c in cs], rotation=20, fontsize=9)
        ax.set_title(f"K = {k}, ρ = {rho}", loc="left", fontsize=11)
        ax.set_ylabel("E[T] (ms, escala log)")
    h, l = ejes[0, 0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper right", ncol=3, fontsize=9, frameon=False)
    fig.suptitle("H5 – E[T] por política de balanceo", x=0.01, ha="left", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(salida / "fig1_ET_por_politica.png")
    return fig


def fig_reparto(corridas, salida):
    fig, ejes = plt.subplots(1, 2, figsize=(12, 4.2), sharey=True)
    for ax, k in zip(ejes, (2, 4)):
        pols = [p for p in POLITICAS if any(c["politica"] == p and c["k"] == k for c in corridas)]
        for i, pol in enumerate(pols):
            cs = [c for c in corridas if c["politica"] == pol and c["k"] == k]
            for j in range(1, k + 1):
                v = [100 * c["reparto"][f"api{j}"] for c in cs]
                ax.plot([i + (j - (k + 1) / 2) * 0.12] * len(v), v, "o", ms=5,
                        color=["#257de0", "#f47230", "#00b894", "#f2a600"][j - 1],
                        label=f"api{j}" if i == 0 else None)
        ax.axhline(100 / k, color=TXT2, lw=1, ls="--")
        ax.set_xticks(range(len(pols)), [NOMBRE[p] for p in pols], rotation=20, fontsize=9)
        ax.set_title(f"K = {k} (línea: 1/K = {100/k:.0f} %)", loc="left", fontsize=11)
    ejes[0].set_ylabel("pedidos atendidos (%)")
    ejes[1].legend(fontsize=9, ncol=4, loc="upper right")
    fig.suptitle("H5 – Reparto de pedidos entre servidores (todas las corridas)", x=0.01, ha="left", fontsize=12)
    fig.tight_layout()
    fig.savefig(salida / "fig2_reparto.png")
    return fig


def fig_huecos(corridas, salida):
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    pols = ["central", "leastconn", "roundrobin", "random2"]
    for i, pol in enumerate(pols):
        for rho, mk in [(0.6, "o"), (0.9, "s")]:
            cs = [c for c in corridas if c["politica"] == pol and c["rho_nominal"] == rho]
            ax.plot([i + (0.1 if rho == 0.9 else -0.1)] * len(cs), [c["hueco_mediana_ms"] for c in cs],
                    mk, color=COLOR["medido"] if rho == 0.6 else COLOR["sim"],
                    label=f"ρ = {rho}" if i == 0 else None)
    ax.set_xticks(range(len(pols)), [NOMBRE[p] for p in pols])
    ax.set_ylabel("mediana (ms)")
    ax.set_title("Tiempo entre el fin de un handler y el comienzo del siguiente,\n"
                 "cuando el pedido siguiente ya había llegado", loc="left", fontsize=11)
    ax.legend(fontsize=9)
    ax.set_ylim(0, None)
    fig.tight_layout()
    fig.savefig(salida / "fig3_huecos_maxconn1.png")
    return fig


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if sys.argv[1] == "validar":
        validar()
        return
    serie = Path(sys.argv[1])
    salida = serie / "analisis"
    salida.mkdir(exist_ok=True)
    c0 = c0_h1c(serie.parents[1])
    corridas = []
    for d in sorted(serie.iterdir()):
        if (d / "meta.json").exists() and (d / "pedidos.csv").exists():
            corridas.append(analizar_corrida(d, c0))
    corridas.sort(key=lambda c: (c["k"], c["rho_nominal"], POLITICAS.index(c["politica"]), c["rep"]))
    imprimir("Calibración", f"c0 = {c0*1e3:.3f} ms (H1 corta); {len(corridas)} corridas")

    cols = [("Corrida", "nombre"), ("pedidos", "pedidos"), ("errores", "errores"),
            ("ρ medido", "rho_medido"), ("s0 medio (ms)", "s0_medio_ms"), ("E[T] (ms)", "E_T_ms"),
            ("IC lotes", "IC95_lotes_ms"), ("r1", "r1_lotes"), ("sim política", "sim_politica_ms"),
            ("sim asignación", "sim_asignacion_ms")]
    fmt = {"rho_medido": "{:.3f}", "s0_medio_ms": "{:.3f}", "E_T_ms": "{:.1f}", "IC95_lotes_ms": "±{:.1f}",
           "r1_lotes": "{:+.2f}", "sim_politica_ms": "{:.1f}", "sim_asignacion_ms": "{:.1f}"}
    t_corr = tabla(corridas, cols, fmt)
    imprimir("Corridas", t_corr)

    for c in corridas:
        c["reparto_txt"] = " / ".join(f"{100*v:.1f}" for v in c["reparto"].values())
        c["rho_srv_txt"] = " / ".join(f"{v:.2f}" for v in c["rho_servidores"].values())
    t_rep = tabla(corridas, [("Corrida", "nombre"), ("reparto % (api1/…)", "reparto_txt"),
                             ("ρ de cada servidor (cgroup)", "rho_srv_txt"),
                             ("pedidos que esperaron %", "pedidos_con_espera_pc"),
                             ("hueco mediana (ms)", "hueco_mediana_ms"), ("hueco medio (ms)", "hueco_medio_ms")],
                  {"pedidos_con_espera_pc": "{:.1f}", "hueco_mediana_ms": "{:.3f}", "hueco_medio_ms": "{:.3f}"})
    imprimir("Reparto y huecos entre pedidos", t_rep)

    celdas = []
    for k in (2, 4):
        for rho in (0.6, 0.9):
            for pol in POLITICAS:
                cs = [c for c in corridas if c["k"] == k and c["rho_nominal"] == rho and c["politica"] == pol]
                if not cs:
                    continue
                m, h = ic_t([c["E_T_ms"] for c in cs])
                cel = {"k": k, "rho": rho, "politica": pol, "E_T_ms": m, "IC95_rep_ms": h,
                       "errores": sum(c["errores"] for c in cs)}
                for campo in ["rho_medido", "E_S_ms", "sim_politica_ms", "sim_asignacion_ms",
                              "PK_igual_ms", "PK_reparto_ms", "ErlangC_ms"]:
                    cel[campo] = float(np.mean([c[campo] for c in cs]))
                cel["err_sim"] = 100 * (m / cel["sim_politica_ms"] - 1)
                cel["err_asig"] = 100 * (m / cel["sim_asignacion_ms"] - 1)
                celdas.append(cel)
    t_cel = tabla(celdas, [("K", "k"), ("ρ", "rho"), ("Política", "politica"), ("ρ medido", "rho_medido"),
                           ("E[T] medido", "E_T_ms"), ("IC reps", "IC95_rep_ms"), ("errores", "errores"),
                           ("sim política", "sim_politica_ms"), ("error", "err_sim"),
                           ("sim asignación", "sim_asignacion_ms"), ("error", "err_asig"),
                           ("P-K igual", "PK_igual_ms"), ("P-K reparto", "PK_reparto_ms"),
                           ("Erlang C", "ErlangC_ms")],
                  {"rho_medido": "{:.3f}", "E_T_ms": "{:.1f}", "IC95_rep_ms": "±{:.1f}",
                   "sim_politica_ms": "{:.1f}", "err_sim": "{:+.1f} %", "sim_asignacion_ms": "{:.1f}",
                   "err_asig": "{:+.1f} %", "PK_igual_ms": "{:.1f}", "PK_reparto_ms": "{:.1f}",
                   "ErlangC_ms": "{:.1f}"})
    imprimir("Celdas (media de las 2 repeticiones; todo en ms)", t_cel)

    # orden teórico en la simulación sobre las mismas trazas
    orden = []
    for k in (2, 4):
        for rho in (0.6, 0.9):
            cs = [c for c in corridas if c["k"] == k and c["rho_nominal"] == rho]
            fila = {"k": k, "rho": rho}
            for q in ["central", "leastconn", "random2", "roundrobin", "random1"]:
                fila[q] = float(np.mean([c[f"sim_{q}_ms"] for c in cs]))
            es = np.mean([c["E_S_ms"] for c in cs])
            fila["ganancia"] = (es / (1 - rho)) / (t_erlang_c(k, rho * k / es, es))
            orden.append(fila)
    t_ord = tabla(orden, [("K", "k"), ("ρ", "rho"), ("central", "central"), ("leastconn", "leastconn"),
                          ("random(2)", "random2"), ("roundrobin", "roundrobin"), ("random(1)", "random1"),
                          ("ganancia M/M/1 → M/M/K", "ganancia")],
                  {q: "{:.1f}" for q in ["central", "leastconn", "random2", "roundrobin", "random1"]}
                  | {"ganancia": "×{:.2f}"})
    imprimir("Orden teórico: cada política simulada sobre todas las trazas de la celda (ms)", t_ord)

    with open(salida / "corridas.csv", "w", newline="") as fh:
        claves = [k for k in corridas[0] if not isinstance(corridas[0][k], dict)]
        w = csv.DictWriter(fh, fieldnames=claves, extrasaction="ignore")
        w.writeheader()
        w.writerows(corridas)
    with open(salida / "celdas.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(celdas[0]))
        w.writeheader()
        w.writerows(celdas)
    (salida / "resumen.md").write_text(
        f"# H5 – Balanceo con HAProxy: resumen\n\nc0 = {c0*1e3:.3f} ms.\n\n## Celdas\n\n{t_cel}\n\n"
        f"## Orden teórico (simulación)\n\n{t_ord}\n\n## Reparto y huecos\n\n{t_rep}\n\n## Corridas\n\n{t_corr}\n")

    fig_politicas(celdas, salida)
    fig_reparto(corridas, salida)
    fig_huecos(corridas, salida)
    print(f"\nTablas y figuras guardadas en {salida}/")
    if "--ver" in sys.argv:
        plt.show()


if __name__ == "__main__":
    main()
