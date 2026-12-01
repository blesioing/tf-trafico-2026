"""Mide el RTT de cada ACK en una captura hecha en el emisor (srv) y lo clasifica.

Uso: python3 -I acks.py archivo.pcap RTT_configurado_ms
"""
import sys, struct, statistics as st
from collections import Counter

f = open(sys.argv[1], "rb").read()
rtt_cfg = float(sys.argv[2])
magic = struct.unpack("<I", f[:4])[0]
nano = magic == 0xa1b23c4d
linktype = struct.unpack("<I", f[20:24])[0]
off = 24
paquetes = []
while off + 16 <= len(f):
    s, us, incl, orig = struct.unpack("<IIII", f[off:off + 16])
    off += 16
    p = f[off:off + incl]
    off += incl
    t = s + us / (1e9 if nano else 1e6)
    if linktype == 1:
        if struct.unpack("!H", p[12:14])[0] != 0x0800:
            continue
        ip = p[14:]
    elif linktype == 113:          # Linux cooked
        ip = p[16:]
    else:
        ip = p
    ihl = (ip[0] & 0x0F) * 4
    tot = struct.unpack("!H", ip[2:4])[0]
    if ip[9] != 6:
        continue
    src = ".".join(map(str, ip[12:16]))
    tcp = ip[ihl:]
    sp, dp, seq, ack = struct.unpack("!HHII", tcp[:12])
    doff = (tcp[12] >> 4) * 4
    flags = tcp[13]
    win = struct.unpack("!H", tcp[14:16])[0]
    plen = tot - ihl - doff
    paquetes.append((t, src, sp, dp, seq, ack, flags, win, plen))

# escala de ventana: de los SYN no lo leemos; usamos solo valores relativos
# iperf3 usa el puerto 5201 también para la conexión de control: quedarse con el flujo de datos más grande
from collections import defaultdict
vol = defaultdict(int)
for x in paquetes:
    if x[2] == 5201:
        vol[x[3]] += x[8]
puerto = max(vol, key=vol.get)
datos = [x for x in paquetes if x[2] == 5201 and x[3] == puerto and x[8] > 0]
acks = [x for x in paquetes if x[3] == 5201 and x[2] == puerto and x[8] == 0 and (x[6] & 0x10)]
print(f"{len(paquetes)} paquetes, {len(datos)} de datos, {len(acks)} ACK")

# primera transmisión de cada final de segmento
envio = {}
retx = 0
for t, *_r, seq, ack, fl, w, pl in [(x[0], x[1], x[2], x[3], x[4], x[5], x[6], x[7], x[8]) for x in datos]:
    fin = (seq + pl) & 0xFFFFFFFF
    if fin in envio:
        retx += 1
    else:
        envio[fin] = (t, pl)
print("retransmisiones en la captura:", retx)

finales = sorted(envio)
import bisect
muestras = []      # (t, rtt_ms, bytes confirmados)
kernel = []        # RTT como lo mide Linux: desde el envío del segmento MÁS VIEJO que confirma el ACK
ultimo = None
for t, src, sp, dp, seq, ack, fl, w, pl in acks:
    if ultimo is not None and ack != ultimo and ack in envio:
        muestras.append((t, (t - envio[ack][0]) * 1000, (ack - ultimo) & 0xFFFFFFFF))
        if ultimo is not None:
            i = bisect.bisect_right(finales, ultimo)
            if i < len(finales) and finales[i] <= ack:
                kernel.append((t - envio[finales[i]][0]) * 1000)
    ultimo = ack if ultimo is None or ((ack - ultimo) & 0xFFFFFFFF) < 2**31 else ultimo

r = [m[1] for m in muestras]
print(f"muestras de RTT: {len(r)}; mínimo {min(r):.2f}  mediana {st.median(r):.2f}  media {st.mean(r):.2f}  máx {max(r):.2f} ms")
exc = [x - rtt_cfg for x in r]
umbrales = (1, 5, 20)
for u in umbrales:
    print(f"  ACK con más de {u} ms de exceso sobre el RTT configurado: {sum(e > u for e in exc)} ({sum(e > u for e in exc)/len(exc)*100:.1f} %)")
# segmentos confirmados por ACK
seg = Counter(round(m[2] / 1448) for m in muestras)
print("segmentos confirmados por ACK:", dict(sorted(seg.items())))
grandes = [m for m in muestras if m[1] - rtt_cfg > 5]
print("de los ACK con >5 ms de exceso, segmentos que confirman:", dict(Counter(round(m[2] / 1448) for m in grandes)))
if grandes:
    print("exceso de esos ACK (ms): mediana %.1f, máx %.1f" % (st.median(m[1] - rtt_cfg for m in grandes), max(m[1] - rtt_cfg for m in grandes)))
normales = [m[1] - rtt_cfg for m in muestras if m[1] - rtt_cfg <= 5]
print("exceso medio de los ACK normales: %.2f ms; aporte de los lentos a la media: %.2f ms" %
      (st.mean(normales), (sum(exc) - sum(normales)) / len(exc)))
print("RTT medido como Linux (segmento más viejo confirmado): media %.2f ms, exceso %.2f ms" % (st.mean(kernel), st.mean(kernel) - rtt_cfg))
ke = [k - rtt_cfg for k in kernel]
for a, b in ((0, 1), (1, 5), (5, 20), (20, 100)):
    sel = [e for e in ke if a <= e < b]
    print(f"  Linux: exceso entre {a} y {b} ms: {len(sel)} ACK ({len(sel)/len(ke)*100:.1f} %), aporte a la media {sum(sel)/len(ke):.2f} ms")
