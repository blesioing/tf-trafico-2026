#!/usr/bin/env python3
"""T3 - Corrida de prueba: cola del tbf, ventana del emisor y goodput.

Uso:
    python3 graf_prueba.py CARPETA            # corrida completa
    python3 graf_prueba.py CARPETA T1 T2      # solo el tramo T1..T2 segundos

CARPETA debe tener:
    cola.txt    sonda de r_bn: una linea por muestra, "epoch json_de_tc"
    iperf.json  salida de iperf3 -R -J --get-server-output
    t0.txt      (opcional) instante exacto de inicio de iperf3, date +%s.%N

Muestra un resumen en la terminal, guarda CARPETA/prueba.png (o
CARPETA/zoom_T1_T2.png) y abre la ventana interactiva de matplotlib.
"""
import json
import sys
from pathlib import Path

import matplotlib.pyplot as plt

C = 100e6           # capacidad del tbf, bit/s
RTT0 = 0.020        # RTT configurado, s
BDP = C * RTT0 / 8  # bytes
ETA = 1448 / 1514   # eficiencia de trama

d = Path(sys.argv[1] if len(sys.argv) > 1 else "prueba")
zoom = (float(sys.argv[2]), float(sys.argv[3])) if len(sys.argv) > 3 else None

# --- iperf3 ---------------------------------------------------------------
ip = json.loads((d / "iperf.json").read_text())
omit = ip["start"]["test_start"].get("omit", 0)
dur = ip["start"]["test_start"]["duration"]

# Inicio de la corrida: el JSON lo trae en segundos enteros; si existe
# t0.txt (con nanosegundos) se usa ese, que alinea mejor con la sonda.
t_ini = ip["start"]["timestamp"]["timesecs"]
if (d / "t0.txt").exists():
    t_ini = float((d / "t0.txt").read_text())


def t_real(iv):
    """iperf3 reinicia el reloj en 0 al terminar -O: se suman los s omitidos."""
    return iv["end"] + (0 if iv.get("omitted", False) else omit)


# goodput que recibe cli
cli = [(t_real(iv["sum"]), iv["sum"]["bits_per_second"] / 1e6) for iv in ip["intervals"]]

# ventana del emisor (srv), viene en la salida del servidor
cwnd = []  # (t, ventana KB, rtt ms, retransmisiones, omitido)
srv = ip.get("server_output_json")
if srv:
    for iv in srv["intervals"]:
        s = iv["streams"][0]
        cwnd.append((t_real(s), s["snd_cwnd"] / 1000, s.get("rtt", 0) / 1000,
                     s.get("retransmits", 0), s.get("omitted", False)))
else:
    print("AVISO: no hay server_output_json (falta --get-server-output o -J en el servidor)")

# --- sonda de cola --------------------------------------------------------
B = None
tc_t, tc_q, tc_drops = [], [], []
for linea in (d / "cola.txt").read_text().splitlines():
    try:
        ts, js = linea.split(" ", 1)
        q = json.loads(js)[0]
    except (ValueError, IndexError):
        continue
    if B is None:
        # tc no informa el limit en JSON, solo lat (tiempo de vaciado):
        # limit = lat * rate + burst, redondeado a 500 B
        o = q["options"]
        B = round((o["lat"] * o["rate"] / 1e6 + o["burst"]) / 500) * 500
    tc_t.append(float(ts) - t_ini)
    tc_q.append(q["backlog"] / 1000)
    tc_drops.append(q["drops"])

# --- resumen (solo la parte medida, despues de -O) -------------------------
med = [i for i, t in enumerate(tc_t) if omit <= t <= omit + dur]
q_med = [tc_q[i] for i in med]
drops_med = tc_drops[med[-1]] - tc_drops[med[0]] if med else 0
red = [c for c in cwnd if not c[4]]
caidas = [b[1] < 0.85 * a[1] for a, b in zip(red, red[1:])]
# un corte puede quedar partido en dos intervalos seguidos: cuenta una vez
eventos = sum(1 for i, c in enumerate(caidas) if c and (i == 0 or not caidas[i - 1]))

print(f"goodput (end)           : {ip['end']['sum_received']['bits_per_second']/1e6:.2f} Mbit/s"
      f"  (eta*C = {ETA*C/1e6:.2f})")
print(f"retransmisiones (iperf) : {ip['end']['sum_sent'].get('retransmits')}")
print(f"descartes del tbf       : {drops_med}")
print(f"reducciones de ventana  : {eventos}  (caidas > 15 % entre intervalos)")
if q_med:
    print(f"cola media              : {sum(q_med)/len(q_med):.1f} KB  (B = {B/1000:.0f} KB)")
    print(f"muestras con cola vacia : {100*sum(1 for x in q_med if x == 0)/len(q_med):.1f} %")

# --- grafico --------------------------------------------------------------
fig, ax = plt.subplots(3, 1, figsize=(11, 8), sharex=True)
for a in ax:
    a.axvspan(0, omit, color="0.9", lw=0)   # zona descartada con -O

ax[0].plot(tc_t, tc_q, lw=0.8, marker=".", ms=3)
ax[0].axhline(B / 1000, ls="--", c="r", lw=0.8, label=f"B = {B/1000:.0f} KB")
ax[0].legend(loc="upper right")
ax[0].set_ylabel("cola tbf (KB)")

if cwnd:
    ax[1].plot([c[0] for c in cwnd], [c[1] for c in cwnd], lw=0.8, marker=".", ms=3, label="snd_cwnd")
    ax[1].axhline((BDP + B) / 1000, ls="--", c="r", lw=0.8, label="BDP + B")
    ax[1].axhline(BDP / 1000, ls=":", c="k", lw=0.8, label="BDP")
    for c in cwnd:
        if c[3] and not c[4]:
            ax[1].plot(c[0], c[1], "rx", ms=5)   # intervalo con retransmisiones
    ax[1].legend(loc="upper right")
ax[1].set_ylabel("ventana (KB)")

ax[2].plot([c[0] for c in cli], [c[1] for c in cli], lw=0.8, marker=".", ms=3)
ax[2].axhline(ETA * C / 1e6, ls="--", c="r", lw=0.8, label="η·C")
ax[2].legend(loc="lower right")
ax[2].set_ylabel("goodput (Mbit/s)")
ax[2].set_xlabel("tiempo desde el inicio de iperf3 (s)")

if zoom:
    for a in ax:
        a.set_xlim(*zoom)

fig.suptitle(f"T3 prueba: Reno, C = 100 Mbit/s, RTT 20 ms, B = {B/1000:.0f} KB")
fig.tight_layout()
nombre = "prueba.png" if not zoom else f"zoom_{sys.argv[2]}_{sys.argv[3]}.png"
fig.savefig(d / nombre, dpi=120)
print(f"grafico: {d/nombre}")
plt.show()
