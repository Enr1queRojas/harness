# Contribuir a Escalada

## Antes de abrir un PR

1. Corre las pruebas y deja todo en verde:
   ```bash
   cd harness && python3 -m unittest discover -s selftests -v
   bash -n ../host/swarm bootstrap.sh
   ```
2. Si cambias comportamiento, agrega una prueba en `harness/selftests/test_swarm.py`.
   El agente simulado (`FAKE`) acepta modos (`FAKE_MODE`) para provocar cada situación.
3. Si agregas una opción configurable, ponla en `harness/defaults/swarm.yaml` (con comentario),
   léela con `self.opt()` / `self.num()` y documéntala en `docs/configuracion.md`.
4. No agregues dependencias: el orquestador usa solo la librería estándar y PyYAML.

## Principios del diseño

- **El repo del proyecto queda limpio.** Nada del harness, del tablero ni del contrato puede
  terminar en la carpeta del proyecto ni en la rama entregada (`test_project_stays_clean`).
- **Nada se entrega sin el quality gate:** tests en verde y revisión aprobada sobre el mismo SHA.
- **El presupuesto solo lo amplía el usuario.**
- **Ante la duda, pausar con una razón clara** antes que entregar algo dudoso. En modo `alta`,
  las recuperaciones automáticas deben quedar registradas en el estado y en el reporte.
- **CLIs oficiales sin modificar,** cada uno con la sesión de su dueño. Nunca manipular tokens.

## Reportar problemas

Incluye la versión (commit), tu `swarm.yaml` sin datos sensibles, la salida de
`swarm status <proyecto>` y, si aplica, el `FALLO.md` o los logs del run
(`~/swarm/workspaces/<proyecto>/runs/<id>/logs/`). Revisa que los logs no contengan secretos
antes de compartirlos.
