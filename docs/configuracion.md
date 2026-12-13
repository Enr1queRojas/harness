# Referencia de configuración (`swarm.yaml`)

Cada proyecto tiene un `swarm.yaml` en su workspace (`~/swarm/workspaces/<proyecto>/swarm.yaml`).
La plantilla completa y comentada está en [`harness/defaults/swarm.yaml`](../harness/defaults/swarm.yaml).

## Cómo se combinan los valores

1. Se carga la plantilla del harness (`harness/defaults/swarm.yaml`).
2. Encima se aplica el `swarm.yaml` del workspace:
   - **Secciones** (`project`, `limits`, `quota`…): se mezclan clave por clave. Puedes dejar solo lo que cambias.
   - **`cli`**: se mezcla por proveedor. Basta con `cli: {claude: {subscription_confirmed: true}}`.
   - **`roles`**: si lo defines, se toma **completo**. Así, quitar un rol del archivo lo quita de verdad.
3. El resultado se valida al arrancar y, si algo está mal, falla con un mensaje claro.
4. Si cambias el archivo a mitad de un encargo, el encargo se pausa por integridad. Termínalo o empieza otro.

Para ver un valor resuelto: `python3 ~/swarm/harness/swarm.py --workspace <ws> config-get sandbox.cpus`.

## `sandbox` (la lee el host con `swarm up`)

| Clave | Por defecto | Qué hace |
|---|---|---|
| `template` | `swarm-base:2` | Plantilla `sbx` con los CLIs instalados (`harness/bootstrap.sh`) |
| `cpus` | `2` | vCPUs de la sandbox |
| `memory` | `3g` | Memoria de la sandbox |
| `stop_after_run` | `true` | Detener la sandbox al terminar o pausar un encargo |

Si cambias `cpus`, `memory` o `template` después de crear la sandbox, recréala: `sbx rm swarm-<proyecto>` y luego `swarm up <proyecto>`.

## `project`

| Clave | Por defecto | Qué hace |
|---|---|---|
| `base_branch` | `main` | Rama de la que parten los agentes |
| `test_command` | `make test` | Comando que valida el proyecto. Tiene que devolver un código distinto de 0 si fallan los tests |
| `push` | `false` | Hace push a `origin` de la rama aprobada al terminar |
| `language` | `español` | Idioma de los mensajes, el plan y los reportes |
| `autonomia` | `alta` | `alta`: espera cuotas, escala a agentes y solo para en los casos que no se pueden resolver solos. `normal`: pausa ante cualquier imprevisto |

## `limits`

| Clave | Por defecto | Qué hace |
|---|---|---|
| `max_agent_calls` | `60` | Tope duro de llamadas por encargo. Solo se amplía con `resume --extra-calls N` |
| `max_parallel_agents` | `2` | Agentes trabajando a la vez |
| `max_work_rounds` | `6` | Rondas de trabajo y preguntas antes de integrar |
| `max_integration_rounds` | `3` | Intentos de integrar y corregir tests |
| `max_review_rounds` | `2` | Rondas de cambios que puede pedir el revisor |
| `question_timeout_rounds` | `2` | Una pregunta sin respuesta tras N rondas pasa al arquitecto |
| `max_strikes` | `2` | Fallas seguidas de un rol (salirse de su área, no entregar STATUS) antes de pausar |
| `agent_timeout_min` | `40` | Tiempo máximo de una llamada a un agente |
| `test_timeout_min` | `30` | Tiempo máximo de `test_command` |
| `min_free_disk_mb` | `2048` | Disco mínimo libre para lanzar un agente |
| `min_available_ram_mb` | `512` | RAM mínima disponible para lanzar un agente |

## `concurrency`

Llamadas simultáneas por proveedor: `claude`, `codex`, `agy`. Las tres vienen en `1` por defecto, para cuidar las cuotas de suscripción.

## `quota`

| Clave | Por defecto | Qué hace |
|---|---|---|
| `cooldown_min` | `300` | Minutos tras los que se vuelve a probar un proveedor sin cuota. `0` = solo se desbloquea a mano |
| `wait_max_h` | `12` | En modo alto, horas máximas esperando cuota por encargo antes de pausar |
| `patterns` | lista | Regex (sin distinguir mayúsculas) que, en la salida de un CLI con error, indican límite de cuota |

## `waits`

| Clave | Por defecto | Qué hace |
|---|---|---|
| `step_sec` | `60` | Cada cuánto revisa mientras espera cuota o recursos |
| `resource_max_min` | `30` | En modo alto, minutos esperando RAM o disco antes de pausar |

## `prompts`

| Clave | Por defecto | Qué hace |
|---|---|---|
| `dir` | `""` | Carpeta, relativa al workspace, con prompts propios. Reemplazan por nombre a los del harness: `protocol.md`, `architect.md`, `specialist.md`, `integrator.md`, `reviewer.md` |
| `inbox_messages` | `25` | Últimos mensajes del tablero que ve cada agente |
| `contract_max_chars` | `12000` | Cuánto del contrato entra en el prompt de cada especialista |
| `memory_max_chars` | `6000` | Cuánto de `memory.md` ven arquitecto, integrador y revisor |
| `test_output_chars` | `6000` | Cuánta salida de tests recibe el integrador |

Los prompts propios también entran en el control de integridad: cambiarlos a mitad de un encargo lo pausa.

## `ports`

Puerto asignado a cada rol para sus contenedores: `base + índice_del_rol × step`. Por defecto, `base: 3100` y `step: 100`.

## `security`

| Clave | Qué hace |
|---|---|
| `protected_paths` | Prefijos del repo que ningún agente puede modificar (`.git/`, `.gitignore`, `.claude/`…) |
| `protected_names` | Nombres de archivo que ningún agente puede modificar (`.env`, `auth.json`…). Los `.env.*` también están protegidos, salvo `*.example` |
| `extra_strip_env` | Variables de entorno extra que nunca llegan a los agentes |

Algunas variables se quitan **siempre**, aunque las saques de la configuración: las llaves de API conocidas, cualquier `*_API_KEY`, `AWS_*`, `AZURE_*` y las que redirigen proveedores (`ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`…). Así un agente con suscripción no termina cobrando por API.

## `cli`

```yaml
cli:
  claude:
    subscription_confirmed: true          # actívalo solo tras verificar sesión personal y facturación
    cmd: [claude, -p, --model, "{model}", ...]
```

Variables que se sustituyen en `cmd`:

- `{model}`: el modelo del peldaño de la escalera. Si es `default`, se omiten `--model` y su valor.
- `{prompt}`: el prompt completo como argumento. Además, el prompt siempre entra por stdin.
- `{prompt_file}`: ruta a un archivo con el prompt.
- `{exchange_dir}`: carpeta de intercambio del rol (OUTBOX, STATUS, contrato del arquitecto, diff del revisor). Se le da permiso de escritura con `--add-dir`.

Si un CLI cambia sus flags, se corrige aquí.

## `roles`

```yaml
roles:
  backend:
    kind: specialist          # architect | integrator | reviewer (uno de cada) | specialist (los que quieras)
    description: API y lógica de negocio
    ladder: ["codex:default", "claude:sonnet", "agy:default"]
    owns: ["backend/**", "api/**"]
```

- `ladder`: escalera de peldaños `cli:modelo`. Se sube un peldaño cuando el rol falla, se queda sin cuota o llega el empujón final.
- `owns`: globs de las rutas del repo que **solo** ese rol puede modificar. Si un agente toca algo fuera de sus `owns`, el turno se revierte.
- `description`: va en el prompt del especialista y en la lista que ve el arquitecto al planear.

## Migración desde `swarm.toml` (v5)

`swarm init` detecta un `swarm.toml` sin `swarm.yaml` y lo convierte solo. El original queda como `swarm.toml.migrado`. Los comentarios no se conservan; consulta la plantilla para ver la explicación de cada clave.
