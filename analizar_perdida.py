import json, glob, math

DESC = 10        # intervalos de 0,1 s descartados al inicio (1 s)

def wilson(k, n, z=1.96):
    p = k / n; c = z*z/n
    centro = (p + c/2) / (1 + c); semi = z * math.sqrt(p*(1-p)/n + c/(4*n)) / (1 + c)
    return 100*(centro - semi), 100*(centro + semi)

for p in ["0", "0.1", "1", "5"]:
    K = N = K0 = N0 = 0
    for f in sorted(glob.glob(f"results/t1/perdida/p{p}/r*/iperf.json")):
        d = json.load(open(f)); rep = f.split("/")[-2]
        todo = [x["sum"] for x in d["intervals"]]
        K0 += sum(x["lost_packets"] for x in todo); N0 += sum(x["packets"] for x in todo)
        iv = todo[DESC:]
        perd = [x["lost_packets"] for x in iv]
        k, n = sum(perd), sum(x["packets"] for x in iv)
        K += k; N += n
        m = k / len(perd)
        var = sum((x - m) ** 2 for x in perd) / (len(perd) - 1)
        disp = var / m if m > 0 else float("nan")
        g = len(perd) - 1
        z = ((g * disp / (1 - float(p)/100)) - g) / math.sqrt(2 * g) if m > 0 else float("nan")
        print(f"p={p:>3} {rep} | perdidos {k:5d}/{n} = {100*k/n:.3f} % | var/media = {disp:.2f} (esperado {1-float(p)/100:.3f}) | z = {z:+.1f} | máx por intervalo = {max(perd)}")
    lo, hi = wilson(K, N)
    print(f"p={p:>3} TOTAL | {K}/{N} = {100*K/N:.4f} % | IC 95 % (Wilson): [{lo:.4f} ; {hi:.4f}] % | sin descartar: {100*K0/N0:.4f} %\n")
