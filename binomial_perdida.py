import json, glob
import numpy as np
from scipy import stats
import matplotlib.pyplot as plt

DESC = 10                                   # descartar el primer segundo
fig, ejes = plt.subplots(1, 3, figsize=(15, 4.5))

for eje, p in zip(ejes, ["0.1", "1", "5"]):
    perd, paq = [], []
    for f in sorted(glob.glob(f"results/t1/perdida/p{p}/r*/iperf.json")):
        iv = [x["sum"] for x in json.load(open(f))["intervals"]][DESC:]
        perd += [x["lost_packets"] for x in iv]
        paq += [x["packets"] for x in iv]
    perd = np.array(perd); N = len(perd)
    n = int(round(np.mean(paq))); q = float(p) / 100

    kmax = perd.max()
    ks = np.arange(kmax + 1)
    obs = np.array([(perd == k).sum() for k in ks])
    esp = N * stats.binom.pmf(ks, n, q)
    esp[-1] = N * stats.binom.sf(kmax - 1, n, q)          # la última clase incluye la cola (k >= kmax)

    # juntar clases hasta que cada una espere al menos 5
    O, E, o_acc, e_acc = [], [], 0, 0
    for o, e in zip(obs, esp):
        o_acc += o; e_acc += e
        if e_acc >= 5: O.append(o_acc); E.append(e_acc); o_acc = e_acc = 0
    if e_acc > 0: O[-1] += o_acc; E[-1] += e_acc
    E = np.array(E) * sum(O) / sum(E)
    chi2, pval = stats.chisquare(O, E)

    eje.bar(ks, obs, color="tab:blue", alpha=0.6, edgecolor="black", label=f"medido ({N} intervalos)")
    eje.plot(ks, esp, "o", color="tab:red", label=f"Binomial(n = {n}, p = {p} %)")
    eje.set_title(f"Pérdidas por intervalo de 0,1 s - p = {p} %")
    eje.set_xlabel("paquetes perdidos en el intervalo"); eje.set_ylabel("cantidad de intervalos")
    eje.grid(True, alpha=0.3); eje.legend()
    print(f"p = {p:>3} % | intervalos = {N} | n = {n} | media = {perd.mean():.3f} (modelo {n*q:.3f}) | "
          f"var = {perd.var(ddof=1):.3f} (modelo {n*q*(1-q):.3f}) | chi2 = {chi2:.2f}, gl = {len(O)-1}, p = {pval:.3f}")

plt.tight_layout()
plt.savefig("results/t1/perdida/binomial.png", dpi=120)
print("guardado: results/t1/perdida/binomial.png")
plt.show()
