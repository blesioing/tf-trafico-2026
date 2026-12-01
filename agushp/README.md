# TF Tráfico 2026 — Red emulada, TCP y colas HTTP (máquina AgusHP)

Red de contenedores `cli – r_wan – r_bn – srv|api1` en una sola máquina Linux. El retardo y la capacidad se fijan con `tc`; la CPU del servicio, con cgroups v2. Este repositorio tiene lo que se midió en AgusHP:

- **Parte 1, T2 (ventana y BDP):** iperf3 con ventana fija y con ventana libre.
- **Parte 2, H1, H3 y H4:** caracterización del servicio FastAPI, M/G/1-PS y tándem CPU → enlace.

El resto de los experimentos (T1, T3, T4, H2, H5) se midió en la máquina del otro integrante y está en su repositorio.

## Entorno de medición

Todos los resultados se obtuvieron en este equipo. En otra máquina, sistema operativo o kernel los valores pueden cambiar.

| | |
|---|---|
| Equipo | HP Notebook, Intel Core i5-7200U (2 núcleos / 4 hilos, turbo 3,1 GHz), 7,7 GiB de RAM |
| Sistema | Debian 13 (trixie), kernel 6.12 (`CONFIG_HZ=250`) |
| Software | Docker 29.10.0, Docker Compose v5.8.0, Python 3.13.5 en el host; Python 3.12 en la imagen `tf-http` |
| Energía | Siempre enchufada; `intel_pstate`, governor, perfil y EPP en performance, turbo activado |
| Fechas | T2a: 24/11/2026 · T2b: 26/11/2026 · H1, H3, H4: 29/11/2026 |

## Estructura

```
compose.yaml          red de la Parte 1 (cli, r_wan, r_bn, srv)
compose.http.yaml     red de la Parte 2 (cli, r_wan, r_bn, api1)
agushp.env            núcleos de cada contenedor en AgusHP (Parte 2)
Dockerfile            imagen tf-net (iperf3, tc, tcpdump…)
Dockerfile.http       imagen tf-http (tf-net + Python, FastAPI, aiohttp)
requirements.txt              Python del host (análisis)
requirements-contenedor.txt   Python de la imagen tf-http
config/   init.sh (rutas, offloads)  arranque_api.sh (servicio)
app/      servicio.py (FastAPI)  generador.py (carga, lazo abierto y cerrado)
sim/      colas.py: simuladores de traza (Lindley, PS, tándem, tbf) y fórmulas
analisis_comun.py     IC t, medias por lotes, Clopper-Pearson, semillas, cpu.stat
maquina.py            especificaciones de la máquina para cada meta.json
parte1/   t2_corrida.sh  t2_serie.sh  t2_libre.sh  t2_serie_libre.sh
          analizar_t2.py  analizar_t2b.py  analizar_acks.py
parte2/   correr_http_ag.py  analizar_http_ag.py  validar_simuladores.py
results/  t2/{ventana,libre}  h1/  h3/  h4/  validacion/
pruebas_previas/   corridas de prueba y versiones que fallaron (ver su LEEME.md)
```

Todos los comandos se corren **desde la raíz del repositorio**.

## 1. Preparar el host (una sola vez)

```bash
# Buffers de socket (Parte 1): sin esto, iperf3 -w se recorta a ~208 KB.
echo -e "net.core.rmem_max = 4194304\nnet.core.wmem_max = 4194304" | sudo tee /etc/sysctl.d/99-tf.conf
sudo /usr/sbin/sysctl --system | grep -E "rmem_max|wmem_max"

# BBR (opcional), cargado en cada arranque
echo tcp_bbr | sudo tee /etc/modules-load.d/bbr.conf
sudo modprobe tcp_bbr

# Imágenes
docker build -t tf-net .
docker build -f Dockerfile.http -t tf-http .

# Python del host
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt

# Núcleos: CPU 0 y 2 = núcleo 0, CPU 1 y 3 = núcleo 1 (columna CORE). Si no, editar agushp.env
lscpu -e
```

En Debian, `sysctl` está en `/usr/sbin`.

## 2. Antes de cada sesión

```bash
powerprofilesctl set performance
echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor
free -h                                # "disponible" > 3 GiB: cerrar el navegador
```

Siempre enchufada. Las dos redes usan las mismas subredes y los mismos nombres: hay que bajar una antes de levantar la otra.

## 3. Parte 1 — T2

```bash
docker compose -f compose.http.yaml down 2>/dev/null
docker compose up -d
docker exec cli ping -c 2 198.18.3.10 | grep ttl         # ttl=62
```

**T2a, ventana fija.** W ∈ {32 … 1024} KiB × RTT ∈ {10, 20, 50, 100, 200} ms × {Reno, Cubic} × 3 repeticiones = 180 corridas; C = 100 Mbit/s, buffer del tbf de 4 MB, `iperf3 -R -w W -t 20 -O 3 -i 0.5`. Tarda ≈1 h 50 min.

```bash
./parte1/t2_serie.sh lista
systemd-inhibit --what=sleep:idle ./parte1/t2_serie.sh | tee results/t2/ventana/serie.log
python3 parte1/analizar_t2.py results/t2/ventana
```

**T2b, ventana libre con B = BDP.** {Reno, Cubic, BBR} × RTT ∈ {10, 20, 50, 100} ms × 3 repeticiones = 36 corridas; `-t` de 60 s (10 y 20 ms), 120 s (50 ms) o 300 s (100 ms). Tarda ≈1 h 30 min y ocupa ≈6 GB con las capturas.

```bash
./parte1/t2_serie_libre.sh lista
systemd-inhibit --what=sleep:idle ./parte1/t2_serie_libre.sh | tee results/t2/libre/serie.log
python3 parte1/analizar_t2b.py results/t2/libre
```

Una corrida suelta: `./parte1/t2_corrida.sh reno 64K 50 1 results/t2/prueba` o `./parte1/t2_libre.sh reno 50 1 60 results/t2/prueba_libre`. Los RTT de los ACK de una captura: `python3 -I parte1/analizar_acks.py archivo.pcap RTT_ms`.

## 4. Parte 2 — H1, H3 y H4

```bash
docker compose -f compose.yaml down
docker compose --env-file agushp.env -f compose.http.yaml up -d
docker exec cli python3 -c "import urllib.request;print(urllib.request.urlopen('http://198.18.3.10:8000/salud').read())"
python3 parte2/validar_simuladores.py        # simuladores contra fórmulas: "todos pasan"
```

| Exp. | Diseño | Corridas | Duración |
|---|---|---|---|
| H1 base | Lazo cerrado, modo {FIFO, PS} × D ∈ {0, 1, 2, 5, 10, 20} ms × 3 rep., ≥ 15 s de ventana | 36 | ≈40 min (H1 entero) |
| H1 cupo | FIFO, cupo {50, 25} % × D ∈ {1, 2, 5, 10, 20} ms × 3 rep., período 10 ms | 30 | |
| H3 | PS, E[D] = 20 ms, ρ ∈ {0,5; 0,7; 0,9} × {det, exp, H₂ c² = 4} × 2 rep., 120 s + 10 s | 18 | ≈40 min |
| H4 | FIFO, D ~ Exp(20 ms), R ~ Exp, tbf 25 Mbit/s (burst 15 140 B, 5 MB de buffer), ρ_cpu × ρ_red ∈ {0,5; 0,7}² × 2 rep. | 8 | ≈20 min |

H1 va primero: su análisis escribe `results/h1/analisis/parametros.json` (s0, b y c0), que usan H3 y H4.

```bash
R="systemd-inhibit --what=sleep:idle taskset -c 0,2"
python3 parte2/correr_http_ag.py h1 prueba                 # una corrida corta, para probar la cadena
$R python3 parte2/correr_http_ag.py h1 | tee -a results/h1/serie.log
taskset -c 0 python3 parte2/analizar_http_ag.py h1

$R sh -c 'python3 parte2/correr_http_ag.py h3 | tee -a results/h3/serie.log; python3 parte2/correr_http_ag.py h4 | tee -a results/h4/serie.log'
taskset -c 0 python3 parte2/analizar_http_ag.py h3 --ver   # --ver abre los gráficos interactivos
taskset -c 0 python3 parte2/analizar_http_ag.py h4 --ver
```

`python3 parte2/correr_http_ag.py h3 lista` muestra el orden (aleatorio, reproducible) y cuáles ya están hechas. Si una serie se corta, se vuelve a lanzar el mismo comando: saltea las corridas con `meta.json`. Una corrida que falla deja `error.txt` y la serie sigue.

**Núcleos (agushp.env).** Núcleo 0 (CPU 0 y 2): host, routers y generador. CPU 1: api1, con `cpu_period` de 10 ms. CPU 3 (hermana de api1): libre. Antes de cada corrida el runner mide 2 s la ocupación de las CPU 1 y 3 y espera si pasa del 5 %.

## 5. Qué se guarda en cada corrida

**T2** (`results/t2/<serie>/<algo>_…_r<rep>.*`): `.json` de iperf3 (`-J --get-server-output`), `.tc_antes.txt` / `.tc_despues.txt`, `.ping.txt`, `.pcap` (solo cabeceras), `.cpu.txt` y, en T2b, `.cola.txt` (backlog del tbf cada ≈100 ms). Cada serie guarda `orden.txt` y `serie.log`.

**H1, H3, H4** (`results/<exp>/<serie>/<corrida>/`): `meta.json` (parámetros, semilla, máquina, límites de CPU, ocupación previa, chequeos), `pedidos.csv` (una fila por pedido: instantes programado, de envío, de respuesta, cabeceras del servicio), `pedidos_gen.json` (atraso de los envíos, ventana medida), `cpu_muestras.csv` (`cpu.stat` de cada contenedor cada 0,1 s), `tc_antes.txt` / `tc_despues.txt` y, en H4, `cola.txt`.

El análisis queda en `results/<exp>/analisis/`: `resumen.md`, `corridas.csv` y los gráficos.

## 6. Reproducibilidad

- Semillas de la Parte 2: `zlib.crc32` del nombre de la corrida (no `hash()`, que cambia entre ejecuciones). El orden de las series: `random.Random(crc32("orden-<exp>"))`.
- T2b: `random.Random(2026).shuffle`. T2a: `shuf --random-source=<(yes 2026)`, que depende de la versión de coreutils; el orden usado está en `results/t2/ventana/orden.txt`.

## 7. Problemas conocidos

- **`Pool overlaps with other one on this address space`:** la otra red (o un laboratorio viejo) usa las subredes 198.18.x.x. Bajarla con `docker compose … down`.
- **`net.core.rmem_max … permission denied`:** ese sysctl es global; va en el host (sección 1), no en el compose.
- **Archivos de root en `results/h*/`:** los escribe el generador desde el contenedor. Para borrarlos hace falta `sudo`.
- **`lscpu` en español:** `maquina.py` lo corre con `LC_ALL=C` para leer el modelo de CPU.
- **Pegar bloques largos en la terminal:** se pueden cortar; mejor crear los archivos con un editor.
