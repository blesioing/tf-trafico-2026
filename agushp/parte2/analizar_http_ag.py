#!/usr/bin/env python3
"""Análisis de H1, H3 y H4 (integrante 2). Lee los datos crudos y no corre nada.

  taskset -c 0 python3 parte2/analizar_http_ag.py h1 [--ver]
  taskset -c 0 python3 parte2/analizar_http_ag.py h3 [--ver]
  taskset -c 0 python3 parte2/analizar_http_ag.py h4 [--ver]

Escribe results/<exp>/analisis/: resumen.md, corridas.csv y gráficos .png.
--ver abre además los gráficos en la ventana interactiva de matplotlib (zoom, puntos).
H1 escribe también results/h1/analisis/parametros.json (s0, b y c0 por modo), que
usan el runner y el análisis de H3 y H4.

Modelo del tiempo de servicio (sale de H1): la CPU que gasta el cgroup por pedido es
  CPU_cgroup/pedido = s0 + b·D
(regresión sobre D = 0…20 ms). En H3 y H4 cada pedido tiene S_k = s0 + b·cpu_k, con
cpu_k la CPU medida dentro del handler (cabecera x-cpu-s).
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
from scipy import stats

VER = "--ver" in sys.argv
if not VER:
    matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Raíz del repo: la carpeta que tiene compose.http.yaml (este archivo puede estar en
# la raíz o en parte2/). Se agrega al path para importar analisis_comun, maquina y sim.
RAIZ = Path(__file__).resolve().parent
if not (RAIZ / "compose.http.yaml").exists():
    RAIZ = RAIZ.parent
sys.path.insert(0, str(RAIZ))

from analisis_comun import ic_t, medias_lotes, error_pct  # noqa: E402
from sim.colas import ps as sim_ps, lindley, tandem, enlace_tbf, jackson2  # noqa: E402

RES = RAIZ / "results"
ETA = 1448 / 1514


# ================================================================ carga de una corrida
def cargar(carpeta: Path):
    meta = json.loads((carpeta / "meta.json").read_text())
    gen = json.loads((carpeta / "pedidos_gen.json").read_text())
    p = pd.read_csv(carpeta / "pedidos.csv")
    p = p[p["status"].astype(str) == "200"].copy()
    for c in ("t_prog_ns", "t_env_ns", "t_resp_ns", "t_in_ns", "t_out_ns"):
        p[c] = p[c].astype("int64")
    p["T"] = (p.t_resp_ns - p.t_env_ns) / 1e9            # respuesta vista por el cliente
    p["H"] = (p.t_out_ns - p.t_in_ns) / 1e9              # tiempo dentro del handler
    p["fuera"] = p["T"] - p["H"]
    p["cpu"] = p["cpu_s"].astype(float)
    p["atraso"] = (p.t_env_ns - p.t_prog_ns) / 1e9
    cpu = pd.read_csv(carpeta / "cpu_muestras.csv")
    t0, t1 = gen["t_ini_med_ns"], gen["t_fin_med_ns"]
    api = cpu[cpu.contenedor == "api1"].sort_values("t_ns")
    def en_ventana(col):
        v = np.interp([t0, t1], api.t_ns, api[col])
        return v[1] - v[0]
    vent = {"dur_s": (t1 - t0) / 1e9,
            "cpu_api_s": en_ventana("usage_usec") / 1e6,
            "throttled": en_ventana("nr_throttled"),
            "periodos": en_ventana("nr_periods"),
            "throttled_s": en_ventana("throttled_usec") / 1e6}
    return meta, gen, p, vent


def corridas(exp):
    for m in sorted((RES / exp).glob("*/*/meta.json")):
        if m.parent.parent.name == "prueba":
            continue
        yield m.parent


def guardar(fig, carpeta, nombre):
    fig.tight_layout()
    fig.savefig(carpeta / nombre, dpi=130)
    if not VER:
        plt.close(fig)


def tabla_md(df, fmt=None):
    fmt = fmt or {}
    cols = list(df.columns)
    filas = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    def celda(c, v):
        if isinstance(v, str):
            return v
        if isinstance(v, (int, np.integer)):
            return str(v)
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            return "—"
        return fmt.get(c, "{:.4g}").format(v)
    for r in df.to_dict("records"):
        filas.append("| " + " | ".join(celda(c, r[c]) for c in cols) + " |")
    return "\n".join(filas)


def cabecera_maquina(meta):
    m = meta["maquina"]
    lim = meta["limites"]
    gov = sorted(set(v for v in m["governor"].values() if v))
    return (f"| Máquina | {m['host']} — {m['cpu']} ({m['nucleos_fisicos']} núcleos / {m['cpus_logicas']} hilos) |\n"
            f"|---|---|\n"
            f"| Sistema | {m['so']}, kernel {m['kernel']}, Docker {m['docker']} |\n"
            f"| Energía | governor {', '.join(gov) or '?'}, EPP {sorted(set(v for v in m['epp'].values() if v))}, "
            f"boost {'activado' if m['boost'] else 'desactivado' if m['boost'] is not None else '?'}, "
            f"perfil {m['perfil_energia']}, enchufada {m['enchufada']} |\n"
            f"| Núcleos | api1 → CPU {lim['api1'].get('cpuset')} (período {lim['api1'].get('cpu_period')} µs); "
            f"cli → {lim['cli'].get('cpuset')}; routers → {lim['r_bn'].get('cpuset')} |\n")


# ================================================================ H1
def analizar_h1():
    out = RES / "h1" / "analisis"; out.mkdir(parents=True, exist_ok=True)
    filas, cdfs, meta0 = [], {}, None
    for c in corridas("h1"):
        meta, gen, p, v = cargar(c)
        meta0 = meta0 or meta
        k = meta["corrida"]
        med = p[p.fase == "med"]
        n = len(med)
        filas.append(dict(serie=k["serie"], modo=k["modo"], D_ms=k["D_ms"], cupo=k["cupo"], rep=k["rep"],
                          n=n, cpu_handler_ms=med.cpu.mean() * 1e3,
                          cg_por_pedido_ms=v["cpu_api_s"] / n * 1e3,
                          H_ms=med.H.mean() * 1e3, H_p50_ms=med.H.median() * 1e3,
                          H_p99_ms=med.H.quantile(.99) * 1e3, H_max_ms=med.H.max() * 1e3,
                          T_ms=med["T"].mean() * 1e3, T_menos_H_ms=med.fuera.mean() * 1e3,
                          c0_ms=med["T"].mean() * 1e3 - v["cpu_api_s"] / n * 1e3,
                          throttled_por_pedido=v["throttled"] / n))
        if k["modo"] == "fifo" and k["D_ms"] > 0:
            cdfs.setdefault((k["D_ms"], k["cupo"]), []).append(med.H.values * 1e3)
    if not filas:
        sys.exit("no hay corridas de H1")
    df = pd.DataFrame(filas).sort_values(["serie", "modo", "D_ms", "cupo", "rep"])
    df.to_csv(out / "corridas.csv", index=False)
    base = df[df.serie == "base"]

    # --- s0, b y c0 por modo
    par, txt_reg = {}, []
    for modo, g in base.groupby("modo"):
        reg = stats.linregress(g.D_ms, g.cg_por_pedido_ms)
        tq = stats.t.ppf(.975, len(g) - 2)
        s0_vacio, h0, _ = ic_t(g[g.D_ms == 0].cg_por_pedido_ms)
        c0, hc, _ = ic_t(g[g.D_ms == 0].c0_ms)
        par[f"s0_{modo}_s"] = reg.intercept / 1e3
        par[f"b_{modo}"] = reg.slope
        par[f"s0_vacio_{modo}_s"] = s0_vacio / 1e3
        par[f"c0_{modo}_s"] = c0 / 1e3
        txt_reg.append(f"| {modo} | {s0_vacio:.3f} ± {h0:.3f} | {reg.intercept:.3f} ± {tq * reg.intercept_stderr:.3f} "
                       f"| {reg.slope:.4f} ± {tq * reg.stderr:.4f} | {c0:.3f} ± {hc:.3f} |")
    (out / "parametros.json").write_text(json.dumps(par, indent=1))

    # --- tabla por punto (media entre repeticiones ± IC t)
    def resumir(g):
        r = {}
        for col in ("cpu_handler_ms", "cg_por_pedido_ms", "H_ms", "H_p99_ms", "T_ms", "T_menos_H_ms", "c0_ms",
                    "throttled_por_pedido"):
            m, h, _ = ic_t(g[col]); r[col] = f"{m:.3f} ± {h:.3f}" if math.isfinite(h) else f"{m:.3f}"
        return pd.Series(r)
    tb = base.groupby(["modo", "D_ms"]).apply(resumir, include_groups=False).reset_index()

    # --- cupos: lazo cerrado con el servidor saturado por el cupo
    # Media esperada = D/q (límite de fluido: el cgroup usa exactamente q de CPU, ρ_cgroup = q).
    # Cola: un pedido que pierde un período entero de presupuesto tarda (1−q)·P de más.
    filas_q = []
    P = 10.0
    for (D, q), arrs in sorted(cdfs.items()):
        x = np.concatenate(arrs)
        g = df[(df.modo == "fifo") & (df.D_ms == D) & (df.cupo == q)]
        extra = (1 - q / 100) * P
        filas_q.append(dict(D_ms=D, cupo=q, D_sobre_q_ms=D / (q / 100), H_medio_ms=x.mean(),
                            H_p50_ms=np.median(x), H_p99_ms=np.percentile(x, 99), H_max_ms=x.max(),
                            D_sobre_q_mas_salto_ms=D / (q / 100) + extra,
                            frac_cola=float(np.mean(x > D / (q / 100) + extra / 2)) if q < 100 else 0.0,
                            rho_cgroup=g.cg_por_pedido_ms.mean() / (g.T_ms.mean()) if len(g) else np.nan,
                            throttled_por_pedido=g.throttled_por_pedido.mean()))
    tq_ = pd.DataFrame(filas_q).sort_values(["cupo", "D_ms"])

    # --- gráficos
    fig, ax = plt.subplots(figsize=(6, 4))
    for modo, g in base.groupby("modo"):
        ax.plot(g.D_ms, g.cg_por_pedido_ms, "o", alpha=.6, label=f"{modo}: CPU del cgroup / pedido")
        ax.plot(g.D_ms, g.cpu_handler_ms, "x", alpha=.6, label=f"{modo}: CPU en el handler")
    xx = np.array([0, 20]); ax.plot(xx, xx, "k--", lw=.8, label="D")
    ax.set_xlabel("D pedido (ms)"); ax.set_ylabel("CPU por pedido (ms)"); ax.legend(fontsize=8); ax.grid(alpha=.3)
    guardar(fig, out, "h1_cpu_vs_D.png")

    fig, ax = plt.subplots(figsize=(6, 4))
    for modo, g in base.groupby("modo"):
        gg = g.groupby("D_ms").cg_por_pedido_ms.mean() - g.groupby("D_ms").D_ms.first()
        ax.plot(gg.index, gg.values * 1e3, "o-", label=f"{modo}")
    ax.set_xlabel("D (ms)"); ax.set_ylabel("CPU del cgroup − D (µs)"); ax.set_title("Costo fijo por pedido")
    ax.legend(); ax.grid(alpha=.3)
    guardar(fig, out, "h1_costo_fijo.png")

    fig, axs = plt.subplots(1, 2, figsize=(11, 4))
    for ax, D in zip(axs, (10, 20)):
        for q in (100, 50, 25):
            if (D, q) in cdfs:
                x = np.sort(np.concatenate(cdfs[(D, q)]))
                ax.plot(x, np.arange(1, len(x) + 1) / len(x), label=f"cupo {q} %")
                ax.axvline(D / (q / 100), color="gray", ls=":", lw=.8)
        ax.set_title(f"Tiempo en el handler, D = {D} ms (punteado: D/cupo)")
        ax.set_xlabel("ms"); ax.set_ylabel("F(x)"); ax.legend(); ax.grid(alpha=.3)
    guardar(fig, out, "h1_cupos_cdf.png")

    md = ["# H1 — Caracterización del servicio", "", cabecera_maquina(meta0), "",
          "## CPU por pedido, costo fijo y latencia fuera del servidor", "",
          "Media entre repeticiones ± semiancho del IC t 95 %. `cg_por_pedido` = CPU del cgroup de api1 en la "
          "ventana medida / pedidos; `H` = tiempo de pared dentro del handler; `T_menos_H` = T − H (red + cliente + "
          "parseo HTTP fuera del handler), que incluye la CPU del servidor fuera del handler; `c0` = T − CPU del "
          "cgroup por pedido: la latencia que queda fuera de la CPU del servidor (red, cliente). Como S = s0 + b·D ya "
          "incluye toda la CPU del servidor, el modelo suma c0 y no T − H (si no, s0 se contaría dos veces).", "",
          tabla_md(tb), "",
          "## Modelo de servicio S = s0 + b·D (regresión de la CPU del cgroup por pedido contra D)", "",
          "| Modo | s0 vacío, D=0 (ms) | s0 de la regresión (ms) | b | c0 (ms) |", "|---|---|---|---|---|",
          *txt_reg, "", "Estos valores quedan en `parametros.json`.", "",
          "## Cupo de CPU (modo FIFO, período 10 ms)", "",
          "En lazo cerrado el cupo es el cuello de botella: el cgroup usa exactamente q de CPU, así que la "
          "media esperada es el límite de fluido D/q. `D_sobre_q_mas_salto` = D/q + (1−q)·P: un pedido que "
          "pierde un período de presupuesto espera un frenado entero de más. `frac_cola` = fracción de "
          "pedidos por encima de D/q + (1−q)P/2. P = 10 ms.", "",
          tabla_md(tq_, {c: "{:.2f}" for c in tq_.columns}) if len(tq_) else "(sin corridas de cupo)", "",
          "![](h1_cpu_vs_D.png)", "![](h1_costo_fijo.png)", "![](h1_cupos_cdf.png)"]
    (out / "resumen.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


def modelo_servicio(modo):
    par = json.loads((RES / "h1" / "analisis" / "parametros.json").read_text())
    return par[f"s0_{modo}_s"], par.get(f"b_{modo}", 1.0), par[f"c0_{modo}_s"]


# ================================================================ H3
def analizar_h3():
    out = RES / "h3" / "analisis"; out.mkdir(parents=True, exist_ok=True)
    s0, b, c0 = modelo_servicio("ps")
    filas, cond, meta0 = [], {}, None
    for c in corridas("h3"):
        meta, gen, p, v = cargar(c)
        meta0 = meta0 or meta
        k = meta["corrida"]
        p = p.sort_values("t_env_ns")
        p["S"] = s0 + b * p.cpu
        med = p.fase == "med"
        n = int(med.sum())
        lam = n / v["dur_s"]
        ES, ES2 = p.S[med].mean(), (p.S[med] ** 2).mean()
        rho_req, rho_cg = lam * ES, v["cpu_api_s"] / v["dur_s"]
        a = (p.t_env_ns.values - p.t_env_ns.values[0]) / 1e9
        _, Tsim = sim_ps(a, p.S.values)                 # toda la traza; se mide solo la ventana
        Tsim = Tsim[med.values] + c0
        _, Tfifo = lindley(a, p.S.values)               # referencia: el mismo trazo en FIFO
        Tfifo = Tfifo[med.values] + c0
        # Pedidos en el sistema que todavía no entraron al handler, vistos por cada llegada
        t_in = np.sort((p.t_in_ns.values - p.t_env_ns.values[0]) / 1e9)
        t_out = np.sort((p.t_out_ns.values - p.t_env_ns.values[0]) / 1e9)
        n_esp = np.arange(len(a)) - np.searchsorted(t_in, a, "left")
        n_hand = np.searchsorted(t_in, a, "left") - np.searchsorted(t_out, a, "left")
        antes = (p.t_in_ns - p.t_env_ns) / 1e9
        despues = (p.t_resp_ns - p.t_out_ns) / 1e9
        bm = medias_lotes(p["T"][med].values)
        bms = medias_lotes(Tsim)
        # E[T|S]: pendiente por lotes (20 lotes contiguos) para un IC honesto
        x, y = p.S[med].values, p["T"][med].values
        pend = np.nan; hp = np.nan
        if k["dist"] != "det":
            L = len(x) // 20
            ps_ = [np.polyfit(x[i * L:(i + 1) * L], y[i * L:(i + 1) * L], 1)[0] for i in range(20)]
            pend, hp, _ = ic_t(ps_)
            cond.setdefault((k["rho"], k["dist"]), []).append((x, y))
        T_mod = ES / (1 - rho_req) + c0
        filas.append(dict(rho_nom=k["rho"], dist=k["dist"], rep=k["rep"], n=n, lam=lam,
                          ES_ms=ES * 1e3, c2=ES2 / ES ** 2 - 1, rho_req=rho_req, rho_cgroup=rho_cg,
                          ET_ms=bm["media"] * 1e3, ET_ic_ms=bm["semiancho"] * 1e3,
                          ic_ingenuo_ms=bm["semiancho_ingenuo"] * 1e3, rho1_lotes=bm["rho1_lotes"],
                          modelo_ms=T_mod * 1e3, sim_ms=bms["media"] * 1e3,
                          err_modelo_pct=error_pct(bm["media"], T_mod),
                          err_sim_pct=error_pct(bm["media"], bms["media"]),
                          pendiente=pend, pendiente_ic=hp, pendiente_teo=1 / (1 - rho_req),
                          H_ms=p.H[med].mean() * 1e3, fuera_ms=p.fuera[med].mean() * 1e3,
                          antes_ms=antes[med].mean() * 1e3, despues_ms=despues[med].mean() * 1e3,
                          N_handler=n_hand[med.values].mean(), N_esperando=n_esp[med.values].mean(),
                          sim_fifo_ms=Tfifo.mean() * 1e3,
                          normalizado=(bm["media"] - c0) * (1 - rho_req) / ES,
                          atraso_p99_ms=gen.get("atraso_ms", {}).get("p99"),
                          throttled=v["throttled"]))
    if not filas:
        sys.exit("no hay corridas de H3")
    df = pd.DataFrame(filas).sort_values(["rho_nom", "dist", "rep"])
    df.to_csv(out / "corridas.csv", index=False)

    # Entre repeticiones
    agg = []
    for (rho, dist), g in df.groupby(["rho_nom", "dist"]):
        m, h, _ = ic_t(g.ET_ms)
        agg.append(dict(rho=rho, dist=dist, ET_ms=f"{m:.2f} ± {h:.2f}", modelo_ms=g.modelo_ms.mean(),
                        sim_ms=g.sim_ms.mean(), err_modelo_pct=error_pct(m, g.modelo_ms.mean()),
                        err_sim_pct=error_pct(m, g.sim_ms.mean()), rho_req=g.rho_req.mean(),
                        rho_cgroup=g.rho_cgroup.mean(), normalizado=g.normalizado.mean()))
    ta = pd.DataFrame(agg)
    # Insensibilidad: ANOVA de un factor (distribución) sobre E[T] normalizado, por ρ
    ins = []
    for rho, g in df.groupby("rho_nom"):
        grupos = [gg.normalizado.values for _, gg in g.groupby("dist")]
        F = stats.f_oneway(*grupos) if all(len(x) > 1 for x in grupos) else None
        kw = stats.kruskal(*grupos) if len(grupos) > 1 else None
        ins.append(f"| {rho} | " + " | ".join(f"{g[g.dist == d].normalizado.mean():.3f}" for d in ("det", "exp", "h2"))
                   + f" | {F.pvalue:.3f} | {kw.pvalue:.3f} |" if F and kw else f"| {rho} | (faltan repeticiones) |")

    # Gráficos
    fig, ax = plt.subplots(figsize=(6, 4))
    for dist, g in df.groupby("dist"):
        ax.errorbar(g.rho_req, g.ET_ms, yerr=g.ET_ic_ms, fmt="o", capsize=3, label=f"medido {dist}")
    rr = np.linspace(0.4, 0.93, 50)
    ES = df.ES_ms.mean()
    ax.plot(rr, ES / (1 - rr) + c0 * 1e3, "k-", label="M/G/1-PS: E[S]/(1−ρ) + c0")
    ax.set_xlabel("ρ = λ·E[S]"); ax.set_ylabel("E[T] (ms)"); ax.set_yscale("log"); ax.legend(fontsize=8); ax.grid(alpha=.3)
    guardar(fig, out, "h3_ET_vs_rho.png")

    rhos = sorted(df.rho_nom.unique())
    fig, axs = plt.subplots(1, len(rhos), figsize=(4.7 * len(rhos), 4), squeeze=False)
    for ax, rho in zip(axs[0], rhos):
        for dist in ("exp", "h2"):
            if (rho, dist) not in cond:
                continue
            x = np.concatenate([a for a, _ in cond[(rho, dist)]]); y = np.concatenate([b_ for _, b_ in cond[(rho, dist)]])
            bordes = np.unique(np.quantile(x, np.linspace(0, 1, 16)))
            i = np.digitize(x, bordes[1:-1])
            ax.plot([x[i == j].mean() * 1e3 for j in range(len(bordes) - 1)],
                    [y[i == j].mean() * 1e3 for j in range(len(bordes) - 1)], "o", label=dist)
        r = df[df.rho_nom == rho].rho_req.mean()
        xx = np.linspace(0, ax.get_xlim()[1] if ax.lines else 100, 20)
        ax.plot(xx, xx / (1 - r) + c0 * 1e3, "k-", label=f"S/(1−ρ)+c0, ρ={r:.2f}")
        ax.set_title(f"E[T | S], ρ nominal {rho}"); ax.set_xlabel("S (ms)"); ax.set_ylabel("T (ms)")
        ax.legend(fontsize=8); ax.grid(alpha=.3)
    guardar(fig, out, "h3_ET_dado_S.png")

    fig, ax = plt.subplots(figsize=(9, 4))
    g = df.groupby(["rho_nom", "dist"])[["antes_ms", "H_ms", "despues_ms"]].mean()
    et = [f"{r}\n{d}" for r, d in g.index]
    ax.bar(et, g.antes_ms, label="antes de entrar al handler")
    ax.bar(et, g.H_ms, bottom=g.antes_ms, label="dentro del handler")
    ax.bar(et, g.despues_ms, bottom=g.antes_ms + g.H_ms, label="después del handler")
    ax.set_xlabel("ρ nominal / distribución"); ax.set_ylabel("ms"); ax.set_title("¿Dónde se va el tiempo?")
    ax.legend(); ax.grid(alpha=.3, axis="y")
    guardar(fig, out, "h3_handler_vs_total.png")

    f2 = {c: "{:.3f}" for c in df.columns}
    md = ["# H3 — M/G/1-PS", "", cabecera_maquina(meta0), "",
          f"Modelo de servicio de H1 (modo PS): S = {s0 * 1e3:.3f} ms + {b:.4f}·cpu_handler; c0 = {c0 * 1e3:.3f} ms. "
          "El modelo y la simulación suman c0 (tiempo fuera del servidor).", "",
          "## Por corrida", "", "IC de E[T] por medias por lotes (20 lotes). `ic_ingenuo` es s/√n con todos los "
          "pedidos, para mostrar cuánto subestima. `rho1_lotes`: autocorrelación de las medias de lotes.", "",
          tabla_md(df[["rho_nom", "dist", "rep", "n", "rho_req", "rho_cgroup", "c2", "ET_ms", "ET_ic_ms",
                       "ic_ingenuo_ms", "rho1_lotes", "modelo_ms", "sim_ms", "err_modelo_pct", "err_sim_pct",
                       "atraso_p99_ms"]], f2), "",
          "## Dónde se va el tiempo", "", "`antes` = t_in − envío; `despues` = respuesta − t_out; `N_handler` y "
          "`N_esperando` = pedidos dentro del handler y pedidos en el sistema que todavía no entraron, vistos por "
          "cada llegada. `sim_fifo` = el mismo trazo en un servidor FIFO, como referencia.", "",
          tabla_md(df[["rho_nom", "dist", "rep", "ET_ms", "sim_ms", "sim_fifo_ms", "antes_ms", "H_ms", "despues_ms",
                       "N_handler", "N_esperando"]], f2), "",
          "## Entre repeticiones (IC t)", "", tabla_md(ta, {c: "{:.3f}" for c in ta.columns}), "",
          "## Insensibilidad", "",
          "E[T] normalizado = (E[T] − c0)(1 − ρ)/E[S]; M/G/1-PS predice 1 para las tres distribuciones. "
          "ANOVA de un factor y Kruskal-Wallis entre distribuciones (2 repeticiones por grupo: el p mínimo de "
          "Kruskal-Wallis con 3 grupos de 2 es ≈ 0.03, poca potencia).", "",
          "| ρ | det | exp | H₂ | p ANOVA | p Kruskal |", "|---|---|---|---|---|---|", *ins, "",
          "## Pendiente de E[T|S]", "", "Ajuste lineal T contra S en cada uno de 20 lotes; IC t entre lotes.", "",
          tabla_md(df[df.dist != "det"][["rho_nom", "dist", "rep", "pendiente", "pendiente_ic", "pendiente_teo"]], f2), "",
          "![](h3_ET_vs_rho.png)", "![](h3_ET_dado_S.png)", "![](h3_handler_vs_total.png)"]
    (out / "resumen.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


# ================================================================ H4
def bytes_en_cable(R, H):
    """Bytes que ocupa una respuesta de R bytes en el enlace: tramas de 1514 B con
    1448 B útiles (MSS con timestamps), más H bytes de cabeceras HTTP."""
    return np.ceil((R + H) / 1448) * 1514


def cola_tbf(carpeta, meta, t0_ns, t1_ns):
    """Bytes enviados y backlog medio del tbf en la ventana (cola.txt usa reloj realtime)."""
    f = carpeta / "cola.txt"
    if not f.exists():
        return None
    off = meta["reloj"]["realtime_ns"] - meta["reloj"]["monotonic_ns"]
    ts, by, bl, dr = [], [], [], []
    for linea in f.read_text().splitlines():
        try:
            t, js = linea.split(" ", 1)
            q = json.loads(js)[0]
        except Exception:
            continue
        ts.append(float(t) * 1e9 - off); by.append(q["bytes"]); bl.append(q.get("backlog", 0)); dr.append(q.get("drops", 0))
    ts, by, bl, dr = map(np.array, (ts, by, bl, dr))
    m = (ts >= t0_ns) & (ts <= t1_ns)
    if m.sum() < 3:
        return None
    return {"bytes": float(np.interp(t1_ns, ts, by) - np.interp(t0_ns, ts, by)),
            "backlog_medio": float(bl[m].mean()), "drops": float(dr[m][-1] - dr[m][0])}


def analizar_h4():
    out = RES / "h4" / "analisis"; out.mkdir(parents=True, exist_ok=True)
    s0, b, c0 = modelo_servicio("fifo")
    filas, meta0 = [], None
    for c in corridas("h4"):
        meta, gen, p, v = cargar(c)
        meta0 = meta0 or meta
        k = meta["corrida"]
        C, H = meta["modelo"]["C"], meta["modelo"]["H_resp"]
        p = p.sort_values("t_env_ns")
        p["S1"] = s0 + b * p.cpu
        p["S2"] = bytes_en_cable(p.bytes_rx, H) * 8 / C
        med = p.fase == "med"
        n = int(med.sum()); lam = n / v["dur_s"]
        ES1, ES2 = p.S1[med].mean(), p.S2[med].mean()
        r1, r2 = lam * ES1, lam * ES2
        q = cola_tbf(c, meta, gen["t_ini_med_ns"], gen["t_fin_med_ns"])
        r2_tc = q["bytes"] * 8 / (C * v["dur_s"]) if q else np.nan
        a = (p.t_env_ns.values - p.t_env_ns.values[0]) / 1e9
        T1m = (p.t_out_ns - p.t_env_ns) / 1e9               # hasta que sale del handler
        T2m = (p.t_resp_ns - p.t_out_ns) / 1e9              # desde que sale del handler
        sims = {}
        for e2 in ("fifo", "ps"):
            _, _, Ts = tandem(a, p.S1.values, p.S2.values, etapa2=e2)
            sims[e2] = Ts[med.values].mean() + c0
        Tj = jackson2(lam, ES1, ES2) + c0
        burst = meta.get("tbf", {}).get("burst", 15140)
        d1, _ = lindley(a, p.S1.values)
        d2 = enlace_tbf(d1, bytes_en_cable(p.bytes_rx.values, H), C, burst)
        sims["tbf"] = (d2 - a)[med.values].mean() + c0
        T2tbf = (d2 - d1)[med.values].mean()
        bm = medias_lotes(p["T"][med].values)
        filas.append(dict(rho_cpu_nom=k["rho_cpu"], rho_red_nom=k["rho_red"], rep=k["rep"], n=n,
                          rho_cpu=r1, rho_cpu_cgroup=v["cpu_api_s"] / v["dur_s"], rho_red=r2, rho_red_tc=r2_tc,
                          ER_kB=p.bytes_rx[med].mean() / 1e3,
                          c2_S2=p.S2[med].var() / ES2 ** 2,
                          ET_ms=bm["media"] * 1e3, ET_ic_ms=bm["semiancho"] * 1e3,
                          jackson_ms=Tj * 1e3, sim_fifo_ms=sims["fifo"] * 1e3, sim_ps_ms=sims["ps"] * 1e3,
                          err_jackson_pct=error_pct(bm["media"], Tj),
                          err_sim_fifo_pct=error_pct(bm["media"], sims["fifo"]),
                          sim_tbf_ms=sims["tbf"] * 1e3, err_sim_tbf_pct=error_pct(bm["media"], sims["tbf"]),
                          T2_sim_tbf_ms=T2tbf * 1e3,
                          T1_ms=T1m[med].mean() * 1e3, T1_mm1_ms=ES1 / (1 - r1) * 1e3,
                          T2_ms=T2m[med].mean() * 1e3, T2_mm1_ms=ES2 / (1 - r2) * 1e3,
                          backlog_kB=q["backlog_medio"] / 1e3 if q else np.nan,
                          drops=q["drops"] if q else np.nan))
    if not filas:
        sys.exit("no hay corridas de H4")
    df = pd.DataFrame(filas).sort_values(["rho_cpu_nom", "rho_red_nom", "rep"])
    df.to_csv(out / "corridas.csv", index=False)

    fig, ax = plt.subplots(figsize=(8, 4))
    g = df.groupby(["rho_cpu_nom", "rho_red_nom"]).mean(numeric_only=True)
    et = [f"cpu {a}\nred {b_}" for a, b_ in g.index]
    x = np.arange(len(g)); w = .2
    ax.bar(x - 1.5 * w, g.ET_ms, w, yerr=g.ET_ic_ms, capsize=3, label="medido")
    ax.bar(x - .5 * w, g.jackson_ms, w, label="Jackson")
    ax.bar(x + .5 * w, g.sim_fifo_ms, w, label="sim. traza, enlace FIFO")
    ax.bar(x + 1.5 * w, g.sim_tbf_ms, w, label="sim. traza, FIFO + balde del tbf")
    ax.set_xticks(x, et); ax.set_ylabel("E[T] (ms)"); ax.legend(fontsize=8); ax.grid(alpha=.3, axis="y")
    guardar(fig, out, "h4_ET.png")

    f2 = {c: "{:.3f}" for c in df.columns}
    md = ["# H4 — Tándem CPU → enlace", "", cabecera_maquina(meta0), "",
          f"S1 = {s0 * 1e3:.3f} ms + {b:.4f}·cpu_handler (H1, FIFO); S2 = ⌈(R + {meta0['modelo']['H_resp']})/1448⌉·1514·8/C "
          f"con C = {meta0['modelo']['C'] / 1e6:.0f} Mbit/s; c0 = {c0 * 1e3:.3f} ms.", "",
          "## E[T] total", "", tabla_md(df[["rho_cpu_nom", "rho_red_nom", "rep", "n", "rho_cpu", "rho_cpu_cgroup",
                                          "rho_red", "rho_red_tc", "ET_ms", "ET_ic_ms", "jackson_ms", "sim_fifo_ms",
                                          "sim_ps_ms", "sim_tbf_ms", "err_jackson_pct", "err_sim_fifo_pct",
                                          "err_sim_tbf_pct"]], f2), "",
          "`sim_tbf`: igual que `sim_fifo` pero el enlace es un token bucket con el burst del tbf (15 140 B): "
          "una respuesta que encuentra el enlace ocioso manda hasta 10 tramas sin esperar.", "",
          "## Por etapa", "", "T1 = salida del handler − envío (espera + servicio de CPU + ida por la red); "
          "T2 = respuesta completa en el cliente − salida del handler (cola del tbf + transmisión + vuelta).", "",
          tabla_md(df[["rho_cpu_nom", "rho_red_nom", "rep", "T1_ms", "T1_mm1_ms", "T2_ms", "T2_mm1_ms", "T2_sim_tbf_ms",
                       "c2_S2", "backlog_kB", "drops"]], f2), "", "![](h4_ET.png)"]
    (out / "resumen.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    exp = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
    {"h1": analizar_h1, "h3": analizar_h3, "h4": analizar_h4}.get(exp, lambda: sys.exit(__doc__))()
    if VER:
        plt.show()
