import re, sys, glob, os
import matplotlib.pyplot as plt

# RTT base: el promedio del ping sin netem
base_txt = open("results/t1/rtt/base/ping.txt").read()
base = float(re.search(r"= [\d.]+/([\d.]+)/", base_txt).group(1))

def rtt_de_tcpdump(archivo):
    req, rep = {}, {}
    for l in open(archivo):
        m = re.match(r"([\d.]+) .*echo (request|reply), id \d+, seq (\d+)", l)
        if m:
            t, tipo, seq = float(m.group(1)), m.group(2), int(m.group(3))
            (req if tipo == "request" else rep)[seq] = t
    return [(rep[s] - req[s]) * 1000 for s in req if s in rep]

def rtt_de_ping(archivo):
    return [float(x) for x in re.findall(r"time=([\d.]+) ms", open(archivo).read())]

def graficar(rtt_conf):
    carpeta = f"results/t1/rtt/d{int(rtt_conf)}"
    # juntar las tandas, usando tcpdump cuando existe
    rtt, fuentes = [], set()
    for d in sorted(glob.glob(f"{carpeta}/r*")):
        if os.path.exists(f"{d}/tcpdump.txt"):
            rtt += rtt_de_tcpdump(f"{d}/tcpdump.txt"); fuentes.add("tcpdump")
        else:
            rtt += rtt_de_ping(f"{d}/ping.txt"); fuentes.add("ping")

    n = len(rtt)
    esperado = rtt_conf + base
    media = sum(rtt) / n
    orden = sorted(rtt)
    mediana = orden[n // 2]
    p95 = orden[int(0.95 * n)]
    desvio = (sum((x - media) ** 2 for x in rtt) / (n - 1)) ** 0.5

    # barras de 0,1 ms centradas en múltiplos de 0,1
    ancho = 0.1
    inicio = round(min(rtt), 1) - 0.25
    bordes = [inicio + ancho * k for k in range(int((max(rtt) - min(rtt)) / ancho) + 6)]

    # modelo: suma de dos uniformes U(0, a) por encima del esperado
    a = media - esperado
    xs = [esperado + 2 * a * k / 200 for k in range(201)]
    tri = [n * ancho * ((x - esperado) / a**2 if x - esperado <= a else (2 * a - (x - esperado)) / a**2) for x in xs]

    fig = plt.figure(figsize=(12, 5))
    fig.canvas.manager.set_window_title(f"RTT {rtt_conf:g} ms")
    plt.hist(rtt, bins=bordes, edgecolor="black", alpha=0.6, label=f"medido (n = {n}, {' + '.join(sorted(fuentes))})")
    plt.axvline(esperado, color="black", linestyle="--", label=f"esperado = {esperado:.2f} ms")
    plt.axvline(media, color="tab:red", label=f"media = {media:.2f} ms")
    plt.axvline(mediana, color="tab:purple", linestyle=":", label=f"mediana = {mediana:.2f} ms")
    plt.plot(xs, tri, color="tab:green", linewidth=2, label="modelo: suma de dos uniformes")
    plt.title(f"Distribución del RTT - netem {rtt_conf:g} ms (3 tandas juntas)")
    plt.xlabel("RTT (ms)")
    plt.ylabel("cantidad de pings")
    plt.grid(True, alpha=0.3)
    plt.legend()
    plt.tight_layout()
    plt.savefig(f"{carpeta}/histograma.png", dpi=120)
    print(f"RTT {rtt_conf:g} | n = {n} | esperado = {esperado:.3f} | media = {media:.3f} | mediana = {mediana:.3f} | "
          f"desvío = {desvio:.3f} | p95 = {p95:.3f} | max = {max(rtt):.3f} ms")

for valor in sys.argv[1:]:
    graficar(float(valor))
plt.show()      # muestra todas las figuras juntas
