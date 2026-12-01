#!/usr/bin/env python3
"""Análisis de la serie T2a (ventana fija).

Uso:  python3 parte1/analizar_t2.py results/t2/ventana

Lee los JSON de iperf3 y los tc de cada corrida y genera, en <carpeta>/analisis/:
  corridas.csv   una fila por corrida
  celdas.csv     una fila por punto (algoritmo, W, RTT) con media e IC 95 %
  resumen.md     tablas, regresiones y comparación Reno / Cubic
  fig1_x_vs_WRTT.png, fig2_x_vs_W.png, fig3_ventana_efectiva.png, fig4_rtt.png
"""
import sys, json, re, csv, math, statistics as st
from pathlib import Path
from collections import defaultdict, Counter

import numpy as np
from scipy import stats
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# ---------------------------------------------------------------- constantes
C = 100e6                      # capacidad del tbf [bit/s]
ETA = 1448 / 1514              # eficiencia: carga útil / trama Ethernet
ETAC = ETA * C / 1e6           # techo de goodput [Mbit/s] = 95,64
REGION = 0.8                   # región limitada por ventana: W_ef/RTT <= 0,8·ηC

carpeta = Path(sys.argv[1] if len(sys.argv) > 1 else "results/t2/ventana")
salida = carpeta / "analisis"
salida.mkdir(exist_ok=True)
patron = re.compile(r"(reno|cubic|bbr)_w(\d+)k_rtt(\d+)_r(\d+)\.json$")


def tbf_contadores(archivo):
    """Devuelve (paquetes, descartados) del tbf (primera línea 'Sent')."""
    m = re.search(r"Sent \d+ bytes (\d+) pkt \(dropped (\d+)", archivo.read_text())
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


# ------------------------------------------------- 1. una fila por corrida
corridas = []
for f in sorted(carpeta.glob("*.json")):
    m = patron.search(f.name)
    if not m:
        continue
    algo, w_kib, rtt, rep = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
    d = json.loads(f.read_text())
    if "error" in d:
        print("con error, la salteo:", f.name)
        continue
    srv = d["server_output_json"]
    # intervalos del emisor sin el transitorio (-O 3) y sin el último, que es de cierre
    iv = [x["streams"][0] for x in srv["intervals"] if not x["sum"]["omitted"]][:-1]
    w_ef = Counter(x["snd_wnd"] for x in iv).most_common(1)[0][0]   # valor más frecuente
    srtt = st.mean(x["rtt"] for x in iv) / 1000                        # ms
    base = f.with_suffix("")
    pa, da = tbf_contadores(Path(str(base) + ".tc_antes.txt"))
    pd_, dd = tbf_contadores(Path(str(base) + ".tc_despues.txt"))
    corridas.append(dict(
        algo=algo, W_KiB=w_kib, RTT_ms=rtt, rep=rep,
        goodput_Mbps=d["end"]["sum_received"]["bits_per_second"] / 1e6,
        retransm=d["end"]["sum_sent"].get("retransmits", 0),
        rcvbuf=d["start"]["rcvbuf_actual"],
        W_ef_B=w_ef,
        cwnd_max_B=max(x["snd_cwnd"] for x in iv),
        srtt_ms=srtt,
        tbf_descartes=dd - da,
        cpu_cli=d["end"]["cpu_utilization_percent"]["host_total"],
    ))

if not corridas:
    sys.exit("No encontré JSON en " + str(carpeta))
with open(salida / "corridas.csv", "w", newline="") as fh:
    wr = csv.DictWriter(fh, fieldnames=corridas[0].keys())
    wr.writeheader()
    wr.writerows(corridas)


# ------------------------------------------------- 2. una fila por celda
def modelo(w_bytes, rtt_ms):
    """x = min(ηC, W/RTT) en Mbit/s."""
    return min(ETAC, w_bytes * 8 / (rtt_ms / 1000) / 1e6)


grupos = defaultdict(list)
for c in corridas:
    grupos[(c["algo"], c["W_KiB"], c["RTT_ms"])].append(c)

celdas = []
for (algo, w, rtt), cs in sorted(grupos.items()):
    x = [c["goodput_Mbps"] for c in cs]
    n = len(x)
    media = st.mean(x)
    de = st.stdev(x) if n > 1 else 0.0
    ic = stats.t.ppf(0.975, n - 1) * de / math.sqrt(n) if n > 1 else float("nan")
    w_ef = st.mean(c["W_ef_B"] for c in cs)
    srtt = st.mean(c["srtt_ms"] for c in cs)
    m_nom = modelo(w * 1024, rtt)       # ventana pedida, RTT configurado
    m_ef = modelo(w_ef, rtt)            # ventana efectiva, RTT configurado
    m_srtt = modelo(w_ef, srtt)         # ventana efectiva, srtt medido
    celdas.append(dict(
        algo=algo, W_KiB=w, RTT_ms=rtt, n=n,
        x_media=media, x_de=de, x_ic95=ic,
        W_ef_B=w_ef, W_ef_sobre_W=w_ef / (w * 1024), srtt_ms=srtt,
        x_mod_nominal=m_nom, x_mod_efectiva=m_ef, x_mod_srtt=m_srtt,
        err_nominal_pct=(media - m_nom) / m_nom * 100,
        err_efectiva_pct=(media - m_ef) / m_ef * 100,
        err_srtt_pct=(media - m_srtt) / m_srtt * 100,
        limitada_por_ventana=(w_ef * 8 / (rtt / 1000) / 1e6) <= REGION * ETAC,
        retransm=sum(c["retransm"] for c in cs),
        tbf_descartes=sum(c["tbf_descartes"] for c in cs),
    ))

with open(salida / "celdas.csv", "w", newline="") as fh:
    wr = csv.DictWriter(fh, fieldnames=celdas[0].keys())
    wr.writeheader()
    wr.writerows(celdas)


# ------------------------------------------------- 3. regresión log-log
def regresion(filas, clave_w, clave_rtt):
    """Ajusta log10(x) = a + b·log10(W/RTT) sobre las celdas de la región."""
    xs = np.array([math.log10(f[clave_w] * 8 / (f[clave_rtt] / 1000) / 1e6) for f in filas])
    ys = np.array([math.log10(f["x_media"]) for f in filas])
    r = stats.linregress(xs, ys)
    t = stats.t.ppf(0.975, len(xs) - 2)
    return dict(n=len(xs), pendiente=r.slope, ic=t * r.stderr,
                ordenada=r.intercept, factor=10 ** r.intercept, R2=r.rvalue ** 2)


region = [c for c in celdas if c["limitada_por_ventana"]]
for c in region:
    c["W_nom_B"] = c["W_KiB"] * 1024
regs = {
    "W pedida / RTT configurado": regresion(region, "W_nom_B", "RTT_ms"),
    "W efectiva / RTT configurado": regresion(region, "W_ef_B", "RTT_ms"),
    "W efectiva / srtt medido": regresion(region, "W_ef_B", "srtt_ms"),
}
regs_algo = {a: regresion([c for c in region if c["algo"] == a], "W_ef_B", "srtt_ms")
             for a in sorted({c["algo"] for c in region})}

# ------------------------------------------------- 4. Reno vs Cubic
pares = []
for c in celdas:
    if c["algo"] != "reno":
        continue
    otro = next((o for o in celdas if o["algo"] == "cubic" and o["W_KiB"] == c["W_KiB"]
                 and o["RTT_ms"] == c["RTT_ms"]), None)
    if otro:
        pares.append((c, otro, (c["x_media"] - otro["x_media"]) / otro["x_media"] * 100))

# ------------------------------------------------- 5. gráficos
colores = {"reno": "#1f77b4", "cubic": "#d62728", "bbr": "#2ca02c"}
marcas = {10: "o", 20: "s", 50: "^", 100: "D", 200: "v"}

# Fig 1: x medido contra W_ef/RTT configurado (log-log) con el modelo
fig, ax = plt.subplots(figsize=(7, 5.5))
z = np.logspace(0, 3, 200)
ax.plot(z, np.minimum(z, ETAC), "k-", lw=1, label="modelo x = min(ηC, W/RTT)")
for c in celdas:
    wr = c["W_ef_B"] * 8 / (c["RTT_ms"] / 1000) / 1e6
    ax.scatter(wr, c["x_media"], marker=marcas[c["RTT_ms"]], s=40,
               facecolors=colores[c["algo"]] if c["limitada_por_ventana"] else "none",
               edgecolors=colores[c["algo"]])
for a, col in colores.items():
    if any(c["algo"] == a for c in celdas):
        ax.scatter([], [], color=col, label=a.capitalize())
for r, mk in marcas.items():
    ax.scatter([], [], marker=mk, color="gray", label=f"RTT {r} ms")
ax.scatter([], [], marker="o", facecolors="none", edgecolors="gray", label="fuera de la región (hueco)")
ax.axhline(ETAC, color="gray", ls=":", lw=1)
ax.set_xscale("log"); ax.set_yscale("log")
ax.set_xlabel("W efectiva / RTT configurado  [Mbit/s]")
ax.set_ylabel("goodput medido  [Mbit/s]")
ax.set_title("T2a: goodput contra W/RTT (C = 100 Mbit/s)")
ax.grid(True, which="both", alpha=0.3)
ax.legend(fontsize=8, loc="upper left")
fig.tight_layout(); fig.savefig(salida / "fig1_x_vs_WRTT.png", dpi=150); plt.close(fig)

# Fig 2: goodput contra W pedida, una curva por RTT (Reno)
fig, ax = plt.subplots(figsize=(7, 5))
for r, mk in marcas.items():
    fs = sorted((c for c in celdas if c["algo"] == "reno" and c["RTT_ms"] == r), key=lambda c: c["W_KiB"])
    if not fs:
        continue
    ax.errorbar([c["W_KiB"] for c in fs], [c["x_media"] for c in fs],
                yerr=[c["x_ic95"] for c in fs], marker=mk, capsize=3, label=f"RTT {r} ms")
ax.axhline(ETAC, color="gray", ls=":", lw=1, label=f"ηC = {ETAC:.2f} Mbit/s")
ax.set_xscale("log", base=2); ax.set_yscale("log")
ax.set_xticks([32, 64, 128, 256, 512, 1024]); ax.set_xticklabels(["32", "64", "128", "256", "512", "1024"])
ax.set_xlabel("ventana pedida -w  [KiB]"); ax.set_ylabel("goodput  [Mbit/s]")
ax.set_title("T2a: goodput según la ventana (Reno; barras = IC 95 %)")
ax.grid(True, which="both", alpha=0.3); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig(salida / "fig2_x_vs_W.png", dpi=150); plt.close(fig)

# Fig 3: ventana efectiva contra pedida
fig, ax = plt.subplots(figsize=(6, 5))
ws = sorted({c["W_KiB"] for c in celdas})
ef = [st.mean(c["W_ef_B"] for c in celdas if c["W_KiB"] == w) / 1024 for w in ws]
ax.plot(ws, ws, "k--", lw=1, label="W efectiva = W pedida")
ax.plot(ws, ef, "o-", label="W efectiva (snd_wnd)")
ax.plot(ws, [2 * w for w in ws], ":", color="gray", label="buffer real = 2·W pedida")
ax.set_xscale("log", base=2); ax.set_yscale("log", base=2)
ax.set_xlabel("W pedida [KiB]"); ax.set_ylabel("[KiB]")
ax.set_title("Ventana efectiva que anuncia Linux")
ax.grid(True, which="both", alpha=0.3); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig(salida / "fig3_ventana_efectiva.png", dpi=150); plt.close(fig)

# Fig 4: srtt medido contra RTT configurado
fig, ax = plt.subplots(figsize=(6, 5))
for c in celdas:
    ax.scatter(c["RTT_ms"], c["srtt_ms"], color=colores[c["algo"]],
               facecolors=colores[c["algo"]] if c["limitada_por_ventana"] else "none", s=30)
ax.plot([8, 250], [8, 250], "k--", lw=1, label="srtt = RTT configurado")
ax.set_xscale("log"); ax.set_yscale("log")
ax.set_xlabel("RTT configurado [ms]"); ax.set_ylabel("srtt medido por el emisor [ms]")
ax.set_title("srtt: lleno = limitada por ventana, hueco = limitada por C")
ax.grid(True, which="both", alpha=0.3); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig(salida / "fig4_rtt.png", dpi=150); plt.close(fig)

# ------------------------------------------------- 6. resumen.md
def f2(v, d=2):
    return f"{v:.{d}f}".replace(".", ",")

L = []
L.append("# T2a — Ventana fija: resumen del análisis\n")
L.append(f"Corridas: {len(corridas)}; celdas: {len(celdas)}; ηC = {f2(ETAC)} Mbit/s (η = 1448/1514).")
L.append(f"Región limitada por ventana: W_ef/RTT_config ≤ {f2(REGION,1)}·ηC ({len(region)} celdas).")
L.append(f"Retransmisiones totales: {sum(c['retransm'] for c in corridas)}; descartes en el tbf: "
         f"{sum(c['tbf_descartes'] for c in corridas)}.\n")

L.append("## Ventana efectiva\n")
L.append("| W pedida [KiB] | buffer real [B] | W efectiva [B] | W_ef / W pedida | W_ef / buffer |")
L.append("|---|---|---|---|---|")
for w in ws:
    cs = [c for c in corridas if c["W_KiB"] == w]
    we = st.mean(c["W_ef_B"] for c in cs); rb = st.mean(c["rcvbuf"] for c in cs)
    L.append(f"| {w} | {rb:.0f} | {we:.0f} | {f2(we/(w*1024),3)} | {f2(we/rb,3)} |")

L.append("\n## Regresión log10(x) = a + b·log10(W/RTT) en la región limitada por ventana\n")
L.append("| Variable explicativa | n | pendiente b | IC 95 % de b | factor 10^a | R² |")
L.append("|---|---|---|---|---|---|")
for k, r in list(regs.items()) + [(f"W efectiva / srtt — solo {a}", r) for a, r in regs_algo.items()]:
    L.append(f"| {k} | {r['n']} | {f2(r['pendiente'],4)} | ± {f2(r['ic'],4)} | {f2(r['factor'],4)} | {f2(r['R2'],5)} |")
L.append("\nSi el modelo vale, la pendiente debe ser 1 y el factor 10^a también 1 (x = W/RTT exacto).\n")

L.append("## Error del modelo por celda (media de las 3 repeticiones)\n")
L.append("| algo | W [KiB] | RTT [ms] | x medido ± IC95 [Mbit/s] | srtt [ms] | modelo W pedida/RTT | modelo W_ef/RTT | modelo W_ef/srtt | err. W pedida | err. W_ef/RTT | err. W_ef/srtt | región |")
L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
for c in celdas:
    L.append(f"| {c['algo']} | {c['W_KiB']} | {c['RTT_ms']} | {f2(c['x_media'],3)} ± {f2(c['x_ic95'],3)} | "
             f"{f2(c['srtt_ms'])} | {f2(c['x_mod_nominal'])} | {f2(c['x_mod_efectiva'])} | {f2(c['x_mod_srtt'])} | "
             f"{f2(c['err_nominal_pct'],1)} % | {f2(c['err_efectiva_pct'],1)} % | {f2(c['err_srtt_pct'],1)} % | "
             f"{'ventana' if c['limitada_por_ventana'] else 'C'} |")

def resumen_err(clave, filas):
    v = [abs(c[clave]) for c in filas]
    return f"mediana {f2(st.median(v),2)} %, máximo {f2(max(v),2)} %"

L.append("\nError absoluto en la región limitada por ventana:\n")
L.append(f"- con W pedida y RTT configurado: {resumen_err('err_nominal_pct', region)}")
L.append(f"- con W efectiva y RTT configurado: {resumen_err('err_efectiva_pct', region)}")
L.append(f"- con W efectiva y srtt: {resumen_err('err_srtt_pct', region)}")
fuera = [c for c in celdas if not c["limitada_por_ventana"]]
if fuera:
    L.append(f"\nFuera de la región (limitadas por C): goodput entre {f2(min(c['x_media'] for c in fuera))} y "
             f"{f2(max(c['x_media'] for c in fuera))} Mbit/s; error contra ηC: {resumen_err('err_efectiva_pct', fuera)}.")

L.append("\n## Reno contra Cubic (misma W y RTT)\n")
L.append("| W [KiB] | RTT [ms] | Reno | Cubic | diferencia |")
L.append("|---|---|---|---|---|")
for r, c, dif in pares:
    L.append(f"| {r['W_KiB']} | {r['RTT_ms']} | {f2(r['x_media'],3)} | {f2(c['x_media'],3)} | {f2(dif,2)} % |")
difs = [abs(p[2]) for p in pares]
if difs:
    L.append(f"\nDiferencia absoluta: mediana {f2(st.median(difs),3)} %, máxima {f2(max(difs),2)} %. "
             "Un bloque de iperf3 (128 KiB en 20 s) equivale a 0,052 Mbit/s.")

(salida / "resumen.md").write_text("\n".join(L) + "\n")
print("Listo. Resultados en", salida)
for k, r in regs.items():
    print(f"  {k}: pendiente {r['pendiente']:.4f} ± {r['ic']:.4f}, factor {r['factor']:.4f}, R² {r['R2']:.5f}")
