#!/usr/bin/env python3
"""Análisis de la serie T2b (ventana libre, buffer del tbf = BDP).

Uso:  python3 parte1/analizar_t2b.py results/t2/libre

Lee, por corrida, el JSON de iperf3, el muestreo de la cola del tbf (.cola.txt),
el ping y la CPU, y genera en <carpeta>/analisis/:
  corridas.csv, celdas.csv, resumen.md
  fig1_utilizacion.png   utilización por algoritmo y RTT
  fig2_cola_media.png    cola media / B por algoritmo y RTT, con el modelo de Reno
  fig3_little.png        cola medida en el tbf contra la que ve el emisor (srtt)
  cola_<algo>_rtt<RTT>.png  cola y cwnd en el tiempo (repetición 1)
"""
import sys, json, re, csv, math, statistics as st
from pathlib import Path
from collections import defaultdict

from scipy import stats
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

C_BPS = 100e6                 # capacidad del tbf [bit/s]
C_BYTES = C_BPS / 8           # [B/s]
ETA = 1448 / 1514
ETAC = ETA * C_BPS / 1e6      # 95,64 Mbit/s
MSS_TRAMA = 1514              # bytes en el enlace por segmento lleno

carpeta = Path(sys.argv[1] if len(sys.argv) > 1 else "results/t2/libre")
salida = carpeta / "analisis"
salida.mkdir(exist_ok=True)
patron = re.compile(r"(reno|cubic|bbr)_rtt(\d+)_r(\d+)\.json$")
ALGOS = ["reno", "cubic", "bbr"]
COLOR = {"reno": "#1f77b4", "cubic": "#d62728", "bbr": "#2ca02c"}
NOMBRE = {"reno": "Reno", "cubic": "Cubic", "bbr": "BBR"}


def leer_cola(archivo):
    """Lista de (t, backlog [B], drops, bytes) desde el muestreo del tbf."""
    filas = []
    for linea in archivo.read_text().splitlines():
        if not linea.strip():
            continue
        t, js = linea.split(" ", 1)
        q = json.loads(js)[0]
        filas.append((float(t), q["backlog"], q["drops"], q["bytes"]))
    return filas


def modelo_reno(rtt_ms):
    """Reno con un flujo y B = BDP: ciclo y cola media (ver parametros-T2.md)."""
    bdp = C_BYTES * rtt_ms / 1000
    ciclo = 3 * bdp ** 2 / (2 * MSS_TRAMA * C_BYTES)
    return dict(ciclo_s=ciclo, cola_sobre_B=5 / 9)


# ------------------------------------------------- 1. una fila por corrida
corridas, series = [], {}
for f in sorted(carpeta.glob("*.json")):
    m = patron.search(f.name)
    if not m:
        continue
    algo, rtt, rep = m.group(1), int(m.group(2)), int(m.group(3))
    base = str(f.with_suffix(""))
    d = json.loads(f.read_text())
    if "error" in d:
        print("con error, la salteo:", f.name)
        continue
    omit = d["start"]["test_start"]["omit"]
    dur = d["start"]["test_start"]["duration"]
    B = C_BYTES * rtt / 1000                       # buffer = BDP [B]

    # Emisor (srv): intervalos sin el transitorio; el último es el cierre
    iv_all = d["server_output_json"]["intervals"]
    iv = [x for x in iv_all if not x["sum"]["omitted"]][:-1]
    srtt = st.mean(x["streams"][0]["rtt"] for x in iv) / 1000
    cwnd = [x["streams"][0]["snd_cwnd"] for x in iv]

    # Cola del tbf: la transferencia empieza cuando el contador de bytes salta
    cola = leer_cola(Path(base + ".cola.txt"))
    b0 = cola[0][3]
    t_ini = next(r[0] for r in cola if r[3] - b0 > 100_000)
    est = [r for r in cola if t_ini + omit <= r[0] <= t_ini + omit + dur]
    q = [r[1] for r in est]
    q_media = st.mean(q)
    tasa_tbf = (est[-1][3] - est[0][3]) * 8 / (est[-1][0] - est[0][0]) / 1e6
    # Momentos de descarte (cualquier aumento del contador) en la parte estable
    t_desc = [est[i][0] - t_ini for i in range(1, len(est)) if est[i][2] > est[i - 1][2]]
    eventos = [t for i, t in enumerate(t_desc) if i == 0 or t - t_desc[i - 1] > 0.5]

    ping = Path(base + ".ping.txt").read_text()
    rtt0 = float(re.search(r"= ([\d.]+)/", ping).group(1))   # mínimo del ping: RTT sin cola

    cpu = Path(base + ".cpu.txt").read_text()
    mhz_dur = re.search(r"durante: (.*)", cpu)
    mhz = st.mean(float(v) for v in mhz_dur.group(1).split()) if mhz_dur else float("nan")

    goodput = d["end"]["sum_received"]["bits_per_second"] / 1e6
    corridas.append(dict(
        algo=algo, RTT_ms=rtt, rep=rep, duracion_s=dur,
        goodput_Mbps=goodput, utilizacion=goodput / ETAC,
        tasa_tbf_Mbps=tasa_tbf,
        retransm=d["end"]["sum_sent"]["retransmits"],
        descartes_tbf=est[-1][2] - est[0][2],
        eventos_perdida=len(eventos),
        ciclo_medio_s=(st.mean(b - a for a, b in zip(eventos, eventos[1:])) if len(eventos) > 1 else float("nan")),
        B_bytes=B, cola_media_B=q_media, cola_sobre_B=q_media / B,
        cola_de_sobre_B=st.pstdev(q) / B,
        frac_cola_vacia=sum(v < 1514 for v in q) / len(q),
        rtt0_ms=rtt0, srtt_ms=srtt,
        cola_little_B=(srtt - rtt0) / 1000 * C_BYTES,
        cwnd_media_B=st.mean(cwnd), cwnd_max_B=max(cwnd),
        cpu_MHz_durante=mhz,
    ))
    series[(algo, rtt, rep)] = (cola, t_ini, iv_all, omit, B)

corridas.sort(key=lambda c: (ALGOS.index(c["algo"]), c["RTT_ms"], c["rep"]))
with open(salida / "corridas.csv", "w", newline="") as fh:
    wr = csv.DictWriter(fh, fieldnames=corridas[0].keys()); wr.writeheader(); wr.writerows(corridas)


# ------------------------------------------------- 2. una fila por celda (algo × RTT)
def media_ic(v):
    n = len(v); m = st.mean(v)
    ic = stats.t.ppf(0.975, n - 1) * st.stdev(v) / math.sqrt(n) if n > 1 else float("nan")
    return m, ic


grupos = defaultdict(list)
for c in corridas:
    grupos[(c["algo"], c["RTT_ms"])].append(c)
celdas = []
for (algo, rtt), cs in sorted(grupos.items(), key=lambda k: (ALGOS.index(k[0][0]), k[0][1])):
    u, u_ic = media_ic([c["utilizacion"] for c in cs])
    qb, qb_ic = media_ic([c["cola_sobre_B"] for c in cs])
    celdas.append(dict(
        algo=algo, RTT_ms=rtt, n=len(cs),
        goodput_Mbps=st.mean(c["goodput_Mbps"] for c in cs),
        utilizacion=u, utilizacion_ic95=u_ic,
        cola_sobre_B=qb, cola_sobre_B_ic95=qb_ic,
        cola_little_sobre_B=st.mean(c["cola_little_B"] / c["B_bytes"] for c in cs),
        frac_cola_vacia=st.mean(c["frac_cola_vacia"] for c in cs),
        srtt_ms=st.mean(c["srtt_ms"] for c in cs),
        rtt0_ms=st.mean(c["rtt0_ms"] for c in cs),
        retransm=st.mean(c["retransm"] for c in cs),
        descartes_tbf=st.mean(c["descartes_tbf"] for c in cs),
        eventos_perdida=st.mean(c["eventos_perdida"] for c in cs),
        ciclo_medio_s=st.mean([c["ciclo_medio_s"] for c in cs if not math.isnan(c["ciclo_medio_s"])] or [float("nan")]),
        cwnd_max_sobre_BDP=st.mean(c["cwnd_max_B"] / (c["B_bytes"] * ETA) for c in cs),
    ))
with open(salida / "celdas.csv", "w", newline="") as fh:
    wr = csv.DictWriter(fh, fieldnames=celdas[0].keys()); wr.writeheader(); wr.writerows(celdas)

rtts = sorted({c["RTT_ms"] for c in celdas})

# ------------------------------------------------- 3. gráficos
# Fig 1: utilización
fig, ax = plt.subplots(figsize=(7, 4.5))
ancho = 0.25
for k, a in enumerate(ALGOS):
    fs = [c for c in celdas if c["algo"] == a]
    xs = [rtts.index(c["RTT_ms"]) + (k - 1) * ancho for c in fs]
    ax.bar(xs, [c["utilizacion"] * 100 for c in fs], ancho, yerr=[c["utilizacion_ic95"] * 100 for c in fs],
           capsize=3, color=COLOR[a], label=NOMBRE[a])
ax.axhline(100, color="k", lw=1, ls="--", label="ηC (utilización 100 %)")
ax.set_xticks(range(len(rtts))); ax.set_xticklabels([f"{r} ms" for r in rtts])
lo = min(c["utilizacion"] for c in celdas) * 100
ax.set_ylim(max(0, lo - 5), 101.5)
ax.set_xlabel("RTT"); ax.set_ylabel("goodput / ηC  [%]")
ax.set_title("T2b: utilización con ventana libre y B = BDP (barras = IC 95 %)")
ax.legend(fontsize=8, loc="lower left"); ax.grid(axis="y", alpha=0.3)
fig.tight_layout(); fig.savefig(salida / "fig1_utilizacion.png", dpi=150); plt.close(fig)

# Fig 2: cola media / B
fig, ax = plt.subplots(figsize=(7, 4.5))
for k, a in enumerate(ALGOS):
    fs = [c for c in celdas if c["algo"] == a]
    xs = [rtts.index(c["RTT_ms"]) + (k - 1) * ancho for c in fs]
    ax.bar(xs, [c["cola_sobre_B"] for c in fs], ancho, yerr=[c["cola_sobre_B_ic95"] for c in fs],
           capsize=3, color=COLOR[a], label=NOMBRE[a])
ax.axhline(5 / 9, color=COLOR["reno"], lw=1, ls="--", label="modelo Reno: 5/9·B")
ax.axhline(1, color="gray", lw=1, ls=":", label="B (cola llena)")
ax.set_xticks(range(len(rtts))); ax.set_xticklabels([f"{r} ms" for r in rtts])
ax.set_ylim(0, 1.1)
ax.set_xlabel("RTT"); ax.set_ylabel("cola media del tbf / B")
ax.set_title("T2b: cuánta cola forma cada algoritmo (B = BDP)")
ax.legend(fontsize=8, loc="upper left"); ax.grid(axis="y", alpha=0.3)
fig.tight_layout(); fig.savefig(salida / "fig2_cola_media.png", dpi=150); plt.close(fig)

# Fig 3: Little — cola medida en el tbf contra la deducida del srtt del emisor
fig, ax = plt.subplots(figsize=(6, 5))
for c in corridas:
    ax.scatter(c["cola_media_B"] / 1000, c["cola_little_B"] / 1000, color=COLOR[c["algo"]], s=25)
mx = max(max(c["cola_media_B"], c["cola_little_B"]) for c in corridas) / 1000 * 1.1
ax.plot([0, mx], [0, mx], "k--", lw=1, label="igualdad")
for a in ALGOS:
    ax.scatter([], [], color=COLOR[a], label=NOMBRE[a])
ax.set_xlabel("cola media muestreada en el tbf [kB]")
ax.set_ylabel("(srtt − RTT₀)·C  [kB]")
ax.set_title("Ley de Little: la cola que ve el emisor")
ax.grid(alpha=0.3); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig(salida / "fig3_little.png", dpi=150); plt.close(fig)

# Figuras de la cola en el tiempo (repetición 1 de cada punto, los 3 algoritmos juntos)
for rtt in rtts:
    fig, axs = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    for a in ALGOS:
        if (a, rtt, 1) not in series:
            continue
        cola, t_ini, iv_all, omit, B = series[(a, rtt, 1)]
        axs[0].plot([r[0] - t_ini for r in cola], [r[1] / 1000 for r in cola], lw=0.8, color=COLOR[a], label=NOMBRE[a])
        tx = [x["sum"]["start"] + (0 if x["sum"]["omitted"] else omit) for x in iv_all]
        axs[1].step(tx, [x["streams"][0]["snd_cwnd"] / 1000 for x in iv_all], where="post", color=COLOR[a], lw=1)
    B = C_BYTES * rtt / 1000
    axs[0].axhline(B / 1000, color="k", ls="--", lw=1, label=f"B = BDP = {B/1000:.0f} kB")
    axs[1].axhline(2 * B * ETA / 1000, color="k", ls="--", lw=1, label="2·BDP")
    axs[1].axhline(B * ETA / 1000, color="gray", ls=":", lw=1, label="BDP")
    for ax in axs:
        ax.axvspan(-2, omit, color="gray", alpha=0.12); ax.grid(alpha=0.3)
    axs[0].set_ylabel("cola del tbf [kB]"); axs[0].legend(fontsize=8, loc="upper right")
    axs[0].set_title(f"Ventana libre, RTT = {rtt} ms, B = BDP (repetición 1; gris: descartado)")
    axs[1].set_ylabel("cwnd [kB]"); axs[1].set_xlabel("tiempo desde el inicio de la transferencia [s]")
    axs[1].legend(fontsize=8, loc="upper right")
    axs[1].set_ylim(0, 3 * B * ETA / 1000)
    fig.tight_layout(); fig.savefig(salida / f"cola_rtt{rtt}.png", dpi=150); plt.close(fig)

# ------------------------------------------------- 4. resumen.md
def f(v, d=2):
    return "–" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.{d}f}".replace(".", ",")

L = ["# T2b — Ventana libre con B = BDP: resumen del análisis\n",
     f"Corridas: {len(corridas)}; ηC = {f(ETAC)} Mbit/s. Parte estable: desde el fin del `-O` hasta el final de `-t`.",
     "Cola media: promedio de las muestras del tbf (cada ≈0,1 s). Cola por Little: (srtt − RTT₀)·C, con RTT₀ = mínimo del ping.\n",
     "## Por algoritmo y RTT (media de 3 repeticiones ± IC 95 %)\n",
     "| algo | RTT [ms] | goodput [Mbit/s] | utilización | cola / B | cola Little / B | % muestras con cola vacía | srtt [ms] | eventos de pérdida | descartes en el tbf | retransm. | ciclo medido [s] | ciclo Reno (modelo) [s] | cwnd máx / BDP |",
     "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
for c in celdas:
    mr = modelo_reno(c["RTT_ms"])
    L.append(f"| {c['algo']} | {c['RTT_ms']} | {f(c['goodput_Mbps'])} | {f(c['utilizacion']*100,2)} ± {f(c['utilizacion_ic95']*100,2)} % | "
             f"{f(c['cola_sobre_B'],3)} ± {f(c['cola_sobre_B_ic95'],3)} | {f(c['cola_little_sobre_B'],3)} | {f(c['frac_cola_vacia']*100,1)} % | "
             f"{f(c['srtt_ms'],1)} | {f(c['eventos_perdida'],1)} | {f(c['descartes_tbf'],1)} | {f(c['retransm'],1)} | "
             f"{f(c['ciclo_medio_s'],2)} | {f(mr['ciclo_s'],2) if c['algo']=='reno' else '–'} | {f(c['cwnd_max_sobre_BDP'],2)} |")
L.append("\nModelo de Reno con B = BDP: utilización 100 %, cola media 5/9·B = 0,556·B, ciclo T = 3·BDP²/(2·MSS·C).\n")

L.append("## Por corrida\n")
L.append("| algo | RTT | rep | goodput | cola / B | srtt [ms] | RTT₀ [ms] | eventos | descartes | retransm. | CPU durante [MHz] |")
L.append("|---|---|---|---|---|---|---|---|---|---|---|")
for c in corridas:
    L.append(f"| {c['algo']} | {c['RTT_ms']} | {c['rep']} | {f(c['goodput_Mbps'],3)} | {f(c['cola_sobre_B'],3)} | {f(c['srtt_ms'],1)} | "
             f"{f(c['rtt0_ms'],2)} | {c['eventos_perdida']} | {c['descartes_tbf']} | {c['retransm']} | {f(c['cpu_MHz_durante'],0)} |")
mhz = [c["cpu_MHz_durante"] for c in corridas if not math.isnan(c["cpu_MHz_durante"])]
L.append(f"\nFrecuencia de CPU durante las corridas: mínimo {f(min(mhz),0)} MHz, máximo {f(max(mhz),0)} MHz.")
(salida / "resumen.md").write_text("\n".join(L) + "\n")
print("Listo. Resultados en", salida)
