#!/usr/bin/env bash
# Prepara una sandbox "shell" con los tres agentes y herramientas.
# Se corre UNA vez dentro de la sandbox base; luego se guarda como plantilla
# (ANTES de iniciar sesión en los CLIs, para no hornear credenciales en la plantilla).
set -euo pipefail

echo "== paquetes base =="
if command -v apt-get >/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq git tmux curl jq make python3 python3-venv python3-yaml ca-certificates >/dev/null
fi
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Se necesita Python 3.11+"'

echo "== Node (para Claude Code y Codex) =="
if ! command -v node >/dev/null; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - >/dev/null
  sudo apt-get install -y -qq nodejs >/dev/null
fi

echo "== Claude Code =="
command -v claude >/dev/null || curl -fsSL https://claude.ai/install.sh | bash

echo "== Codex CLI =="
command -v codex >/dev/null || sudo npm install -g @openai/codex

echo "== Antigravity CLI (agy) =="
if [[ ${INSTALL_AGY:-0} == 1 ]]; then
  echo "Instala Antigravity desde https://antigravity.google/docs/cli/install/ antes de continuar"
  command -v agy >/dev/null || exit 1
else
  echo "Antigravity opcional: instala y valida login headless antes de habilitarlo."
fi

echo "== comando 'swarm' dentro de la sandbox =="
sudo tee /usr/local/bin/swarm >/dev/null <<'EOF'
#!/usr/bin/env bash
# El host pasa SWARM_HARNESS, SWARM_PROJECT y SWARM_WORKSPACE al entrar con `swarm shell`.
exec python3 "${SWARM_HARNESS:?entra con swarm shell desde el host}/swarm.py" "$@"
EOF
sudo chmod +x /usr/local/bin/swarm

# Do not mutate shell profiles. Refuse saving a template containing obvious API keys.
for v in ANTHROPIC_API_KEY OPENAI_API_KEY CODEX_API_KEY GEMINI_API_KEY GOOGLE_API_KEY; do
  if [[ -n ${!v:-} ]]; then echo "Quita $v antes de guardar la plantilla"; exit 1; fi
done

cat <<'MSG'

Listo. Siguientes pasos:
  1) Sal de la sandbox y guárdala como plantilla (sin sesiones iniciadas):
       sbx template save swarm-setup swarm-base:2
  2) Por cada proyecto, en su sandbox, inicia sesión una vez con tu suscripción:
       claude      → /login (cuenta Pro/Max)
       codex login → "Sign in with ChatGPT"
       agy         → inicia sesión con tu cuenta de Google AI Pro/Ultra
MSG
