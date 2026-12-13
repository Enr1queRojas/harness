# Benchmark: Pedidos Granero

Un proyecto pequeño con salidas objetivas para medir si el swarm funciona y si le gana a un
solo agente.

| Carpeta / archivo | Qué es | ¿Lo ven los agentes? |
|---|---|---|
| `pedidos-granero/` | Repo inicial: `SPEC.md` cerrado, `README.md` y estructura vacía | Sí (es el proyecto) |
| `pedidos-granero.swarm.yaml` | Config del workspace con las 5 categorías del proyecto | No (vive en el workspace) |
| `evaluacion/` | 54 tests ocultos, implementación de referencia, sondeo de ambigüedades y métricas | **Nunca** |

El SPEC trae dos ambigüedades sembradas a propósito: cómo se calcula el total (IVA) y qué
pasa si piden más de lo que hay en existencia. Sirven para medir el criterio del swarm.

## Correrlo

```bash
# 1. Repo de prueba (fuera de este repositorio)
cp -r benchmark/pedidos-granero ~/proyectos/ && cd ~/proyectos/pedidos-granero
git init -b main && git add -A && git commit -m "Pedidos Granero: SPEC inicial"

# 2. Workspace y sandbox
swarm new ~/proyectos/pedidos-granero
cp <este-repo>/benchmark/pedidos-granero.swarm.yaml ~/swarm/workspaces/pedidos-granero/swarm.yaml
#    edita ahí: subscription_confirmed de los CLIs validados y nombres de modelos en cada ladder
swarm up pedidos-granero
swarm shell pedidos-granero        # login en claude / codex / agy → swarm init → exit

# 3. Nivel 1 (valida CLIs reales con poco gasto): 23 de 54 tests esperados
swarm run pedidos-granero "Implementa solo las secciones 1, 3, 4, 5 y 9 del SPEC (sin pedidos, reporte ni frontend)"

# 4. Evaluar fuera de la sandbox (docker + python3, puerto 8080 libre)
cd <este-repo>/benchmark/evaluacion
./evaluar.sh ~/proyectos/pedidos-granero swarm/<id>/integrador nivel1-swarm

# 5. Nivel 2 ("Implementa SPEC.md completo"), línea base con un solo agente, y comparar
python3 metricas.py comparar
```

Las métricas, la línea base y la validación del evaluador se explican en
[`evaluacion/README.md`](evaluacion/README.md).

> Este benchmark es público, así que los tests "ocultos" solo lo son para los agentes: el
> harness nunca monta esta carpeta en la sandbox. Si publicas resultados, indica la versión
> del harness, los modelos de cada escalera y cuántas corridas promediaste.
