#!/usr/bin/env python3
"""T4 - Analisis y graficos de la perdida aleatoria.

Uso (desde ~/tf-trafico):
    python3 graficar_t4.py              # calcula, guarda figuras y resumen, y abre todas las figuras
    python3 graficar_t4.py --no-mostrar # solo guarda, sin abrir ventanas

Lee   results/t4/rtt20/*/  y  results/t4/rtt100/*/   (meta.json, iperf.json, tc_antes/despues.json)
Deja  results/t4/figuras/fig1_goodput_rtt20.png ... fig5_error_modelos.png
      results/t4/resumen.md   (tablas: medias con IC, modelos, error, perdida real, pendientes)
      results/t4/corridas.csv (una fila por corrida, para revisar o usar en otro programa)

El script no corre nada en la red: solo lee lo que guardo el runner.
"""
import argparse
import csv
import json
import math
import statistics as st
from pathlib import Path

import matplotlib.pyplot as plt

MSS = 1448                 # bytes
ETA_C = 1448 / 1514 * 100  # Mbit/s, techo del enlace
RAIZ = Path("results/t4")
SALIDA = RAIZ / "figuras"

# colores: Reno y Cubic en los dos primeros tonos de una paleta apta para daltonismo;
# los modelos en grises con distinto trazo (la forma, no solo el color, los distingue)
COLOR = {"reno": "#257de0", "cubic": "#f47230"}
MARCA = {"reno": "o", "cubic": "s"}
TINTA = "#3a3a3a"
GRIS = "#8a8a8a"

T_975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 8: 2.306,
         10: 2.228, 12: 2.179, 14: 2.145, 16: 2.120, 18: 2.101, 20: 2.086, 30: 2.042}


def t975(gl):
    """Cuantil 0,975 de la t de Student (tabla; para gl intermedios usa el mas cercano por arriba)."""
    for k in sorted(T_975):
        if gl <= k:
            return T_975[k]
    return 1.96


# --- beta incompleta regularizada, para el IC exacto de Clopper-Pearson ----
def _betacf(a, b, x):
    m_max, eps, fpmin = 300, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > fpmin else fpmin)
    h = d
    for m in range(1, m_max + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d; d = 1 / (d if abs(d) > fpmin else fpmin)
        c = 1 + aa / c; c = c if abs(c) > fpmin else fpmin
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d; d = 1 / (d if abs(d) > fpmin else fpmin)
        c = 1 + aa / c; c = c if abs(c) > fpmin else fpmin
        de = d * c
        h *= de
        if abs(de - 1) < eps:
            break
    return h


def ibeta(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1 - math.exp(lbt) * _betacf(b, a, 1 - x) / b


def beta_ppf(q, a, b):
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if ibeta(a, b, mid) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def clopper_pearson(k, n, alfa=0.05):
    lo = 0.0 if k == 0 else beta_ppf(alfa / 2, k, n - k + 1)
    hi = 1.0 if k == n else beta_ppf(1 - alfa / 2, k + 1, n - k)
    return lo, hi


# --- modelos (devuelven Mbit/s, con techo eta*C) ---------------------------
def mathis(p, rtt):
    return min(ETA_C, MSS * 8 / rtt * math.sqrt(3 / (2 * p)) / 1e6)


def pftk(p, rtt, t0, b=1):
    """Padhye et al. 1998, formula completa (sin el limite por ventana del receptor)."""
    den = rtt * math.sqrt(2 * b * p / 3) + t0 * min(1, 3 * math.sqrt(3 * b * p / 8)) * p * (1 + 32 * p ** 2)
    return min(ETA_C, MSS * 8 / den / 1e6)


def cubic_rfc(p, rtt, c=0.4, beta=0.7):
    """RFC 9438: ventana media max(region cubica, region compatible con Reno)."""
    w_cubic = (c * (3 + beta) / (4 * (1 - beta))) ** 0.25 * rtt ** 0.75 / p ** 0.75
    alfa = 3 * (1 - beta) / (1 + beta)
    w_reno = math.sqrt(alfa * (1 + beta) / (2 * (1 - beta) * p))
    return min(ETA_C, max(w_cubic, w_reno) * MSS * 8 / rtt / 1e6)


# --- lectura de una corrida ------------------------------------------------
def leer_corrida(d):
    meta = json.loads((d / "meta.json").read_text())
    if meta.get("error"):
        return None
    ip = json.loads((d / "iperf.json").read_text())

    # goodput: intervalos medidos (sin -O) y sin el primero, que llega inflado con -R
    iv = [x["sum"] for x in ip["intervals"] if not x["sum"].get("omitted", False)][1:]
    bytes_, seg = sum(x["bytes"] for x in iv), sum(x["seconds"] for x in iv)
    goodput = bytes_ * 8 / seg / 1e6

    # RTT y su variacion medidos por el emisor (srv), para el timeout de PFTK
    srtt = rttvar = None
    srv = ip.get("server_output_json")
    if srv:
        s = [x["streams"][0] for x in srv["intervals"] if not x["streams"][0].get("omitted", False)]
        r = [x["rtt"] for x in s if x.get("rtt")]
        v = [x["rttvar"] for x in s if x.get("rttvar")]
        srtt = st.mean(r) / 1e6 if r else None
        rttvar = st.mean(v) / 1e6 if v else None

    # perdida real que provoco netem: drops / (enviados + descartados)
    def netem(nombre):
        q = json.loads((d / nombre).read_text())
        clave = "r_wan_hacia_cli" if "r_wan_hacia_cli" in q else "r_wan_eth0"
        for x in q[clave]:
            if x.get("kind") == "netem":
                return x.get("packets", 0), x.get("drops", 0)
        return 0, 0
    pa, da = netem("tc_antes.json")
    pd, dd = netem("tc_despues.json")
    enviados, perdidos = pd - pa, dd - da

    return dict(alg=meta["serie_param"]["alg"], rtt=meta["rtt_ms"], p=meta["loss_pct"],
                rep=meta["rep"], goodput=goodput, srtt=srtt, rttvar=rttvar,
                enviados=enviados, perdidos=perdidos,
                retrans=meta.get("retransmisiones"), nombre=d.name)


def ajuste_loglog(xs, ys):
    """Recta log10(y) = a + m log10(x) por minimos cuadrados, con IC 95 % de la pendiente."""
    lx, ly = [math.log10(v) for v in xs], [math.log10(v) for v in ys]
    n = len(lx)
    mx, my = st.mean(lx), st.mean(ly)
    sxx = sum((a - mx) ** 2 for a in lx)
    m = sum((a - mx) * (b - my) for a, b in zip(lx, ly)) / sxx
    a0 = my - m * mx
    res = [b - (a0 + m * a) for a, b in zip(lx, ly)]
    s = math.sqrt(sum(r * r for r in res) / (n - 2))
    return m, t975(n - 2) * s / math.sqrt(sxx)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-mostrar", action="store_true", help="no abrir las ventanas de las figuras")
    a = ap.parse_args()
    SALIDA.mkdir(parents=True, exist_ok=True)

    corridas = [c for d in sorted(RAIZ.glob("rtt*/*")) if (d / "meta.json").exists()
                for c in [leer_corrida(d)] if c]
    print(f"corridas leidas: {len(corridas)}")

    with open(RAIZ / "corridas.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(corridas[0].keys()))
        w.writeheader()
        w.writerows(corridas)

    # --- agregados por punto (rtt, alg, p) -----------------------------------
    puntos = {}
    for c in corridas:
        puntos.setdefault((c["rtt"], c["alg"], c["p"]), []).append(c)
    filas = []
    for (rtt, alg, p), cs in sorted(puntos.items()):
        g = [c["goodput"] for c in cs]
        media = st.mean(g)
        semi = t975(len(g) - 1) * st.stdev(g) / math.sqrt(len(g)) if len(g) > 1 else float("nan")
        k, n = sum(c["perdidos"] for c in cs), sum(c["enviados"] + c["perdidos"] for c in cs)
        p_real = k / n if n else float("nan")
        lo, hi = clopper_pearson(k, n) if n else (float("nan"),) * 2
        srtt = st.mean([c["srtt"] for c in cs if c["srtt"]] or [rtt / 1000])
        rttvar = st.mean([c["rttvar"] for c in cs if c["rttvar"]] or [0])
        t0 = max(0.2, srtt + 4 * rttvar)  # RTO de Linux, con minimo de 200 ms
        pf = p / 100
        filas.append(dict(rtt=rtt, alg=alg, p=p, n=len(g), media=media, ic=semi,
                          p_real=p_real * 100, p_lo=lo * 100, p_hi=hi * 100, srtt_ms=srtt * 1000, t0_ms=t0 * 1000,
                          mathis=mathis(pf, rtt / 1000), pftk=pftk(pf, rtt / 1000, t0),
                          cubic=cubic_rfc(pf, rtt / 1000), reps=g))

    # --- pendientes log-log, con cada corrida como un punto ------------------
    pendientes = []
    for rtt in (20, 100):
        for alg in ("reno", "cubic"):
            cs = [c for c in corridas if c["rtt"] == rtt and c["alg"] == alg]
            m, ic = ajuste_loglog([c["p"] / 100 for c in cs], [c["goodput"] for c in cs])
            pendientes.append((rtt, alg, m, ic, len(cs)))

    escribir_resumen(filas, pendientes)
    figuras(filas, corridas)
    print(f"figuras en {SALIDA}/ y resumen en {RAIZ / 'resumen.md'}")
    if not a.no_mostrar:
        plt.show()   # abre TODAS las figuras a la vez, cada una en su ventana


def escribir_resumen(filas, pendientes):
    L = ["# T4 - Resumen del analisis", "",
         "Goodput sin los intervalos de -O ni el primero medido. IC 95 % con t de Student (3 repeticiones).",
         "PFTK con b = 1 y T0 = max(200 ms, srtt + 4 rttvar) medidos por el emisor. Todos los modelos con techo eta*C.", "",
         "| RTT (ms) | alg | p (%) | goodput (Mbit/s) | IC 95 % | Mathis | PFTK | Cubic RFC 9438 | error vs Mathis | error vs PFTK | p real (%) [IC 95 %] |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for f in filas:
        L.append(f"| {f['rtt']} | {f['alg']} | {f['p']} | {f['media']:.2f} | ±{f['ic']:.2f} | {f['mathis']:.2f} | "
                 f"{f['pftk']:.2f} | {f['cubic']:.2f} | {100 * (f['media'] / f['mathis'] - 1):+.1f} % | "
                 f"{100 * (f['media'] / f['pftk'] - 1):+.1f} % | {f['p_real']:.3f} [{f['p_lo']:.3f}; {f['p_hi']:.3f}] |")
    L += ["", "## Pendiente de log x contra log p (una corrida = un punto, IC 95 %)", "",
          "Teoricas: Mathis -0,5; Cubic en region cubica -0,75; PFTK mas empinada que -0,5 con p alto.", "",
          "| RTT (ms) | alg | pendiente | IC 95 % | corridas |", "|---|---|---|---|---|"]
    for rtt, alg, m, ic, n in pendientes:
        L.append(f"| {rtt} | {alg} | {m:.3f} | ±{ic:.3f} | {n} |")
    (RAIZ / "resumen.md").write_text("\n".join(L) + "\n")
    print("\n".join(L[-(len(pendientes) + 2):]))


def estilo(ax, titulo, xlabel, ylabel):
    ax.set_title(titulo, loc="left", fontsize=12, color=TINTA)
    ax.set_xlabel(xlabel, color=TINTA)
    ax.set_ylabel(ylabel, color=TINTA)
    ax.grid(True, which="major", color="#e4e4e4", lw=0.8)
    ax.grid(True, which="minor", color="#f2f2f2", lw=0.5)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors=TINTA)


def curva(fn, rtt, **kw):
    ps = [10 ** (e / 20) for e in range(-80, -25)]   # p de 1e-4 a ~0,056
    return [p * 100 for p in ps], [fn(p, rtt / 1000, **kw) for p in ps]


def figuras(filas, corridas):
    # fig 1 y 2: goodput contra p, una por RTT, con los tres modelos
    for num, rtt in ((1, 20), (2, 100)):
        fig, ax = plt.subplots(num=f"Figura {num}: goodput, RTT {rtt} ms", figsize=(9, 6))
        t0 = st.mean([f["t0_ms"] for f in filas if f["rtt"] == rtt]) / 1000
        for fn, kw, ls, nom in ((mathis, {}, "-", "Mathis"), (pftk, {"t0": t0}, "--", f"PFTK (T0 = {t0 * 1000:.0f} ms)"),
                                (cubic_rfc, {}, ":", "Cubic RFC 9438")):
            x, y = curva(fn, rtt, **kw)
            ax.plot(x, y, ls=ls, color=GRIS, lw=2, label=nom)
        for alg in ("reno", "cubic"):
            fs = [f for f in filas if f["rtt"] == rtt and f["alg"] == alg]
            corr = 0.93 if alg == "reno" else 1.07   # corrimiento chico en x para que no se tapen
            ax.errorbar([f["p"] * corr for f in fs], [f["media"] for f in fs], yerr=[f["ic"] for f in fs],
                        fmt=MARCA[alg], color=COLOR[alg], ms=8, mec="white", mew=1.5, capsize=4, lw=2,
                        label=f"{alg.capitalize()} medido (media e IC 95 %)")
        ax.axhline(ETA_C, color=GRIS, lw=1, alpha=0.6)
        ax.text(0.011, ETA_C * 1.05, "η·C = 95,6 Mbit/s", color=TINTA, fontsize=9)
        ax.set_xscale("log"); ax.set_yscale("log")
        estilo(ax, f"Goodput contra pérdida, RTT {rtt} ms", "pérdida p (%)", "goodput (Mbit/s)")
        ax.legend(frameon=False)
        fig.tight_layout(); fig.savefig(SALIDA / f"fig{num}_goodput_rtt{rtt}.png", dpi=150)

    # fig 3: ventana media normalizada x*RTT/MSS: los dos RTT deberian caer sobre Mathis
    fig, ax = plt.subplots(num="Figura 3: normalizado", figsize=(9, 6))
    ps = [10 ** (e / 20) for e in range(-80, -25)]
    ax.plot([p * 100 for p in ps], [math.sqrt(3 / (2 * p)) for p in ps], color=GRIS, lw=2, label="Mathis: √(3/2p)")
    for alg in ("reno", "cubic"):
        for rtt, relleno in ((20, True), (100, False)):
            fs = [f for f in filas if f["rtt"] == rtt and f["alg"] == alg]
            w = [f["media"] * 1e6 / 8 * (f["srtt_ms"] / 1000) / MSS for f in fs]
            ax.plot([f["p"] for f in fs], w, MARCA[alg], ms=9, color=COLOR[alg],
                    mfc=COLOR[alg] if relleno else "white", mew=2, ls="none",
                    label=f"{alg.capitalize()}, RTT {rtt} ms")
    ax.set_xscale("log"); ax.set_yscale("log")
    estilo(ax, "Ventana media (x · srtt / MSS) contra pérdida", "pérdida p (%)", "ventana media (segmentos)")
    ax.legend(frameon=False)
    fig.tight_layout(); fig.savefig(SALIDA / "fig3_normalizado.png", dpi=150)

    # fig 4: perdida real medida en netem contra la configurada
    fig, ax = plt.subplots(num="Figura 4: pérdida real", figsize=(9, 6))
    ax.plot([0.008, 6], [0.008, 6], color=GRIS, lw=1.5, label="real = configurada")
    for rtt, m in ((20, "o"), (100, "D")):
        fs = [f for f in filas if f["rtt"] == rtt]
        ax.errorbar([f["p"] for f in fs], [f["p_real"] for f in fs],
                    yerr=[[f["p_real"] - f["p_lo"] for f in fs], [f["p_hi"] - f["p_real"] for f in fs]],
                    fmt=m, color=COLOR["reno"] if rtt == 20 else COLOR["cubic"], ms=7, capsize=3, ls="none",
                    label=f"RTT {rtt} ms (Reno y Cubic juntos, IC Clopper-Pearson)")
    ax.set_xscale("log"); ax.set_yscale("log")
    estilo(ax, "Pérdida aplicada por netem: real contra configurada", "p configurada (%)", "p real (%)")
    ax.legend(frameon=False)
    fig.tight_layout(); fig.savefig(SALIDA / "fig4_perdida_real.png", dpi=150)

    # fig 5: error de Reno respecto de Mathis y de PFTK
    fig, axs = plt.subplots(1, 2, num="Figura 5: error de los modelos", figsize=(12, 5), sharey=True)
    for ax, rtt in zip(axs, (20, 100)):
        fs = [f for f in filas if f["rtt"] == rtt and f["alg"] == "reno"]
        for clave, m, nom in (("mathis", "o", "Mathis"), ("pftk", "^", "PFTK")):
            ax.plot([f["p"] for f in fs], [100 * (f["media"] / f[clave] - 1) for f in fs], m + "-",
                    color=COLOR["reno"] if clave == "mathis" else TINTA, ms=8, lw=2, label=f"Reno contra {nom}")
        ax.axhline(0, color=GRIS, lw=1)
        ax.set_xscale("log")
        estilo(ax, f"RTT {rtt} ms", "pérdida p (%)", "error (medido / modelo − 1) %" if rtt == 20 else "")
        ax.legend(frameon=False)
    fig.suptitle("Error de los modelos para Reno", x=0.06, ha="left", color=TINTA)
    fig.tight_layout(); fig.savefig(SALIDA / "fig5_error_modelos.png", dpi=150)


if __name__ == "__main__":
    main()
