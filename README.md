# Escalada

**Swarm de agentes de código multi-proveedor (Claude Code, Codex y Antigravity) que trabaja
de forma autónoma dentro de Docker Sandboxes, con escaleras de modelos, coordinación por
contrato y un quality gate antes de entregar.**

Le das un encargo con un solo comando. Un arquitecto define el contrato y el plan, los
especialistas trabajan en paralelo en ramas separadas y se preguntan entre ellos. Después un
integrador junta todo y corre tus tests, y un revisor aprueba o pide cambios. Si todo pasa,
te deja una rama lista para revisar y mergear; si no, un reporte de qué falló.

```bash
swarm run mi-proyecto "agregar módulo de facturación con su API y su vista"
```

> **Estado: prototipo para revisión por pares.** El orquestador tiene 31 pruebas de
> integración offline con CLIs simulados, que corren en CI. **Todavía no se ha validado de punta
> a punta con los CLIs reales** ni con suscripciones reales. Ver [Limitaciones](#limitaciones-conocidas).

---

## Contenido

- [Por qué existe](#por-qué-existe)
- [Cómo funciona](#cómo-funciona)
- [Arquitectura](#arquitectura)
- [Autonomía: cuándo se detiene y cuándo no](#autonomía-cuándo-se-detiene-y-cuándo-no)
- [Modelo de seguridad](#modelo-de-seguridad)
- [Requisitos](#requisitos)
- [Instalación](#instalación)
- [Uso](#uso)
- [Configuración](#configuración)
- [Estructura del repositorio](#estructura-del-repositorio)
- [Pruebas](#pruebas)
- [Benchmark](#benchmark)
- [Guía para revisores](#guía-para-revisores)
- [Suscripciones y términos de uso](#suscripciones-y-términos-de-uso)
- [Limitaciones conocidas](#limitaciones-conocidas)
- [Hoja de ruta](#hoja-de-ruta)
- [Contribuir](#contribuir)
- [Licencia](#licencia)

---

## Por qué existe

Los agentes de código ya resuelven tareas acotadas, pero con proyectos de varias partes
aparecen problemas conocidos:

- **Se pisan:** dos agentes en el mismo repo editan los mismos archivos o inventan interfaces incompatibles.
- **Se atoran:** un agente sin quien le conteste se detiene, y uno que no puede correr tests entrega código roto.
- **Agotan una sola cuota:** todo el trabajo cae en un solo proveedor y su límite semanal.
- **Son riesgosos con permisos amplios:** darle `--dangerously-skip-permissions` a un agente en tu máquina es apostar.

Escalada ataca cada uno así:

| Problema | Solución |
|---|---|
| Se pisan | Cada carpeta tiene un rol dueño, y hay un contrato escrito **antes** de programar. Cada agente trabaja en su propio worktree y su propia rama |
| Se atoran | Tablero de mensajes entre agentes, escalamiento al arquitecto y modo autónomo que decide y documenta |
| Una sola cuota | Escalera de modelos por rol que cruza proveedores (Claude, Codex, Antigravity) y espera cuando se agota |
| Riesgo | Todo corre en una microVM de Docker Sandbox. Además, el orquestador revierte cambios fuera de área y valida integridad |

## Cómo funciona

```mermaid
flowchart TD
    A["swarm run (encargo)"] --> P["Plan<br/>arquitecto: contrato, tareas y dependencias"]
    P --> W["Trabajo<br/>especialistas en paralelo, un worktree cada uno"]
    W -->|preguntas y respuestas| W
    W --> I["Integración<br/>merge de ramas y test_command"]
    I -->|tests en rojo| F["Integrador corrige<br/>o manda el error al dueño"]
    F --> W
    I -->|tests en verde| R["Revisión<br/>revisor fresco sobre el mismo commit"]
    R -->|CHANGES| F
    R -->|APPROVE| G{"Quality gate"}
    G -->|ok| D["REPORT.md y rama lista para merge"]
    G -->|falla tras el empujón final| X["FALLO.md, sin entregar"]
```

1. **Plan.** El arquitecto lee el repo y escribe el contrato (interfaces, endpoints, tipos, puertos) y un plan JSON con las tareas, el rol de cada una y sus dependencias. El plan se valida: los roles deben existir y no puede haber ciclos.
2. **Trabajo.** Cada especialista trabaja en su worktree y su rama, solo dentro de sus carpetas (`owns`). Se comunica escribiendo en su `outbox`; el orquestador entrega cada mensaje en el `INBOX` del destinatario y vuelve a llamar a quien tenga preguntas pendientes o no haya terminado.
3. **Integración.** Se juntan las ramas y se corre tu `test_command`. Si un merge choca, lo resuelve el integrador. Si los tests fallan, el integrador arregla el código de unión o manda el error exacto al dueño del archivo.
4. **Revisión.** Un revisor revisa el diff exacto del commit que pasó los tests. Si pide cambios, se corrige y se vuelve a integrar.
5. **Quality gate.** Solo se entrega si los tests pasaron y el revisor aprobó **el mismo commit**, todas las ramas quedaron incorporadas, no quedan preguntas abiertas y no se tocaron archivos protegidos.

### Escalera de modelos

Cada rol tiene una escalera de peldaños `proveedor:modelo`. Por ejemplo:

```yaml
backend:  ladder: ["codex:default", "claude:sonnet", "agy:default"]
frontend: ladder: ["agy:default", "codex:default", "claude:sonnet"]
```

Se sube un peldaño cuando el rol falla, cuando su proveedor se queda sin cuota o en el
**empujón final**: si los tests o la revisión no pasan tras todas las rondas, todos los roles
pasan al modelo más alto de su escalera para un último intento. Repartir los roles entre
proveedores evita agotar una sola suscripción.

### Comunicación entre agentes

Nadie contesta en vivo. Cada agente recibe en su prompt su INBOX, el estado de los demás y el
contrato vigente, y al terminar su turno escribe dos archivos:

```jsonc
// outbox.jsonl: una línea por mensaje
{"to": "backend", "type": "question", "text": "¿/facturas devuelve paginado?"}
{"to": "frontend", "type": "answer", "re": "m12", "text": "Sí: ?page=&size="}
{"to": "arquitecto", "type": "contract_change", "text": "Falta el campo rfc en Cliente"}
```

```json
// status.json: se sobrescribe cada turno
{"state": "done", "summary": "Endpoints de facturas con tests", "waiting_on": []}
```

Algunas reglas evitan que el tablero se atore o gaste de más:

- Una pregunta sin respuesta en N rondas pasa al arquitecto.
- Una pregunta dirigida a `all` también la recibe el arquitecto, porque nadie más la cerraría.
- Las notas a `all` solo despiertan a todos si vienen del arquitecto, del orquestador o del humano.
- Un rol que depende de otro puede entrar a contestarle aunque ese otro no haya terminado.

## Arquitectura

### Tres lugares separados

```text
~/swarm/harness/                  HARNESS — se instala una vez, se reutiliza en todas las sandboxes
  swarm.py  prompts/  defaults/swarm.yaml  bootstrap.sh  selftests/   (montado SOLO LECTURA)

~/swarm/workspaces/<proyecto>/    WORKSPACE — todo lo que el swarm genera para un proyecto
  swarm.yaml   memory.md   runtime/state.sqlite3
  runs/<id>/
    board/<rol>/                  outbox, status, HUMAN.md (comunicación)
    board/arquitecto/contract/    contrato (nunca entra al repo)
    wt/<rol>/                     worktree de git de cada agente
    logs/  plan.json  REVIEW.md  REPORT.md | FALLO.md

~/proyectos/<proyecto>/           PROYECTO — tu repo, solo código
  (el swarm no crea archivos aquí; solo agrega ramas swarm/<id>/<rol>)
```

```mermaid
flowchart LR
    subgraph Host["Host Ubuntu: tmux, flock, systemd"]
        CLI["swarm (host/swarm)"]
        H[("harness")]
        WS[("workspace")]
        PR[("repo")]
    end
    subgraph SBX["Docker Sandbox por proyecto: microVM"]
        O["Orquestador<br/>swarm.py y SQLite"]
        A1["Claude Code"]
        A2["Codex CLI"]
        A3["Antigravity CLI"]
        D["Docker propio<br/>test_command"]
    end
    CLI -->|sbx exec| O
    H -.->|solo lectura| O
    WS -.->|lectura y escritura| O
    PR -.->|solo ramas swarm/*| O
    O --> A1
    O --> A2
    O --> A3
    O --> D
```

- **El repo nunca recibe** `.swarm/`, cambios a `.gitignore`, el contrato ni notas de coordinación. La rama entregada contiene solo código. Hay un test que lo verifica (`test_project_stays_clean`).
- **El harness se comparte** en solo lectura: lo actualizas una vez y todas las sandboxes usan la versión nueva en su siguiente encargo.
- **El estado vive en SQLite** de forma transaccional. `state.json` es solo un espejo legible y nunca se usa para retomar.

### Componentes

| Archivo | Responsabilidad |
|---|---|
| `harness/swarm.py` | Orquestador: fases, tablero, escaleras, integración, quality gate, esperas y retoma. Python 3.9+ con PyYAML, sin otras dependencias |
| `harness/prompts/*.md` | Protocolo común y prompts por tipo de rol. Se pueden reemplazar por proyecto con `prompts.dir` |
| `harness/defaults/swarm.yaml` | Plantilla comentada de toda la configuración |
| `harness/bootstrap.sh` | Instala Claude Code, Codex CLI, Antigravity CLI, tmux y python3-yaml en la imagen base |
| `host/swarm` | CLI del host: registro de proyectos, sandboxes, fila entre proyectos, cuota compartida y servicio de arranque |

## Autonomía: cuándo se detiene y cuándo no

Con `project.autonomia: alta` (por defecto), el objetivo es que el encargo llegue al final sin intervención.

| Situación | Modo `alta` | Modo `normal` |
|---|---|---|
| Ningún proveedor de la escalera tiene cuota | Espera a que expire el primer bloqueo (hasta `quota.wait_max_h`) | Pausa |
| Falta RAM o disco | Reintenta durante `waits.resource_max_min` | Pausa |
| Otro proyecto corriendo en el host | Hace fila | Sale |
| Se agotan las rondas o hay bloqueo por dependencias | El arquitecto decide, documenta y se integra lo que haya | Pausa |
| Conflicto de merge al integrar | Lo resuelve el integrador; el orquestador verifica que no queden marcadores | Pausa |
| Un agente se sale de su área o no entrega STATUS | Se revierte el turno y se reintenta un peldaño más arriba; pausa tras `max_strikes` | Igual |
| Tests en rojo o revisor inconforme tras todas las rondas | Empujón final con modelos top; si no, termina con `FALLO.md` (salida 3) | Pausa |
| Un agente quiere preguntarte algo | Decide y documenta; `HUMAN.md` solo para lo irreversible | Pausa con `HUMAN.md` |
| Se reinicia el servidor | `swarm autostart` retoma las pausas recuperables | Manual |

**Paradas que se conservan siempre:**

- Presupuesto de llamadas agotado.
- Problemas de integridad: cambió el orquestador o su configuración, aparecieron commits desconocidos, un agente cambió de rama o los tests modificaron archivos.
- Decisiones humanas irreversibles.
- Quality gate no satisfecho.

Cada pausa queda etiquetada (`pause_kind`) para saber si se puede retomar sola.

## Modelo de seguridad

**Qué protege:**

- **Frontera principal: la microVM de Docker Sandbox.** Los agentes no ven tu sistema, tus llaves SSH ni tus otros proyectos; solo el repo, su workspace y el harness en solo lectura.
- **Sin bypass global de permisos.** Claude corre con `acceptEdits` y una lista explícita de comandos permitidos. Codex corre con `workspace-write`. Cada CLI solo puede escribir en su worktree y su carpeta de intercambio.
- **Propiedad de carpetas.** Cada turno se valida contra `owns` y `security.protected_*`, incluidas las rutas de origen y destino de los renombres. Lo que no corresponde se revierte.
- **Integridad.** Se calcula un hash del orquestador, los prompts y la configuración al inicio de cada encargo. Si cambia a mitad, el encargo se pausa.
- **Sin cobros accidentales por API.** Las variables con llaves de API y las que redirigen proveedores nunca llegan a los agentes.
- **Presupuesto duro.** Cada llamada se reserva en SQLite antes de lanzarse, y solo tú puedes ampliar el límite.
- **No se entrega código roto.** El quality gate exige tests en verde y aprobación sobre el mismo SHA. Con `push: true`, solo se hace push de lo que pasó el gate.

**Qué no protege (conocido):**

- Dentro de la sandbox todos los agentes son el mismo usuario Linux. Los permisos de cada CLI y las validaciones del orquestador reducen errores, pero no son una frontera fuerte entre agentes.
- `test_command` es código de tu proyecto y se ejecuta tal cual.
- No hay límite de CPU o RAM por agente, solo por sandbox.
- La red de la sandbox se controla con las políticas de `sbx`, no desde este proyecto.

## Requisitos

- Ubuntu Server 24.04 LTS (o similar) con **KVM** (`ls -l /dev/kvm`). En una VM sin virtualización anidada, `sbx` no arranca.
- [Docker Sandboxes (`sbx`)](https://docs.docker.com/ai/sandboxes/) instalado y con sesión iniciada.
- Git, tmux, util-linux (`flock`), Python 3.9+ y PyYAML (`python3-yaml`) en el host.
- Suscripciones personales a uno o más proveedores: Claude Pro/Max, ChatGPT (Codex) o Google AI Pro/Ultra (Antigravity).

## Instalación

```bash
git clone https://github.com/<usuario>/escalada.git && cd escalada
sudo apt update && sudo apt install -y git tmux python3 python3-yaml util-linux
mkdir -p ~/swarm ~/bin
cp -r harness ~/swarm/harness
install -m 755 host/swarm ~/bin/swarm          # agrega ~/bin a tu PATH
```

Imagen base de las sandboxes, una sola vez. El harness **no** se hornea en la imagen: se monta.

```bash
mkdir -p /tmp/swarm-setup
sbx create --name swarm-setup --cpus 2 --memory 3g --skills off --static-mcp none \
  shell /tmp/swarm-setup ~/swarm/harness:ro
sbx exec -it swarm-setup bash ~/swarm/harness/bootstrap.sh
# No inicies sesión en ningún CLI antes de guardar la plantilla (para no hornear credenciales).
sbx template save swarm-setup swarm-base:2
sbx stop swarm-setup
```

## Uso

```bash
swarm new ~/proyectos/hcvrp                 # crea ~/swarm/workspaces/hcvrp/swarm.yaml
nano ~/swarm/workspaces/hcvrp/swarm.yaml    # roles, owns, ladder, test_command, CLIs confirmados
swarm up hcvrp                              # crea la sandbox con los recursos del yaml
swarm shell hcvrp                           # dentro: claude (/login), codex login, agy → swarm init → exit

swarm run hcvrp "agregar módulo de facturación"   # corre en tmux; Ctrl-b d para salir sin detenerlo
swarm attach hcvrp                          # volver a verlo
swarm status hcvrp
swarm resume hcvrp [RUN_ID] [--extra-calls N | --retry-integration | --reset-quota]
swarm cleanup hcvrp [RUN_ID]                # borra worktrees, logs y ramas por rol; deja la rama entregada
swarm ls | swarm stop hcvrp | swarm quota-reset
swarm autostart                             # servicio systemd --user que retoma pausas recuperables al arrancar
```

Resultado de un encargo exitoso:

- **En tu repo:** la rama `swarm/<id>/integrador`. La revisas con `git diff main...swarm/<id>/integrador` y la mergeas tú.
- **En el workspace:** `runs/<id>/REPORT.md` (resumen, llamadas por proveedor y rol, preguntas abiertas), `REVIEW.md` y los logs de tests.

Si fracasa, en lugar de `REPORT.md` queda `FALLO.md`, con el motivo, la última salida de tests y la última revisión.

## Configuración

Todo se configura en `~/swarm/workspaces/<proyecto>/swarm.yaml`, sin tocar código. El archivo
puede ser parcial: lo que no pongas se toma de la plantilla del harness.

```yaml
project:
  test_command: docker compose up -d --build && pytest -q
  autonomia: alta
cli:
  claude: {subscription_confirmed: true}
  codex:  {subscription_confirmed: true}
limits:
  max_agent_calls: 80
roles:
  arquitecto: {kind: architect,  ladder: ["claude:opus", "codex:default"], owns: []}
  integrador: {kind: integrator, ladder: ["codex:default", "claude:sonnet"], owns: []}
  revisor:    {kind: reviewer,   ladder: ["claude:sonnet", "codex:default"], owns: []}
  backend:    {kind: specialist, description: API, ladder: ["codex:default", "claude:sonnet"], owns: ["app/**"]}
  frontend:   {kind: specialist, description: UI,  ladder: ["agy:default", "codex:default"], owns: ["web/**"]}
```

Secciones: `sandbox`, `project`, `limits`, `concurrency`, `quota`, `waits`, `prompts`, `ports`,
`security`, `cli` y `roles`. **Referencia completa: [`docs/configuracion.md`](docs/configuracion.md).**

## Estructura del repositorio

```text
escalada/
├── harness/                  se copia a ~/swarm/harness
│   ├── swarm.py              orquestador
│   ├── prompts/              protocol, architect, specialist, integrator, reviewer
│   ├── defaults/             swarm.yaml (plantilla comentada) y memory.md
│   ├── bootstrap.sh          imagen base de las sandboxes
│   └── selftests/            31 pruebas offline con git real y CLIs simulados
├── host/swarm                CLI del host
├── benchmark/                proyecto Pedidos Granero + evaluación oculta
├── docs/configuracion.md     referencia de swarm.yaml
├── .github/workflows/        CI de las pruebas
├── CONTRIBUTING.md
└── README.md
```

## Pruebas

```bash
cd harness
python3 -m unittest discover -s selftests -v
python3 -m py_compile swarm.py && bash -n ../host/swarm bootstrap.sh
```

Las pruebas crean repositorios git temporales y sustituyen los CLIs por un agente simulado
que lee su prompt y actúa según un "modo". No gastan suscripciones. Cubren:

- **Flujo completo** y quality gate sobre el mismo SHA, más la limpieza posterior.
- **Separación:** el repo queda idéntico y la rama entregada contiene solo código. Se rechaza un workspace dentro del proyecto. `init` no toca el repo.
- **Coordinación:** preguntas entre roles con dependencias (sin bloqueo mutuo), preguntas a `all`, validación del DAG.
- **Autonomía:** espera de cuota con cambio de proveedor, enfriamiento que expira, el arquitecto decide al agotarse las rondas, conflicto resuelto por el integrador, empujón final y `FALLO.md`, retoma solo de pausas recuperables. Cada caso tiene su variante en modo `normal`.
- **Seguridad:** reversión por cambios fuera de área con strikes, limpieza de turnos interrumpidos, presupuesto que no se amplía solo, candado por proyecto, veredicto del revisor que no se puede reutilizar.
- **Configuración:** YAML parcial mezclado con la plantilla, `cli` mezclado por proveedor, puertos, patrones de cuota y archivos protegidos tomados del YAML, prompts propios, `config-get` y migración desde TOML.

CI: [`.github/workflows/selftests.yml`](.github/workflows/selftests.yml) corre todo en Python 3.9 y 3.12.

## Benchmark

[`benchmark/`](benchmark/) contiene **Pedidos Granero**: un SPEC cerrado (API FastAPI + SQLite + frontend + Docker), 54 tests de aceptación que los agentes nunca ven, una implementación de referencia que los pasa todos y un script de métricas. Las métricas son: tests aprobados, persistencia, minutos, llamadas por proveedor, preguntas, reversiones, intervenciones humanas, cierres forzados, espera de cuota y cómo se manejaron dos ambigüedades sembradas.

Hay dos niveles (parcial y completo) y una línea base con un solo agente. La comparación responde la pregunta que importa: **¿el swarm le gana a un agente solo?**

## Guía para revisores

Gracias por revisar. Estas son las áreas donde más ayuda una segunda opinión:

1. **Separación de responsabilidades en `swarm.py`.** Es un solo archivo de ~1300 líneas. ¿Dónde convendría partirlo (estado, tablero, fases, ejecución de CLIs)?
2. **Concurrencia.** Los agentes corren en hilos y el estado se protege con un `RLock` y SQLite. ¿Ves condiciones de carrera entre `collect_outboxes`, `turn` y `save`?
3. **Quality gate y reversiones.** ¿Hay forma de que algo fuera de `owns` o protegido llegue a la rama entregada? Ver `turn()`, `changed_paths()` y `quality_gate()`.
4. **Modo autónomo.** ¿Las decisiones automáticas (cierre forzado, empujón final, resolución de conflictos) son razonables, o esconden fallas que deberían detener el encargo?
5. **Prompts.** ¿El protocolo en `harness/prompts/` es claro para los tres CLIs? ¿Sobra o falta algo?
6. **Uso de suscripciones.** ¿El diseño respeta razonablemente los términos de cada proveedor? Ver la sección siguiente.
7. **Benchmark.** ¿Los 54 tests y las métricas miden lo que dicen medir?

Para reproducir sin suscripciones: corre las pruebas. Para el benchmark sin agentes,
`benchmark/evaluacion/evaluar.sh` contra una rama con la implementación de referencia debe
dar 54/54.

Abre un issue por hallazgo, con archivo y línea, o comenta directamente en el PR.

## Suscripciones y términos de uso

Escalada invoca los **CLIs oficiales sin modificar**, cada uno con la sesión personal de su
dueño. Nunca extrae, copia ni reutiliza tokens.

Resumen al 10 de diciembre de 2026 (revísalo tú, cambian seguido):

- **Codex (ChatGPT):** documenta flujos con subagentes paralelos y `codex exec` para scripts con la sesión de ChatGPT. Para automatización en entornos compartidos (CI), OpenAI recomienda llave de API.
- **Antigravity (Google AI Pro/Ultra):** desde el 1 de diciembre de 2026 permite el CLI en modo headless llamado como subagente desde otro arnés, sin modificarlo. Prohíbe usarlo como proxy crudo de modelo y compartir derechos entre usuarios.
- **Claude (Pro/Max):** permite usar el binario oficial con tu propia suscripción. Los límites anunciados suponen un uso individual y ordinario de Claude Code. Por eso la plantilla limita Claude a una llamada a la vez y lo reserva para arquitecto y revisor.

**Uso personal solamente.** Si vas a usarlo para clientes o como servicio, cambia a llaves
de API y revisa los términos comerciales de cada proveedor. Este proyecto no da asesoría legal.

## Limitaciones conocidas

- **No validado con CLIs reales.** Los flags en `cli.*.cmd` vienen de la documentación de cada CLI, pero falta comprobarlos en la práctica. El primer uso debe ser el nivel 1 del benchmark con `push: false`.
- **Los nombres de modelos** en cada `ladder` son de ejemplo (`default`, `sonnet`, `opus`). Ajústalos a lo que tu plan ofrece.
- **Detección de cuota por texto.** Se basa en patrones en la salida de los CLIs con error (`quota.patterns`). Si un CLI cambia su mensaje, hay que ajustar el patrón.
- **Un solo host y un encargo a la vez** por servidor (los demás hacen fila).
- **`swarm.py` es un solo archivo grande.** Ver la guía para revisores.
- **El merge final es tuyo:** Escalada entrega una rama aprobada, no hace merge a `main`.

## Hoja de ruta

- [ ] Validación con los CLIs reales y ajuste de flags (nivel 1 y 2 del benchmark)
- [ ] Publicar resultados del benchmark: swarm contra un agente solo, 3 corridas cada uno
- [ ] Router de tareas por dificultad (barato → caro) dentro de cada rol
- [ ] Dividir `swarm.py` en módulos
- [ ] Notificaciones al terminar o pausar (WhatsApp, correo)
- [ ] Panel web de solo lectura con el estado de los encargos

## Contribuir

Ver [`CONTRIBUTING.md`](CONTRIBUTING.md). Toda contribución debe mantener las pruebas en
verde y agregar una nueva cuando cambie el comportamiento.

## Licencia

**Pendiente de definir por el autor** antes de publicar. Sin un archivo `LICENSE`, el código
es visible pero no se concede permiso de uso ni de modificación.

---

Autor: Enrique Rojas
