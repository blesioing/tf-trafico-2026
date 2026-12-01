import re, glob, os, math
import numpy as np
from scipy import stats

sigma0 = 1.27
base = float(re.search(r"= [\d.]+/([\d.]+)/", open("results/t1/rtt/base/ping.txt").read()).group(1))

def rtt_tcpdump(f):
    req, rep = {}, {}
    for l in open(f):
        m = re.match(r"([\d.]+) .*echo (request|reply), id \d+, seq (\d+)", l)
        if m:
            (req if m.group(2) == "request" else rep)[int(m.group(3))] = float(m.group(1))
    return [(rep[s] - req[s]) * 1000 for s in req if s in rep]

def rtt_ping(f):
    return [float(x) for x in re.findall(r"time=([\d.]+) ms", open(f).read())]

def cargar(carpeta):
    datos, fuente = [], ""
    for d in sorted(glob.glob(f"{carpeta}/r*")):
        if os.path.exists(f"{d}/tcpdump.txt"): datos += rtt_tcpdump(f"{d}/tcpdump.txt"); fuente = "tcpdump"
        else: datos += rtt_ping(f"{d}/ping.txt"); fuente = "ping"
    return np.array(datos), fuente

def describir(nombre, x, fuente):
    W, pW = stats.shapiro(x)
    print(f"{nombre:16} | n = {len(x)} ({fuente}) | media = {x.mean():.3f} | desvío = {x.std(ddof=1):.3f} | "
          f"asimetría = {stats.skew(x):+.2f} | curtosis exceso = {stats.kurtosis(x):+.2f} | Shapiro W = {W:.4f}, p = {pW:.2g}")

print("=== RTT sin jitter: ¿es normal? ===")
for r in [10, 50, 100, 200]:
    x, f = cargar(f"results/t1/rtt/d{r}")
    describir(f"RTT {r} ms", x, f)

print("\n=== RTT con jitter (RTT 50 ms): ¿es la normal del modelo? ===")
for J in [2, 10]:
    x, f = cargar(f"results/t1/jitter/j{J}")
    describir(f"jitter {J} ms", x, f)
    mu, sig = x.mean(), math.sqrt(2 * J**2 + sigma0**2)
    k = 20
    bordes = stats.norm.ppf(np.linspace(0, 1, k + 1), mu, sig)       # 20 clases equiprobables
    obs = np.histogram(x, bins=bordes)[0]
    esp = np.full(k, len(x) / k)
    chi2, p = stats.chisquare(obs, esp, ddof=1)                       # gl = k - 1 - 1 (media estimada)
    print(f"{'':16} | chi-cuadrado vs N({mu:.2f}; {sig:.2f}) con {k} clases: chi2 = {chi2:.1f}, gl = {k-2}, p = {p:.3f}")
