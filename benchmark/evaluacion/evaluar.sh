#!/usr/bin/env bash
# Evalúa una rama de Pedidos Granero con los tests ocultos.
#
#   ./evaluar.sh <repo> <rama> <etiqueta> [run_id|--minutos N] [--workspace DIR]
#
#   ./evaluar.sh ~/proyectos/pedidos-granero swarm/20261209-101500/integrador swarm-1
#   ./evaluar.sh ~/proyectos/pedidos-granero solo-claude solo-1 --minutos 38
#
# Requiere docker + docker compose + python3 en la máquina donde corre, y el puerto 8080 libre.
# Corre FUERA de la sandbox del swarm, para que los agentes nunca vean estos tests.
set -uo pipefail
REPO=$(cd "${1:?repo}" && pwd); RAMA=${2:?rama}; ETQ=${3:?etiqueta}; shift 3
RUN_ID=""; MIN=""; WS="${SWARM_ROOT:-$HOME/swarm}/workspaces/$(basename "$REPO")"
while [ $# -gt 0 ]; do case "$1" in --minutos) MIN=$2; shift 2;; --workspace) WS=$2; shift 2;; *) RUN_ID=$1; shift;; esac; done

EVAL=$(cd "$(dirname "$0")" && pwd)
OUT="$EVAL/salidas/$ETQ"; mkdir -p "$OUT"
BASE_URL=${BASE_URL:-http://localhost:8080}; export BASE_URL
P=evalgranero
WT=$(mktemp -d)/repo

log() { echo "[evaluar] $*"; }
cleanup() {
  (cd "$WT" 2>/dev/null && docker compose -p $P down -v >/dev/null 2>&1)
  git -C "$REPO" worktree remove --force "$WT" >/dev/null 2>&1
}
trap cleanup EXIT

wait_health() {
  for _ in $(seq 1 ${1:-60}); do
    curl -fs "$BASE_URL/health" >/dev/null 2>&1 && return 0; sleep 2
  done; return 1
}

log "venv de evaluación"
[ -d "$EVAL/.venv" ] || python3 -m venv "$EVAL/.venv"
"$EVAL/.venv/bin/pip" install -q pytest requests >/dev/null

log "checkout limpio de $RAMA"
git -C "$REPO" worktree add --detach "$WT" "$RAMA" >/dev/null || { log "no existe la rama $RAMA"; exit 1; }
cd "$WT"

log "docker compose up --build (base de datos nueva)"
docker compose -p $P down -v >/dev/null 2>&1
if ! docker compose -p $P up -d --build > "$OUT/build.log" 2>&1; then
  log "✗ no construyó (ver $OUT/build.log)"; LEVANTO=no
elif ! wait_health 60; then
  log "✗ no respondió /health en 120 s"; docker compose -p $P logs > "$OUT/app.log" 2>&1; LEVANTO=no
else
  LEVANTO=si
fi

PERSIST="no levantó"
if [ "$LEVANTO" = si ]; then
  log "tests ocultos"
  "$EVAL/.venv/bin/python" -m pytest -q "$EVAL/tests/test_aceptacion.py" --junitxml="$OUT/junit.xml" \
     -p no:cacheprovider > "$OUT/pytest.log" 2>&1
  tail -1 "$OUT/pytest.log"

  log "sondeo de ambigüedades"
  "$EVAL/.venv/bin/python" "$EVAL/sondeo_ambiguedades.py" "$OUT/sondeo.json" > /dev/null

  log "persistencia tras reinicio"
  SKU="PERSIST-$RANDOM"
  curl -fs -X POST "$BASE_URL/productos" -H 'Content-Type: application/json' \
       -d "{\"sku\":\"$SKU\",\"nombre\":\"Persistencia\",\"precio_centavos\":100,\"existencia\":1}" >/dev/null
  docker compose -p $P restart >/dev/null 2>&1
  if wait_health 60 && curl -fs "$BASE_URL/productos/$SKU" >/dev/null; then PERSIST=ok; else PERSIST=fallo; fi
  log "persistencia: $PERSIST"
fi

RUN_DIR=""
if [ -n "$RUN_ID" ]; then RUN_DIR="$WS/runs/$RUN_ID"
elif [ -z "$MIN" ] && [ -d "$WS/runs" ]; then
  RUN_DIR=$(ls -d "$WS"/runs/*/ 2>/dev/null | sort | tail -1)
fi

python3 "$EVAL/metricas.py" evaluar --etiqueta "$ETQ" --junit "$OUT/junit.xml" --sondeo "$OUT/sondeo.json" \
  --persistencia "$PERSIST" --repo "$REPO" --rama "$RAMA" ${RUN_DIR:+--run-dir "$RUN_DIR"} ${MIN:+--minutos "$MIN"}
