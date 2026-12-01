import json, glob
import matplotlib.pyplot as plt

capacidades = [100, 50, 25, 10]
colores = {100: "tab:blue", 50: "tab:orange", 25: "tab:green", 10: "tab:red"}
eta = 1448 / 1514
ini, fin = 2, 2                                    # intervalos descartados al principio y al final

fig, ejes = plt.subplots(2, 1, figsize=(12, 8), sharex=True, sharey=True)

for eje, alg in zip(ejes, ["reno", "cubic"]):
    for C in capacidades:
        series = []
        for f in sorted(glob.glob(f"results/t1/tbf_c{C}/{alg}_r*/iperf.json")):
            d = json.load(open(f))
            val = [x["sum"] for x in d["intervals"] if not x["sum"]["omitted"]]
            val = val[ini:len(val) - fin]
            t = [x["end"] for x in val]
            series.append([x["bits_per_second"] / 1e6 for x in val])
        prom = [sum(v) / len(v) for v in zip(*series)]          # promedio de las repeticiones, intervalo a intervalo
        eje.plot(t, prom, marker=".", color=colores[C], label=f"C = {C} Mbit/s")
        eje.axhline(eta * C, color=colores[C], linestyle="--", linewidth=1)
    eje.set_title(f"{alg} - goodput según la capacidad (promedio de 3 corridas; línea punteada = η·C)")
    eje.set_xlabel("tiempo (s)")
    eje.set_ylabel("goodput (Mbit/s)")
    eje.tick_params(labelbottom=True)
    eje.grid(True, alpha=0.3)
    eje.legend(loc="upper right")

plt.tight_layout()
plt.savefig("results/t1/capacidades.png", dpi=120)
print("guardado: results/t1/capacidades.png")
plt.show()