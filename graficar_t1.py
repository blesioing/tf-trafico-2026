import json, glob, sys
import matplotlib.pyplot as plt

escenario = sys.argv[1]                                       # ej: tbf_c10
descarte = int(sys.argv[2]) if len(sys.argv) > 2 else 1       # intervalos a descartar al principio (después del -O)
descarte_fin = int(sys.argv[3]) if len(sys.argv) > 3 else 0   # intervalos a descartar al final

fig, ejes = plt.subplots(2, 1, figsize=(12, 8), sharex=True, sharey=True)

for eje, alg in zip(ejes, ["reno", "cubic"]):
    for f in sorted(glob.glob(f"results/t1/{escenario}/{alg}_r*/iperf.json")):
        d = json.load(open(f))
        val = [x["sum"] for x in d["intervals"] if not x["sum"]["omitted"]]
        val = val[descarte:len(val) - descarte_fin]
        t = [x["end"] for x in val]
        g = [x["bits_per_second"] / 1e6 for x in val]
        eje.plot(t, g, marker=".", label=f.split("/")[-2])
    eje.set_title(f"{alg} - {escenario} (descarte: {descarte} al inicio, {descarte_fin} al final)")
    eje.set_xlabel("tiempo (s)")
    eje.set_ylabel("goodput (Mbit/s)")
    eje.tick_params(labelbottom=True)
    eje.grid(True, alpha=0.3)
    eje.legend()
plt.tight_layout()
plt.savefig(f"results/t1/{escenario}.png", dpi=120)
print("guardado:", f"results/t1/{escenario}.png")
plt.show()