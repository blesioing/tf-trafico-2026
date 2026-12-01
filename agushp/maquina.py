"""specs_maquina(): especificaciones de la máquina para el meta.json de cada corrida.

Tarea común de los dos integrantes. Todo se lee de /proc, /sys y comandos que no
piden sudo; lo que no esté disponible queda en None.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path


def _leer(p):
    try:
        return Path(p).read_text().strip()
    except OSError:
        return None


def _cmd(*args):
    if not shutil.which(args[0]):
        return None
    try:
        # LC_ALL=C: con el sistema en español, lscpu dice "Nombre del modelo" y no "Model name"
        return subprocess.run(args, capture_output=True, text=True, timeout=10,
                              env=dict(os.environ, LC_ALL="C")).stdout.strip()
    except Exception:
        return None


def mapa_nucleos():
    """{cpu lógica: núcleo físico} según `lscpu -p=CPU,CORE,SOCKET,CACHE`."""
    out = _cmd("lscpu", "-p=CPU,CORE,SOCKET,CACHE") or ""
    m = {}
    for linea in out.splitlines():
        if linea.startswith("#") or not linea:
            continue
        cpu, core, sock, cache = (linea.split(",") + ["", "", ""])[:4]
        m[int(cpu)] = {"core": int(core), "socket": int(sock), "cache": cache}
    return m


def specs_maquina() -> dict:
    lscpu = {}
    for linea in (_cmd("lscpu") or "").splitlines():
        if ":" in linea:
            k, v = linea.split(":", 1)
            lscpu[k.strip()] = v.strip()
    cpus = sorted(int(p.name[3:]) for p in Path("/sys/devices/system/cpu").glob("cpu[0-9]*"))
    gov = {c: _leer(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_governor") for c in cpus}
    epp = {c: _leer(f"/sys/devices/system/cpu/cpu{c}/cpufreq/energy_performance_preference") for c in cpus}
    freq = {c: _leer(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_cur_freq") for c in cpus}
    no_turbo = _leer("/sys/devices/system/cpu/intel_pstate/no_turbo")       # Intel
    boost = _leer("/sys/devices/system/cpu/cpufreq/boost")                   # AMD / acpi-cpufreq
    if no_turbo is not None:
        boost_on = no_turbo == "0"
    elif boost is not None:
        boost_on = boost == "1"
    else:
        boost_on = None
    ac = None
    for p in Path("/sys/class/power_supply").glob("*"):
        if _leer(p / "type") == "Mains":
            ac = _leer(p / "online") == "1"
    bat = {p.name: _leer(p / "capacity") for p in Path("/sys/class/power_supply").glob("BAT*")}
    mem = {}
    for linea in (_leer("/proc/meminfo") or "").splitlines():
        k, v = linea.split(":", 1)
        if k in ("MemTotal", "MemAvailable"):
            mem[k] = int(v.split()[0]) // 1024
    nucleos = mapa_nucleos()
    return {
        "host": platform.node(),
        "cpu": lscpu.get("Model name"),
        "nucleos_fisicos": len({(v["socket"], v["core"]) for v in nucleos.values()}) or None,
        "hilos_por_nucleo": int(lscpu["Thread(s) per core"]) if "Thread(s) per core" in lscpu else None,
        "cpus_logicas": len(cpus),
        "mapa_cpu_nucleo": {str(k): v["core"] for k, v in nucleos.items()},
        "driver_frecuencia": _leer("/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver"),
        "governor": gov, "epp": epp, "freq_khz": freq,
        "boost": boost_on,
        "perfil_energia": _cmd("powerprofilesctl", "get"),
        "enchufada": ac, "bateria_pct": bat,
        "kernel": platform.release(),
        "so": (_cmd("lsb_release", "-ds") or _leer("/etc/debian_version")),
        "ram_mib": mem,
        "docker": _cmd("docker", "version", "-f", "{{.Server.Version}}"),
        "compose": _cmd("docker", "compose", "version", "--short"),
        "python": platform.python_version(),
        "loadavg": os.getloadavg(),
    }


def limites_contenedor(nombre: str) -> dict:
    """cpuset, período y cupo de CFS de un contenedor según Docker."""
    f = "{{.HostConfig.CpusetCpus}}|{{.HostConfig.CpuPeriod}}|{{.HostConfig.CpuQuota}}|{{.Config.Image}}"
    out = _cmd("docker", "inspect", "-f", f, nombre)
    if not out:
        return {}
    cs, per, q, img = out.split("|")
    return {"cpuset": cs, "cpu_period": int(per or 0), "cpu_quota": int(q or 0), "imagen": img}


if __name__ == "__main__":
    import json
    print(json.dumps(specs_maquina(), indent=1, ensure_ascii=False))
