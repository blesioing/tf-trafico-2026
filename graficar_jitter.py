import re, glob, math
import matplotlib.pyplot as plt

sigma0 = 1.27          # desvío del RTT con 50 ms sin jitter (ms)

def rtt_de_tcpdump(archivo):
    req, rep = {}, {}
    for l in open(archivo):
        m = re.match(r"([\d.]+) .*echo (request|reply), id \d+, seq (\d+)", l)
        if m:
            t, tipo, seq = float(m.group(1)), m.group(2), int(m.group(3))
            (req if tipo == "request" else rep)[seq] = t
    return [(rep[s] - req[s]) * 1000 for s in req if s in rep]

for J, ancho in [(2, 0.5), (10, 2.0)]:
    rtt = []
    for f in sorted(glob.glob(f"results/t1/jitter/j{J}/r*/tcpdump.txt")):
        rtt += rtt_de_tcpdump(f)
    n = len(rtt)
    media = sum(rtt) / n
    desvio = (sum((x - media) ** 2 for x in rtt) / (n - 1)) ** 0.5
    asim = sum((x - media) ** 3 for x in rtt) / n / desvio ** 3
    dentro1 = 100 * sum(abs(x - media) <= desvio for x in rtt) / n
    dentro2 = 100 * sum(abs(x - media) <= 2 * desvio for x in rtt) / n
    sig_mod = math.sqrt(2 * J**2 + sigma0**2)

    lo, hi = min(rtt), max(rtt)
    bordes = [lo - ancho + ancho * k for k in range(int((hi - lo) / ancho) + 3)]
    xs = [lo + (hi - lo) * k / 300 for k in range(301)]
    curva = [n * ancho * math.exp(-0.5 * ((x - media) / sig_mod) ** 2) / (sig_mod * math.sqrt(2 * math.pi)) for x in xs]

    fig = plt.figure(figsize=(12, 5))
    fig.canvas.manager.set_window_title(f"Jitter {J} ms")
    plt.hist(rtt, bins=bordes, edgecolor="black", alpha=0.6, label=f"medido (n = {n}, tcpdump)")
    plt.plot(xs, curva, color="tab:green", linewidth=2, label=f"normal del modelo (σ = √(2·{J}² + {sigma0}²) = {sig_mod:.2f} ms)")
    plt.axvline(media, color="tab:red", label=f"media = {media:.2f} ms")
    plt.title(f"Distribución del RTT - netem 25 ms ± {J} ms por sentido (3 tandas juntas)")
    plt.xlabel("RTT (ms)"); plt.ylabel("cantidad de pings")
    plt.grid(True, alpha=0.3); plt.legend(); plt.tight_layout()
    plt.savefig(f"results/t1/jitter/j{J}/histograma.png", dpi=120)
    print(f"J = {J} | n = {n} | media = {media:.3f} | desvío = {desvio:.3f} (modelo {sig_mod:.3f}) | "
          f"asimetría = {asim:+.3f} | dentro de ±1σ: {dentro1:.1f} % | dentro de ±2σ: {dentro2:.1f} %")
plt.show()
