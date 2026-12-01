import json, sys
import matplotlib.pyplot as plt

carpeta = sys.argv[1]                      # ej: results/t1/cwnd_c25
fig, (ax_w, ax_r, ax_g) = plt.subplots(3, 1, figsize=(12, 10), sharex=True)

for alg, color in [("reno", "tab:blue"), ("cubic", "tab:orange")]:
    d = json.load(open(f"{carpeta}/{alg}/iperf.json"))

    # lado emisor (srv): ventana, RTT y retransmisiones
    emi = [x["streams"][0] for x in d["server_output_json"]["intervals"]]
    t_e = [0.5 * (k + 1) for k in range(len(emi))]
    cwnd = [s["snd_cwnd"] / 1000 for s in emi]                 # KB
    rtt = [s["rtt"] / 1000 for s in emi]                       # ms
    ax_w.plot(t_e, cwnd, marker=".", color=color, label=alg)
    ax_r.plot(t_e, rtt, marker=".", color=color, label=alg)
    perd = [(t, w) for t, w, s in zip(t_e, cwnd, emi) if s.get("retransmits", 0) > 0]
    if perd:
        ax_w.scatter(*zip(*perd), marker="x", s=80, color="red", zorder=3)

    # lado receptor (cli): goodput
    rec = [x["sum"] for x in d["intervals"]]
    t_r = [0.5 * (k + 1) for k in range(len(rec))]
    ax_g.plot(t_r, [x["bits_per_second"] / 1e6 for x in rec], marker=".", color=color, label=alg)

for ax in (ax_w, ax_r, ax_g):
    ax.axvspan(0, 3, color="gray", alpha=0.15)                 # los 3 s del -O
    ax.set_xlabel("tiempo (s)")
    ax.tick_params(labelbottom=True)
    ax.grid(True, alpha=0.3)
    ax.legend()
ax_w.set_ylabel("cwnd (KB)")
ax_w.set_title(f"{carpeta}  (x roja = intervalo con retransmisiones, gris = -O)")
ax_r.set_ylabel("RTT (ms)")
ax_g.set_ylabel("goodput receptor (Mbit/s)")
plt.tight_layout()
plt.savefig(f"{carpeta}/cwnd.png", dpi=120)
print("guardado:", f"{carpeta}/cwnd.png")
plt.show()