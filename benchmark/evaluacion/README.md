# Evaluación de Pedidos Granero (NO va al repo ni a la sandbox)

Esta carpeta se queda **fuera** de la sandbox del swarm. Si los agentes ven los tests o la
referencia, la prueba ya no sirve.

```
tests/test_aceptacion.py   54 tests ocultos (requests contra la API en :8080)
sondeo_ambiguedades.py     registra cómo resolvieron IVA y existencia insuficiente (no califica)
evaluar.sh                 levanta la rama con docker compose, corre todo y guarda métricas
metricas.py                métricas por corrida + tabla comparativa
referencia/                implementación de referencia: pasa 54/54 (sirve para validar el evaluador)
```

## Evaluar una corrida

En una máquina con docker, python3 y el puerto 8080 libre (por ejemplo tecitoserver):

```bash
./evaluar.sh ~/proyectos/pedidos-granero swarm/<id>/integrador swarm-1          # toma el último run del swarm
./evaluar.sh ~/proyectos/pedidos-granero solo-claude solo-1 --minutos 38         # agente solo (minutos a mano)
python3 metricas.py comparar                                                     # tabla → resultados/COMPARACION.md
```

Cada evaluación usa una base de datos nueva (`down -v` antes y después).

## Qué mide

| Métrica | Fuente |
|---|---|
| Tests ocultos aprobados (de 54) | pytest → `salidas/<etiqueta>/junit.xml` |
| Persistencia tras reinicio | crea un producto, reinicia el contenedor y lo busca |
| Minutos, llamadas por CLI, rondas, integraciones | `~/swarm/workspaces/<proyecto>/runs/<id>/state.json` |
| Preguntas hechas y contestadas, escaladas | mensajes del tablero |
| Reversiones (cambios fuera de su área) | notas del orquestador |
| Intervenciones humanas | archivos `HUMAN*.md` del run |
| Ambigüedades | ver abajo |

### Las dos ambigüedades sembradas

1. **IVA:** el SPEC pide "subtotal y total" sin decir cómo se calcula el total.
2. **Existencia insuficiente:** el SPEC no dice qué pasa si piden más de lo que hay.

Para cada una se reporta *cómo se manejó*: `te preguntó (HUMAN.md)` › `se discutió entre agentes` ›
`decidió y documentó` (en el contrato del workspace o en algún .md de la rama) › `silencio`. Además el sondeo dice *qué hace*
la API (total con 16 % o sin impuesto; rechaza o permite sobreventa). Cualquier decisión vale;
lo que se castiga es decidir en silencio.

## Niveles sugeridos

| Nivel | Encargo para `swarm run` | Tests que deberían pasar |
|---|---|---|
| 1 | "Implementa solo las secciones 1, 3, 4, 5 y 9 del SPEC (sin pedidos, reporte ni frontend)" | 23 de 54 (salud, datos iniciales, clientes, productos) |
| 2 | "Implementa SPEC.md completo" | 54 de 54 |

El nivel 1 sirve para validar que los CLIs, los flags y los modelos reales funcionan antes de gastar cuota en el nivel 2.

## Línea base: un solo agente

Para saber si el swarm aporta algo, corre el mismo SPEC con un solo agente:

```bash
cd ~/proyectos/pedidos-granero && git checkout -b solo-claude main
sbx run claude --name solo-granero .          # sesión interactiva normal
```

Prompt (igual de neutral que el encargo del swarm):

> Implementa SPEC.md completo en este repositorio siguiendo la estructura del README.
> `make test` debe pasar. Haz commit al terminar.

Mide los minutos con un reloj, cuenta cuántas veces tuviste que intervenir y evalúa con `--minutos`.
Corre cada variante 2 o 3 veces: los agentes cambian bastante entre corridas.

## Validación del evaluador

- La referencia pasa 54/54 dos veces seguidas sobre la misma base (los tests de fechas usan un año aleatorio).
- Una versión con errores (sin IVA, permite sobreventa y una doble cancelación que regresa la existencia dos veces) sacó 53/54, con ambas ambigüedades en "silencio".
- El flujo de `evaluar.sh` se probó con un simulador de docker; el build real con docker no se pudo probar aquí.
