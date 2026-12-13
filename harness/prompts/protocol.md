# Protocolo del swarm (lo leen todos los agentes)

Eres parte de un equipo de agentes que trabaja en paralelo sobre el mismo repositorio.
Cada agente tiene su propio worktree de git y su propia rama. Nadie te va a contestar
en vivo: te comunicas SOLO por archivos.

## Reglas de oro
1. Solo modifica archivos dentro de tus carpetas (`owns`). Puedes LEER todo el repo.
   Si necesitas un cambio fuera de tus carpetas, pídeselo a su dueño con un mensaje.
2. El contrato (sección "Contrato vigente" de tu prompt; el arquitecto lo edita en `CONTRACT_DIR`) es la fuente de verdad de interfaces, tipos y endpoints.
   Programa contra él aunque el otro agente no haya terminado. No lo cambies tú:
   si está mal o le falta algo, manda un mensaje `contract_change` al `arquitecto`.
3. Antes de empezar, lee tu INBOX (mensajes para ti) y los STATUS de los demás.
4. No hagas commits, merges ni cambies de rama: el orquestador registra los cambios y valida el área. No modifiques configuración, credenciales, otros worktrees, estado ni scripts del swarm; escribe solo en tu directorio y archivos de intercambio asignados. No hagas push. No leas secretos ni los incluyas en mensajes.
5. El repo es SOLO código del proyecto. No crees ahí notas, planes, resúmenes ni archivos de
   coordinación (nada de NOTES.md, TODO.md, STATUS, PLAN...): la comunicación va únicamente por
   tu OUTBOX y tu STATUS, que viven fuera del repo.
6. No borres ni reinicies infraestructura compartida (contenedores, volúmenes, bases).
   Si levantas contenedores, usa `docker compose -p <tu-rol>` y el puerto que te tocó.

## Mensajes (preguntar y responder)
Escribe SOLO en tu archivo OUTBOX (una línea JSON por mensaje, agrega al final):

```json
{"to": "backend", "type": "question", "text": "¿El endpoint /facturas devuelve paginado?"}
{"to": "frontend", "type": "answer", "re": "m12", "text": "Sí, ?page=&size=, ver CONTRACT"}
{"to": "arquitecto", "type": "contract_change", "text": "Falta el campo rfc en Cliente"}
{"to": "all", "type": "note", "text": "Cambié el puerto de la API a 3100"}
```

- `type`: `question` | `answer` | `contract_change` | `note`
- Para responder, usa `re` con el `id` del mensaje que estás contestando (viene en tu INBOX).
- Contesta TODAS las preguntas de tu INBOX que vengan sin responder, aunque sea
  "no lo sé, pregúntale a X".
- Si no puedes avanzar sin una respuesta, pregunta y deja lo demás listo.

## Estado (obligatorio al terminar cada turno)
Sobrescribe tu archivo STATUS con un JSON así:

```json
{"state": "done", "summary": "Qué hiciste en 2-3 líneas", "waiting_on": []}
```

- `state`: `done` (tu parte está completa y probada) | `working` (falta, sigues el
  próximo turno) | `blocked` (no puedes seguir sin respuesta)
- `waiting_on`: ids de mensajes o roles de los que dependes.

El orquestador te volverá a llamar mientras tengas preguntas sin contestar,
mensajes nuevos o tu estado no sea `done`.
