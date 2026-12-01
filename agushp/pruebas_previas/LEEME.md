# Pruebas previas y versiones que fallaron

Corridas cortas y archivos que no forman parte de las series, pero que se usaron para probar la cadena de medición antes de lanzarlas. Se guardan porque muestran qué falló y qué se corrigió. Ningún análisis lee esta carpeta.

## Parte 2 (29/11/2026)

| Carpeta | Qué se probó | Qué mostró | Qué se cambió |
|---|---|---|---|
| `h1_prueba/` | H1 corta: modo PS, D = 0, 200 pedidos + 200 de calentamiento | (1) En la primera versión el modelo de CPU salía `null` (`lscpu` en español escribe "Nombre del modelo") y un chequeo salía como texto `"True"`. (2) Los 200 pedidos con D = 0 duran 0,15 s, menos que el intervalo de muestreo de `cpu.stat` (0,25 s): la CPU del cgroup quedaba mal resuelta. (3) La primera vez que se copiaron las correcciones a la máquina llegó la versión vieja de los archivos: la prueba repetida dio los mismos errores y hubo que copiarlas de nuevo. | `maquina.py` corre `lscpu` con `LC_ALL=C`; las corridas de H1 miden al menos ~15 s; `cpu.stat` se muestrea cada 0,1 s. |
| `h3_prueba/` | H3 corta: PS, exp, ρ = 0,9, 20 s | El chequeo de carga esperó 10 s porque el servicio de la corrida anterior seguía ocupando la CPU 1 (21,7 %). Atraso p99 de los envíos: 1,12 ms. | Nada: el chequeo funcionó como se esperaba. |
| `h4_prueba/` | H4 corta: ρ_cpu = ρ_red = 0,7, 20 s | ρ_cpu dio 0,755 y no 0,70 porque en 20 s la D media sorteada fue 22,4 ms (azar de una corrida corta). ρ por los dos caminos coincidió (0,755 / 0,757 y 0,665 / 0,662): mandar R bytes casi no cuesta CPU y las 200 B de cabeceras HTTP supuestas estaban bien. El enlace ya tardaba menos que M/M/1 (T2 53 ms contra 60 ms). | Ese último dato llevó a modelar el balde del tbf (`enlace_tbf` en `sim/colas.py`). |

En `h1_prueba/` queda solo la última repetición de la prueba: cada repetición sobrescribió la carpeta anterior, porque tenía el mismo nombre.

## Parte 1

| Carpeta / archivo | Qué es |
|---|---|
| `t2_prueba/`, `t2_prueba2/` | Corridas sueltas de T2a con `t2_corrida.sh` antes de lanzar la serie. *(Completar: qué se probó y qué salió.)* |
| `t2_prueba_libre/` | Corrida suelta de T2b con `t2_libre.sh` antes de lanzar la serie. *(Completar.)* |
| `compose.yaml.roto` | Versión del compose que no funcionaba: a `cli` le faltaban el comando de arranque y su red con IP fija, `r_wan` tenía mal la sangría y faltaban los `sysctls` de `tcp_rmem`/`tcp_wmem` que dejan crecer la ventana a 16 MB. |

Varios archivos de las carpetas de la Parte 2 son de root, porque los escribió el generador desde el contenedor `cli`.
