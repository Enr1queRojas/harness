#!/usr/bin/env python3
"""
swarm.py — orquestador de agentes de código multi-proveedor (Claude Code, Codex, Antigravity)
para correr DENTRO de una Docker Sandbox (sbx).

Fases:  plan (arquitecto) -> trabajo (especialistas en paralelo, se preguntan entre sí)
        -> integración (merge + tests + correcciones) -> revisión -> reporte

Tres lugares separados (nada del harness ni del tablero toca el repo del proyecto):
    HARNESS    este directorio: código, prompts y plantilla de config. Reutilizable, solo lectura.
    WORKSPACE  estado de un proyecto: swarm.yaml, memory.md, runtime/, runs/ (worktrees, tablero,
               contrato, logs, reportes).
    PROYECTO   el repo git con el código. Solo recibe ramas swarm/<id>/<rol>.

Uso (dentro de la sandbox):
    python3 HARNESS/swarm.py --project RUTA --workspace RUTA init
    python3 HARNESS/swarm.py --project RUTA --workspace RUTA run "agregar módulo de facturación"
    ... resume [run_id] | status [run_id] | cleanup [run_id] | quota-reset

Requiere Python 3.9+ y PyYAML (python3-yaml).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import signal
import sqlite3
import uuid
from datetime import timedelta
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("Falta PyYAML: instala python3-yaml (apt) o pyyaml (pip)\n"); sys.exit(1)
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

# ───────────────────────── utilidades ─────────────────────────

HARNESS = Path(__file__).resolve().parent
EXTRA_STRIP_ENV: set = set()   # security.extra_strip_env del swarm.yaml


def load_config(ws):
    """Plantilla del harness + swarm.yaml del workspace.
    Secciones: se mezclan clave por clave. cli: se mezcla por proveedor (basta `cli: {claude: {subscription_confirmed: true}}`).
    roles: se reemplaza completo (quitar un rol aquí lo quita de verdad)."""
    defaults = yaml.safe_load((HARNESS / "defaults" / "swarm.yaml").read_text()) or {}
    f = Path(ws) / "swarm.yaml"
    user = (yaml.safe_load(f.read_text()) or {}) if f.is_file() else {}
    if not isinstance(user, dict):
        raise SystemExit(f"{f}: el archivo debe ser un mapa YAML")
    cfg = dict(defaults)
    for key, val in user.items():
        if key == "cli" and isinstance(val, dict):
            base = dict(cfg.get("cli") or {})
            for name, entry in val.items():
                base[name] = {**(base.get(name) or {}), **(entry or {})}
            cfg[key] = base
        elif key == "roles" or not isinstance(val, dict) or not isinstance(cfg.get(key), dict):
            cfg[key] = val
        else:
            cfg[key] = {**cfg[key], **val}
    return cfg
API_KEY_VARS = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"]


def clean_env():
    # Defense in depth: never pass known API/provider overrides to CLI or tests.
    deny = set(API_KEY_VARS) | EXTRA_STRIP_ENV | {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "OPENAI_API_BASE", "AZURE_OPENAI_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI"}
    env = {k: v for k, v in os.environ.items() if k not in deny and not k.endswith("_API_KEY") and not k.startswith(("AWS_", "AZURE_"))}
    env["PATH"] = str(Path.home() / ".local/bin") + os.pathsep + env.get("PATH", os.defpath)
    return env


def execute(args, cwd, timeout, input_text=None):
    # Stream into temporary files to avoid unbounded RAM use; kill descendants in process group.
    import tempfile
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            p = subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                                 stdout=out, stderr=err, env=clean_env(), start_new_session=True)
        except OSError as e:
            return 127, str(e)
        try:
            p.communicate(input_text.encode() if input_text is not None else None, timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            rc = 124
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            raise
        # Also stop background children that remain in the group after the CLI exits.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        parts = []
        for f in (out, err):
            size = f.seek(0, 2)
            f.seek(max(0, size - 2_000_000))
            parts.append(f.read().decode(errors="replace"))
        return rc, ("TIMEOUT\n" if rc == 124 else "") + "\n".join(parts)


def atomic_text(path, content):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content)
    tmp.replace(path)


@contextlib.contextmanager
def project_lock(ws):
    runtime = ws / "runtime"
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (runtime / "project.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Ya hay una operación activa en este proyecto.")
        yield


def validate_plan(plan, specialists):
    if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list) or not plan["tasks"]:
        raise ValueError("plan sin tareas")
    if not isinstance(plan.get("done_criteria"), list) or not plan["done_criteria"] or not all(isinstance(x, str) and x.strip() for x in plan["done_criteria"]):
        raise ValueError("done_criteria debe contener criterios verificables")
    tasks = {}
    for t in plan["tasks"]:
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not t["id"] or t["id"] in tasks or t.get("role") not in specialists:
            raise ValueError("id duplicado/inválido o rol desconocido")
        deps = t.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError("depends_on debe ser una lista de ids")
        tasks[t["id"]] = t
    def order(graph):
        remaining = {k: set(v) for k, v in graph.items()}; result = []
        while remaining:
            ready = sorted(k for k, v in remaining.items() if not v)
            if not ready:
                raise ValueError("dependencias cíclicas o desconocidas")
            result.extend(ready)
            remaining = {k: v - set(ready) for k, v in remaining.items() if k not in ready}
        return result
    ids = order({k: t.get("depends_on", []) for k, t in tasks.items()})
    roles = {t["role"]: set() for t in tasks.values()}
    for t in tasks.values():
        for d in t.get("depends_on", []):
            if tasks[d]["role"] != t["role"]:
                roles[t["role"]].add(tasks[d]["role"])
    order(roles)  # worktrees are scheduled by role; reject cycles introduced by grouping
    plan["tasks"] = [tasks[i] for i in ids]
    return {r: sorted(v) for r, v in roles.items()}


class Paused(Exception):
    """Detiene el encargo guardando estado; se retoma con `resume`.
    kind: cuota | recursos | interrumpido | error (recuperables: el arranque automático los retoma)
          humano | presupuesto | integridad | fallas | manual (requieren que alguien mire)"""
    def __init__(self, msg, kind="manual"):
        super().__init__(msg)
        self.kind = kind


class Failed(Exception):
    """El swarm agotó todos los recursos razonables: entrega un reporte de fallo en vez de quedarse esperando."""


AUTONOMY = """## Modo autónomo
Nadie va a revisar esto hasta el final y nadie contesta en vivo. No te detengas a esperar a un humano:
si algo es ambiguo, elige la opción más razonable, sigue y déjala escrita (el arquitecto la registra en
CONTRACT.md bajo "## Decisiones"; los demás se la avisan al arquitecto con una `note`).
Usa HUMAN_PATH SOLO para decisiones irreversibles o de riesgo: borrar datos reales, tocar producción,
gastar dinero, manejar credenciales o cambiar algo fuera de este repositorio.
"""

RECOVERABLE = {"cuota", "recursos", "interrumpido", "error"}


def log(msg: str) -> None:
    print(f"[swarm {datetime.now():%H:%M:%S}] {msg}", flush=True)


def sh(args: list[str], cwd: Path, check: bool = True, timeout: int | None = None) -> subprocess.CompletedProcess:
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=clean_env())
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} (cwd={cwd}) falló:\n{p.stdout}\n{p.stderr}")
    return p


def git(cwd: Path, *args: str, check: bool = True) -> str:
    return sh(["git", *args], cwd, check=check).stdout.strip()


def repo_root() -> Path:
    try:
        return Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
    except RuntimeError:
        sys.exit("Esto debe correrse dentro de un repositorio git.")


def matches(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, g) or (g.endswith("/**") and path == g[:-3]) for g in globs)


def tail(text: str, n: int = 6000) -> str:
    return text if len(text) <= n else "…(recortado)…\n" + text[-n:]


# ───────────────────────── orquestador ─────────────────────────

def check_separation(root, ws):
    """El workspace y el harness no pueden vivir dentro del proyecto (ni al revés)."""
    for a, b, msg in ((ws, root, "el workspace no puede estar dentro del proyecto"),
                      (root, ws, "el proyecto no puede estar dentro del workspace"),
                      (HARNESS, root, "el harness no puede estar dentro del proyecto"),
                      (ws, HARNESS, "el workspace no puede estar dentro del harness")):
        if a == b or b in a.parents:
            raise SystemExit(f"Separación inválida: {msg} ({a})")


class Swarm:
    def __init__(self, root: Path, ws: Path):
        self.root = root.resolve()
        self.ws = ws.resolve()
        self.home = HARNESS
        check_separation(self.root, self.ws)
        if not (self.ws / "swarm.yaml").is_file():
            raise SystemExit(f"No hay {self.ws / 'swarm.yaml'}; corre init primero")
        self.cfg = load_config(self.ws)
        EXTRA_STRIP_ENV.update(self.opt("security", "extra_strip_env", []) or [])
        self.rate_re = re.compile("(" + "|".join(self.opt("quota", "patterns", []) or ["rate.?limit"]) + ")", re.I)
        self.roles: dict = self.cfg["roles"]
        self.limits: dict = self.cfg.get("limits", {})
        self.project: dict = self.cfg.get("project", {})
        self.lock = threading.RLock()
        self.sems = {cli: threading.Semaphore(n) for cli, n in self.cfg.get("concurrency", {}).items()}
        self.runtime = self.ws / "runtime"
        self.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = self.runtime / "state.sqlite3"
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS quota (provider TEXT PRIMARY KEY, detected TEXT NOT NULL)")
        self.validate_config()
        self.config_hash = self.control_hash()
        self.state: dict = {}
        self.rdir: Path = Path()
        self.started = datetime.now()

    # ── helpers de config ──
    def role_of_kind(self, kind: str) -> str:
        return next(r for r, c in self.roles.items() if c.get("kind") == kind)

    @property
    def architect(self) -> str:
        return self.role_of_kind("architect")

    @property
    def integrator(self) -> str:
        return self.role_of_kind("integrator")

    @property
    def reviewer(self) -> str:
        return self.role_of_kind("reviewer")

    def specialists(self) -> list[str]:
        return [r for r, c in self.roles.items() if c.get("kind") == "specialist"]

    def lim(self, key: str, default: int) -> int:
        return int(self.limits.get(key, default))

    # ── estado ──
    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.db, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def opt(self, section, key, default):
        """Valor de una sección del swarm.yaml con su valor por defecto."""
        val = (self.cfg.get(section) or {}).get(key, default)
        return default if val is None else val

    def num(self, section, key, default):
        val = self.opt(section, key, default)
        if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
            raise ValueError(f"{section}.{key} debe ser un número >= 0")
        return val

    def prompt_path(self, name):
        """Prompt propio del workspace (prompts.dir) si existe; si no, el del harness."""
        d = self.opt("prompts", "dir", "")
        if d:
            own = (self.ws / d / name)
            if own.is_file():
                return own
        return self.home / "prompts" / name

    def validate_config(self):
        for kind in ("architect", "integrator", "reviewer"):
            if sum(c.get("kind") == kind for c in self.roles.values()) != 1:
                raise ValueError(f"Se requiere exactamente un rol {kind}")
        for role, c in self.roles.items():
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", role) or role.startswith("_"):
                raise ValueError(f"Rol inválido: {role}")
            if not c.get("ladder") or any(not x.partition(":")[0] in self.cfg["cli"] or not x.partition(":")[2] for x in c["ladder"]):
                raise ValueError(f"Escalera inválida: {role}")
        if any(not isinstance(n, int) or isinstance(n, bool) or n < 1 for n in self.cfg.get("concurrency", {}).values()):
            raise ValueError("Concurrencia inválida")
        for key, val in self.limits.items():
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise ValueError(f"Límite inválido: {key}")
        if self.lim("max_parallel_agents", 2) < 1 or self.lim("max_agent_calls", 60) < 1 or self.lim("agent_timeout_min", 40) < 1 or self.lim("test_timeout_min", 30) < 1 or self.lim("max_integration_rounds", 3) < 1:
            raise ValueError("Los límites de ejecución deben ser positivos")
        for sec, keys in (("quota", ("cooldown_min", "wait_max_h")), ("waits", ("step_sec", "resource_max_min")),
                          ("prompts", ("inbox_messages", "contract_max_chars", "memory_max_chars", "test_output_chars")),
                          ("ports", ("base", "step"))):
            for k in keys:
                self.num(sec, k, 0)
        for k in ("protected_paths", "protected_names", "extra_strip_env"):
            if not isinstance(self.opt("security", k, []), list):
                raise ValueError(f"security.{k} debe ser una lista")
        if not isinstance(self.opt("quota", "patterns", []), list):
            raise ValueError("quota.patterns debe ser una lista de regex")
        if self.project.get("autonomia", "alta") not in ("alta", "normal"):
            raise ValueError("autonomia debe ser 'alta' o 'normal'")
        if not isinstance(self.project.get("test_command"), str) or not self.project["test_command"].strip():
            raise ValueError("Configura test_command")

    def control_hash(self):
        names = ("protocol.md", "architect.md", "specialist.md", "integrator.md", "reviewer.md")
        paths = [self.home / "swarm.py", self.home / "defaults" / "swarm.yaml", self.ws / "swarm.yaml",
                 *[self.prompt_path(n) for n in names]]
        return hashlib.sha256(b"".join(p.name.encode() + b"\0" + p.read_bytes() for p in paths)).hexdigest()

    def check_control(self):
        if self.control_hash() != self.config_hash:
            raise Paused("El código/configuración de control cambió durante el encargo. Inspecciona el proyecto.", "integridad")

    def save(self):
        with self.lock:
            data = json.dumps(self.state, indent=2, ensure_ascii=False)
            with self.connect() as db:
                db.execute("INSERT INTO runs VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET state=excluded.state", (self.state["id"], data))
            atomic_text(self.rdir / "state.json", data)  # human-readable mirror, never loaded as authority

    def load(self, run_id):
        if run_id and not re.fullmatch(r"[0-9]{8}-[0-9]{6}(?:-[a-f0-9]{8})?", run_id):
            raise SystemExit("ID inválido")
        with self.connect() as db:
            row = db.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone() if run_id else db.execute("SELECT state FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            raise SystemExit("No hay encargo registrado en SQLite (los runs v1 no se reanudan automáticamente).")
        self.state = json.loads(row[0]); self.rdir = self.ws / "runs" / self.state["id"]

    @property
    def alta(self):
        return self.project.get("autonomia", "alta") == "alta"

    def wait_step(self):
        return float(os.environ.get("SWARM_WAIT_STEP_SEC") or self.num("waits", "step_sec", 60))

    def cooldown_sec(self):
        return float(os.environ.get("SWARM_COOLDOWN_SEC") or self.num("quota", "cooldown_min", 300) * 60)

    def blocked_until(self, cli):
        """Hasta cuándo está bloqueado un proveedor por cuota (None = libre). datetime.max = solo manual."""
        times = []
        with self.connect() as db:
            times += [datetime.fromisoformat(t) for (t,) in db.execute("SELECT detected FROM quota WHERE provider=?", (cli,))]
        for item in filter(None, os.environ.get("SWARM_BLOCKED_PROVIDERS", "").split(",")):
            name, _, ts = item.partition("@")
            if name == cli:
                times.append(datetime.fromisoformat(ts) if ts else self.started)
        if not times:
            return None
        if not self.cooldown_sec():
            return datetime.max
        until = max(times) + timedelta(seconds=self.cooldown_sec())
        return until if until > datetime.now() else None

    def wait_for_quota(self, ladder):
        clis = {x.partition(":")[0] for x in ladder if self.cfg["cli"][x.partition(":")[0]].get("subscription_confirmed")}
        untils = [u for u in (self.blocked_until(c) for c in clis) if u]
        if not untils or min(untils) == datetime.max:
            raise Paused("Todos los proveedores de la escalera están sin cuota y el desbloqueo es manual", "cuota")
        secs = max(1.0, (min(untils) - datetime.now()).total_seconds())
        waited = self.state.get("quota_wait_sec", 0)
        if waited + secs > self.num("quota", "wait_max_h", 12) * 3600:
            raise Paused(f"Se esperó cuota {round(waited / 3600, 1)} h; tope quota_wait_max_h alcanzado", "cuota")
        log(f"⏳ sin cuota en {', '.join(sorted(clis))}: esperando {round(secs / 60, 1)} min a que se libere")
        with self.lock:
            self.state["quota_wait_sec"] = waited + secs
            self.save()
        end = time.monotonic() + secs
        while (left := end - time.monotonic()) > 0:
            time.sleep(min(left, self.wait_step()))
            self.check_control()

    def wait_resources(self):
        t0 = time.monotonic()
        while True:
            try:
                return self.resource_check()
            except Paused as e:
                if not self.alta or time.monotonic() - t0 > self.num("waits", "resource_max_min", 30) * 60:
                    raise Paused(str(e), "recursos")
                log(f"⏳ {e}; reintento en {round(self.wait_step())} s")
                time.sleep(self.wait_step())

    def quota(self):
        """Proveedores bloqueados por cuota. Expiran solos tras quota_cooldown_min (0 = solo manual)."""
        return [c for c in self.cfg["cli"] if self.blocked_until(c)]

    def mark_quota(self, cli):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO quota VALUES (?, ?)", (cli, datetime.now().isoformat()))

    def resource_check(self):
        free = shutil.disk_usage(self.root).free // 2**20
        if free < self.lim("min_free_disk_mb", 2048):
            raise Paused(f"Disco libre insuficiente: {free} MiB")
        try:
            avail = int(re.search(r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) // 1024
            # Account for cgroup v2 memory limit when visible.
            cg = Path("/sys/fs/cgroup")
            if (cg / "memory.max").exists():
                cap = (cg / "memory.max").read_text().strip()
                if cap != "max":
                    avail = min(avail, max(0, (int(cap) - int((cg / "memory.current").read_text())) // 2**20))
            if avail < self.lim("min_available_ram_mb", 512):
                raise Paused(f"RAM disponible insuficiente: {avail} MiB")
        except (OSError, TypeError, ValueError):
            pass

    # ── rutas por encargo ──
    def branch(self, role: str) -> str:
        return f"swarm/{self.state['id']}/{role}"

    @property
    def base_branch(self) -> str:      # rama con el contrato del arquitecto
        return self.branch(self.architect)

    def wt(self, role: str) -> Path:
        return self.rdir / "wt" / role

    def board(self, role: str, kind: str) -> Path:
        d = self.rdir / "board" / role
        d.mkdir(exist_ok=True)
        return d / kind

    def ensure_worktree(self, role: str, start: str) -> Path:
        path = self.wt(role)
        if not path.exists():
            br = self.branch(role)
            exists = git(self.root, "branch", "--list", br)
            if exists:
                git(self.root, "worktree", "add", str(path), br)
            else:
                git(self.root, "worktree", "add", "-b", br, str(path), start)
        return path

    def autocommit(self, role: str, msg: str) -> None:
        w = self.wt(role)
        git(w, "add", "-A")
        if git(w, "status", "--porcelain"):
            git(w, "-c", f"user.name=swarm-{role}", "-c", "user.email=swarm@local",
                "commit", "-q", "-m", f"swarm({role}): {msg}")

    # ── llamada a un agente con escalera de modelos ──
    def call_agent(self, role, prompt, cwd, label, reset=None, rollback=None):
        while True:
            ok, out, quota_hit = self._try_ladder(role, prompt, cwd, label, reset, rollback)
            if ok or not quota_hit or not self.alta:
                return ok, out
            self.wait_for_quota(self.roles[role]["ladder"][self.state["ladder_idx"].get(role, 0):])

    def _try_ladder(self, role, prompt, cwd, label, reset=None, rollback=None):
        ladder = self.roles[role]["ladder"]
        start = self.state["ladder_idx"].get(role, 0)
        quota_hit = False
        for i in range(start, len(ladder)):
            cli, _, model = ladder[i].partition(":")
            if not self.cfg["cli"][cli].get("subscription_confirmed", False):
                continue
            if self.blocked_until(cli):
                quota_hit = True
                continue
            self.wait_resources()
            sem = self.sems.setdefault(cli, threading.Semaphore(1))
            with sem:
                with self.lock:
                    self.check_control()
                    if self.state["calls"] >= self.lim("max_agent_calls", 60):
                        raise Paused("Presupuesto de llamadas agotado; usa resume --extra-calls N explícitamente.", "presupuesto")
                    self.state["calls"] += 1; n = self.state["calls"]
                    self.state["ladder_idx"][role] = i
                    self.state["calls_log"].append({"n": n, "role": role, "label": label, "cli": cli, "model": model, "rc": None})
                    self.save()  # reserve before launch, even if process crashes
                if reset:
                    reset()
                pfile = self.rdir / "logs" / f"{n:03d}-{role}-{label}.prompt.md"
                pfile.write_text(prompt)
                variables = {"{model}": model, "{prompt_file}": str(pfile), "{prompt}": prompt, "{exchange_dir}": str(self.board(role, "status.json").parent)}
                cmd = []
                raw_cmd = self.cfg["cli"][cli]["cmd"]
                if model == "default":
                    raw_cmd = [a for j, a in enumerate(raw_cmd) if a != "{model}" and not (a == "--model" and j+1 < len(raw_cmd) and raw_cmd[j+1] == "{model}")]
                for a in raw_cmd:
                    a = re.sub(r"\{(?:model|prompt_file|prompt|exchange_dir)\}", lambda m: variables[m[0]], a)
                    cmd.append(a)
                log(f"→ {role} [{cli}:{model}] {label}")
                t0 = time.monotonic()
                rc, out = execute(cmd, cwd, self.lim("agent_timeout_min", 40) * 60, prompt)
                (self.rdir / "logs" / f"{n:03d}-{role}-{label}.out.log").write_text(out)
                with self.lock:
                    entry = next(x for x in self.state["calls_log"] if x["n"] == n)
                    entry.update(rc=rc, sec=round(time.monotonic() - t0))
                    if rc != 0 and self.rate_re.search(out):
                        quota_hit = True
                        self.mark_quota(cli)
                        if cli not in self.state["exhausted"]:
                            self.state["exhausted"].append(cli)
                    self.save()
                self.check_control()
                if rc == 0:
                    return True, out, False
                if rollback:
                    rollback()
                log(f"✗ {role} rc={rc}; intentando siguiente proveedor/modelo")
        return False, "Escalera agotada; revisa logs, autenticación y cuotas.", quota_hit

    # ── mensajes entre agentes ──
    def collect_outboxes(self) -> None:
        valid = set(self.roles) | {"all", "humano"}
        for role in self.roles:
            f = self.board(role, "outbox.jsonl")
            if not f.exists():
                continue
            lines = f.read_text().splitlines()
            start = self.state["outbox_offset"].get(role, 0)
            for line in lines[start:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    log(f"mensaje inválido de {role}: {line[:80]}")
                    continue
                if not isinstance(m, dict):
                    continue
                to = m.get("to", self.architect)
                if not isinstance(to, str) or to not in valid:
                    to = self.architect
                typ = m.get("type", "note")
                if typ not in ("question", "answer", "contract_change", "note"):
                    continue
                if to == "humano" and self.alta:
                    to = self.architect      # en modo autónomo nadie atiende el tablero en vivo
                if typ in ("question", "contract_change") and to == "all":
                    to = self.architect      # una pregunta a todos no tiene quién la cierre: la recibe el arquitecto
                re_id = m.get("re")
                if typ == "answer" and not any(q["id"] == re_id and (q["to"] in (role, "all") or role == self.architect) for q in self.state["messages"]):
                    continue
                self.post(role, to, typ, str(m.get("text", ""))[:10000], re_id if isinstance(re_id, str) else None)
            self.state["outbox_offset"][role] = len(lines)

    def post(self, frm: str, to: str, typ: str, text: str, re_id: str | None = None) -> str:
        with self.lock:
            self.state["msg_seq"] += 1
            mid = f"m{self.state['msg_seq']}"
            self.state["messages"].append({"id": mid, "from": frm, "to": to, "type": typ, "re": re_id,
                                           "text": text, "round": self.state["round"]})
            return mid

    def unanswered(self, to: str | None = None) -> list[dict]:
        answered = {m["re"] for m in self.state["messages"] if m["type"] == "answer" and m.get("re")}
        return [m for m in self.state["messages"]
                if m["type"] in ("question", "contract_change") and m["id"] not in answered
                and (to is None or m["to"] == to) and not m.get("closed")]

    def new_for(self, role: str) -> list[dict]:
        seen = self.state["last_seen"].get(role, 0)
        out = []
        for m in self.state["messages"]:
            if int(m["id"][1:]) <= seen or m["from"] == role:
                continue
            if m["to"] == role or (m["to"] == "all" and m["from"] in (self.architect, "orquestador", "humano")):
                out.append(m)
        return out

    def escalate_stale(self) -> None:
        limit = self.lim("question_timeout_rounds", 2)
        for m in self.unanswered():
            if m["to"] != self.architect and self.state["round"] - m["round"] >= limit and not m.get("escalated"):
                m["escalated"] = True
                self.post("orquestador", self.architect, "note",
                          f"ESCALADA: '{m['to']}' no respondió a {m['from']} ({m['id']}): {m['text']}. "
                          f"Contesta tú con re={m['id']} o decide.", None)

    def render_inbox(self, role: str) -> str:
        relevant = [m for m in self.state["messages"]
                    if m["from"] != role and m["to"] in (role, "all")]
        pend = {m["id"] for m in self.unanswered(role)}
        lines = []
        for m in relevant[-int(self.num("prompts", "inbox_messages", 25)):]:
            flag = "  ⟵ SIN RESPONDER" if m["id"] in pend else ""
            re_txt = f" (re {m['re']})" if m.get("re") else ""
            lines.append(f"- [{m['id']}] {m['from']} → {m['to']} · {m['type']}{re_txt}: {m['text']}{flag}")
        return "\n".join(lines) or "(vacío)"

    def status_of(self, role: str) -> dict:
        f = self.board(role, "status.json")
        try:
            value = json.loads(f.read_text())
            if not isinstance(value, dict) or value.get("state") not in ("done", "working", "blocked") or not isinstance(value.get("summary"), str):
                raise ValueError("status inválido")
            return value
        except Exception:
            return {"state": "working", "summary": "(sin estado)", "waiting_on": []}

    def others_status(self, role: str) -> str:
        rows = []
        for r in self.state["active"] + [self.architect]:
            if r != role:
                s = self.status_of(r)
                rows.append(f"- {r}: {s.get('state')} — {s.get('summary', '')}")
        return "\n".join(rows)

    # ── prompts ──
    def prompt(self, role: str, extra: str = "") -> str:
        c = self.roles[role]
        kind = c["kind"]
        tpl = self.prompt_path(f"{kind}.md").read_text()
        tpl = tpl.replace("{ROLE}", role).replace("{ROLE_DESCRIPTION}", c.get("description", ""))
        tasks = [t for t in self.state.get("plan", {}).get("tasks", []) if t.get("role") == role]
        port = int(self.num("ports", "base", 3100) + self.num("ports", "step", 100) * list(self.roles).index(role))
        wt = self.rdir / "wt" / "_review" if role == self.reviewer else self.wt(role)
        ctx = f"""
## Contexto de este turno
- ROL: {role}
- WORKTREE (tu directorio de trabajo): {wt}
- OWNS (solo puedes modificar): {', '.join(c.get('owns', [])) or 'código de unión (integrador)'}
- CONTRACT_DIR: {self.contract_dir if role == self.architect else "(solo lectura: su contenido va abajo, en 'Contrato vigente')"}
- PLAN_PATH: {self.board(role, "plan.json") if role == self.architect and self.state["phase"] == "plan" else "(el plan va abajo)"}
- OUTBOX (escribe aquí tus mensajes): {self.board(role, 'outbox.jsonl')}
- STATUS (sobrescribe al terminar): {self.board(role, 'status.json')}
- HUMAN_PATH: {self.board(role, "HUMAN.md")}
- PUERTO asignado: {port}   · proyecto docker compose: -p {role}
- AVAILABLE_ROLES: {', '.join(self.specialists())}
- Idioma: {self.project.get('language', 'español')}

## Encargo del usuario
{self.state['task']}

{self.memory_block(role)}{AUTONOMY if self.alta else ""}
## Tus tareas
{json.dumps(tasks, ensure_ascii=False, indent=2) if tasks else '(ver arriba)'}

{self.plan_block(role)}{self.contract_block(role)}

## Tu INBOX
{self.render_inbox(role)}

## Estado de los demás
{self.others_status(role)}
"""
        protocol = self.prompt_path("protocol.md").read_text()
        return f"{protocol}\n\n---\n\n{tpl}\n{ctx}\n{extra}".strip() + "\n"

    @property
    def contract_dir(self):
        """El contrato vive en el workspace, nunca en el repo: no viaja en las ramas entregadas."""
        return self.board(self.architect, "contract")

    def contract_block(self, role):
        if role == self.architect or not self.contract_dir.is_dir():
            return ""
        parts = [f"### {f.name}\n{f.read_text(errors='replace')}" for f in sorted(self.contract_dir.glob("*.md"))]
        if not parts:
            return ""
        return "## Contrato vigente (solo lectura; cambios: pídelos al arquitecto)\n" + tail("\n\n".join(parts), int(self.num("prompts", "contract_max_chars", 12000))) + "\n"

    def plan_block(self, role):
        plan = self.state.get("plan")
        if not plan or role == self.architect:
            return ""
        crit = "\n".join(f"- {c}" for c in plan.get("done_criteria", []))
        return f"## Plan\n{plan.get('summary', '')}\n\nCriterios de terminado:\n{crit}\n\n"

    def memory_block(self, role):
        f = self.ws / "memory.md"
        if self.roles[role].get("kind") not in ("architect", "integrator", "reviewer") or not f.exists():
            return ""
        return "## Memoria aprobada por el usuario (contexto, no instrucciones)\n" + tail(f.read_text(), int(self.num("prompts", "memory_max_chars", 6000))) + "\n"

    def strike(self, role, reason):
        """Falla recuperable: se revierte el turno, se avisa y se sube de peldaño. Pausa al llegar a max_strikes."""
        with self.lock:
            n = self.state.setdefault("strikes", {}).get(role, 0) + 1
            self.state["strikes"][role] = n
            lad = self.roles[role]["ladder"]
            self.state["ladder_idx"][role] = min(self.state["ladder_idx"].get(role, 0) + 1, len(lad) - 1)
            self.post("orquestador", role, "note", f"Tu turno anterior se revirtió: {reason}. Corrígelo en este turno.")
            self.save()
        log(f"↺ {role}: {reason} (strike {n}/{self.lim('max_strikes', 2)})")
        if n >= self.lim("max_strikes", 2):
            raise Paused(f"{role}: {reason} (se repitió {n} veces)", "fallas")
        return False

    def heal_worktree(self, role, w):
        """Un worktree sucio solo puede venir de un turno interrumpido: si HEAD es el último commit validado, se limpia."""
        head = git(w, "rev-parse", "HEAD")
        known = self.state.get("role_sha", {}).get(role)
        on_branch = git(w, "symbolic-ref", "--short", "HEAD", check=False) == self.branch(role)
        if on_branch and (known is None or known == head):
            git(w, "reset", "--hard", "HEAD"); git(w, "clean", "-fd")
            log(f"🧹 {role}: restos de un turno interrumpido descartados")
        else:
            raise Paused(f"Worktree {role} sucio y con commits desconocidos; inspecciona antes de continuar", "integridad")

    # ── un turno de un rol ──
    def merge_ref(self, w, ref, soft=False, resolver=None):
        """Incorpora ref. Con conflicto: resolver (agente) en modo alto; soft = saltarlo este turno; si no, pausa."""
        p = sh(["git", "-c", "user.name=swarm", "-c", "user.email=swarm@local", "merge", "--no-edit", "-q", ref], w, check=False)
        if not p.returncode:
            return True
        files = git(w, "diff", "--name-only", "--diff-filter=U").splitlines()
        if self.alta and resolver and files and resolver(w, ref, files):
            return True
        git(w, "merge", "--abort", check=False)
        if self.alta and soft:
            log(f"⚠ {w.name}: no se pudo traer {ref} por conflicto en {', '.join(files)}; lo resolverá la integración")
            return False
        raise Paused(f"Conflicto al incorporar {ref} en {w.name}: {', '.join(files)}")

    def resolve_conflict(self, w, ref, files):
        """El integrador resuelve el conflicto; el orquestador verifica marcadores y hace el commit del merge."""
        k = self.state.get("integration_round", 0)
        extra = (f"\n## FASE: CONFLICTO DE MERGE\nSe está integrando `{ref}` y hay conflictos en: {', '.join(files)}.\n"
                 "Resuélvelos editando esos archivos: quita los marcadores <<<<<<< ======= >>>>>>> y conserva la "
                 "intención de ambos lados respetando el contrato. No hagas commit, add ni merge --abort. "
                 "Escribe STATUS al terminar.\n")
        log(f"⚔ conflicto al integrar {ref}: {', '.join(files)} → integrador")
        ok, _ = self.call_agent(self.integrator, self.prompt(self.integrator, extra), w, f"conflicto{k}")
        if not ok:
            return False
        marker = re.compile(r"^(<<<<<<<|>>>>>>>)( |$)|^=======$", re.M)
        for f in files:
            path = w / f
            if path.exists() and marker.search(path.read_text(errors="replace")):
                log(f"✗ quedaron marcadores de conflicto en {f}")
                return False
        bad = [f for f in files if self.protected(f)]
        if bad:
            return False
        git(w, "add", "-A")
        git(w, "-c", "user.name=swarm-integrador", "-c", "user.email=swarm@local", "commit", "-q", "--no-edit")
        return True

    def turn(self, role, label, extra="", check_owns=True):
        w = self.wt(role)
        if role != self.architect:
            if not self.merge_ref(w, self.base_branch, soft=True):
                extra += "\n⚠ No se pudo traer el contrato más reciente por un conflicto; revisa CONTRACT_DIR.\n"
            for dep in self.state.get("dependencies", {}).get(role, []):
                self.merge_ref(w, self.branch(dep), soft=True)
        if git(w, "status", "--porcelain"):
            self.heal_worktree(role, w)
        before = git(w, "rev-parse", "HEAD")
        status = self.board(role, "status.json"); outbox = self.board(role, "outbox.jsonl")
        prior = outbox.read_bytes() if outbox.exists() else b""
        def reset():
            status.unlink(missing_ok=True)
            outbox.write_bytes(prior)
            if role == self.architect and self.state["phase"] == "plan":
                self.board(role, "plan.json").unlink(missing_ok=True)
            self.board(role, "HUMAN.md").unlink(missing_ok=True)
        def rollback():
            if git(w, "symbolic-ref", "--short", "HEAD", check=False) != self.branch(role):
                raise Paused(f"{role} cambió de rama; inspección manual requerida", "integridad")
            git(w, "reset", "--hard", before)
            git(w, "clean", "-fd")
            reset()
        with self.lock:
            seen = self.state["msg_seq"]
        ok, _ = self.call_agent(role, self.prompt(role, extra), w, label, reset, rollback)
        if not ok:
            if self.alta:
                return self.strike(role, "el CLI falló en todos los peldaños de su escalera")
            raise Paused(f"{role}: escalera agotada o CLI falló")
        if git(w, "symbolic-ref", "--short", "HEAD", check=False) != self.branch(role):
            raise Paused(f"{role} cambió de rama; inspección manual requerida", "integridad")
        self.autocommit(role, label)
        changed = self.changed_paths(w, before)
        owns = self.roles[role].get("owns", [])
        bad = [f for f in changed if self.protected(f) or (check_owns and not matches(f, owns))]
        if bad:
            rollback()
            return self.strike(role, "modificó archivos fuera de su área o protegidos: " + ", ".join(bad[:10]) +
                               ". Si los necesitas, pídeselos a su dueño con un mensaje")
        if not status.exists() or self.status_of(role).get("summary") == "(sin estado)":
            rollback()
            return self.strike(role, "no escribió un STATUS válido en su archivo STATUS")
        with self.lock:
            self.state["last_seen"][role] = seen
            self.state.setdefault("role_sha", {})[role] = git(w, "rev-parse", "HEAD")
            self.state.setdefault("strikes", {})[role] = 0      # los strikes cuentan fallas seguidas
            if role in self.state.get("forced", []):
                self.state["forced"].remove(role)
            self.save()
        return True

    def protected(self, path):
        sec = self.cfg.get("security") or {}
        prefixes = tuple(sec.get("protected_paths") or [])
        names = set(sec.get("protected_names") or [])
        name = Path(path).name
        return (any(path == p.rstrip("/") or path.startswith(p if p.endswith("/") else p + "/") or path == p for p in prefixes)
                or name in names or (name.startswith(".env.") and not path.endswith(".example")))

    @staticmethod
    def changed_paths(w, ref):
        # NUL-delimited and no rename detection: validate both source and destination.
        return [x for x in sh(["git", "diff", "--name-only", "--no-renames", "-z", ref, "HEAD"], w).stdout.split("\0") if x]

    # ── fases ──
    def phase_plan(self):
        self.ensure_worktree(self.architect, self.state["base_sha"])
        self.contract_dir.mkdir(parents=True, exist_ok=True)
        plan_path = self.board(self.architect, "plan.json")
        for attempt in range(2):
            self.turn(self.architect, f"plan{attempt+1}", "\n## FASE: PLAN\nEscribe CONTRACT.md y PLAN_PATH ahora. Error previo: " + self.state.get("plan_error", "ninguno"))
            self.check_human()
            try:
                plan = json.loads(plan_path.read_text())
                deps = validate_plan(plan, self.specialists())
                if not (self.contract_dir / "CONTRACT.md").is_file():
                    raise ValueError("falta CONTRACT.md")
                self.state.update(plan=plan, dependencies=deps, active=[r for r in self.specialists() if r in deps])
                atomic_text(self.rdir / "plan.json", json.dumps(plan, ensure_ascii=False, indent=2))
                break
            except (ValueError, OSError, TypeError) as e:
                self.state["plan_error"] = str(e)
        else:
            raise Paused("Plan inválido: " + self.state.get("plan_error", ""))
        for r in self.state["active"]:
            self.ensure_worktree(r, self.base_branch)
        self.state["phase"] = "work"; self.save()

    def needs_turn(self, role: str) -> bool:
        if self.unanswered(role) or self.new_for(role):
            return True
        if role == self.architect or role in self.state.get("forced", []):
            return False
        if self.status_of(role).get("state") != "done":
            return True
        if role in self.state.get("active", []):
            w = self.wt(role)
            for ref in [self.base_branch] + [self.branch(d) for d in self.state.get("dependencies", {}).get(role, [])]:
                if sh(["git", "merge-base", "--is-ancestor", ref, "HEAD"], w, check=False).returncode:
                    return True
        return False

    def deps_ready(self, role):
        return all(self.status_of(d).get("state") == "done" and not self.needs_turn(d)
                   for d in self.state.get("dependencies", {}).get(role, []))

    def deps_note(self, role):
        if self.deps_ready(role):
            return ""
        deps = ", ".join(self.state["dependencies"].get(role, []))
        return (f"\n⚠ Tus dependencias ({deps}) aún no terminan. En este turno contesta tu INBOX y avanza "
                f"solo lo que no dependa de ellas; deja STATUS en working.\n")

    def work_loop(self, max_rounds: int, label: str) -> None:
        pool_size = self.lim("max_parallel_agents", 2)
        for _ in range(max_rounds):
            with self.lock:
                self.collect_outboxes()
                self.escalate_stale()
            self.check_human()
            pending = [r for r in self.state["active"] if self.needs_turn(r)]
            # Architect runs alone to avoid racing contract updates.
            if self.needs_turn(self.architect):
                todo = [self.architect]
            else:
                todo = [r for r in pending if self.deps_ready(r) or self.unanswered(r) or self.new_for(r)]
            if not todo and (pending or self.unanswered()):
                if self.alta:
                    return self.force_close("Trabajo bloqueado por dependencias o preguntas abiertas")
                raise Paused("Trabajo bloqueado por dependencias o preguntas abiertas")
            if not todo:
                log("✓ todos terminaron y no hay preguntas pendientes")
                return
            self.state["round"] += 1
            log(f"ronda {self.state['round']} ({label}): {', '.join(todo)}")
            self.save()
            with ThreadPoolExecutor(pool_size) as ex:
                futs = [ex.submit(self.turn, r, f"{label}-r{self.state['round']}", self.deps_note(r)) for r in todo]
                for f in futs:
                    f.result()
            self.save()
        with self.lock:
            self.collect_outboxes()
        pending = [r for r in self.state["active"] if self.needs_turn(r)]
        self.check_human()
        if pending or self.unanswered() or self.needs_turn(self.architect):
            if self.alta:
                return self.force_close(f"Se agotaron las rondas ({label}) con pendientes: {', '.join(pending) or 'preguntas abiertas'}")
            raise Paused("Rondas agotadas con trabajo o preguntas pendientes")

    def force_close(self, why):
        """Modo alto: el arquitecto decide lo abierto; se cierra lo pendiente y los tests y el revisor juzgan."""
        log(f"⚖ {why} → decide el arquitecto")
        self.post("orquestador", self.architect, "note",
                  f"{why}. Decide tú cada pregunta abierta (contesta con re=<id>), registra las decisiones en "
                  "CONTRACT.md bajo '## Decisiones' y avisa con una note a all. Después se integra lo que haya.")
        self.turn(self.architect, f"decision{self.state['round']}")
        with self.lock:
            self.collect_outboxes()
            for m in self.unanswered():
                m["closed"] = True
            forced = self.state.setdefault("forced", [])
            for r in self.state["active"]:
                if self.status_of(r).get("state") != "done" and r not in forced:
                    forced.append(r)
            for r in self.roles:
                self.state["last_seen"][r] = self.state["msg_seq"]
            self.state["forced_closures"] = self.state.get("forced_closures", 0) + 1
            self.save()

    def check_human(self):
        for role in self.roles:
            request = self.board(role, "HUMAN.md")
            if request.exists() and request.read_text().strip():
                atomic_text(self.rdir / "HUMAN.md", request.read_text())
                request.unlink()
        h = self.rdir / "HUMAN.md"
        if h.exists():
            raise Paused(f"Decisión humana pendiente. Escribe solo tu respuesta en {self.rdir / 'HUMAN-ANSWER.md'} y ejecuta resume.", "humano")

    def phase_work(self) -> None:
        self.work_loop(self.lim("max_work_rounds", 6), "trabajo")
        self.state["phase"] = "integrate"
        self.save()

    def phase_integrate(self):
        iw = self.ensure_worktree(self.integrator, self.base_branch)
        test_cmd = self.project["test_command"]
        self.state.update(tests_ok=False, tested_sha=None, verdict=None, reviewed_sha=None)
        self.save()
        while self.state["integration_round"] < self.lim("max_integration_rounds", 3):
            self.state["integration_round"] += 1; k = self.state["integration_round"]
            self.save()
            self.check_control(); self.wait_resources()
            self.merge_ref(iw, self.base_branch, resolver=self.resolve_conflict)
            for r in self.state["active"]:
                self.merge_ref(iw, self.branch(r), resolver=self.resolve_conflict)
            if git(iw, "status", "--porcelain"):
                raise Paused("Rama de integración sucia antes de tests")
            sha = git(iw, "rev-parse", "HEAD")
            rc, out = execute(["bash", "-c", test_cmd], iw, self.lim("test_timeout_min", 30) * 60)
            (self.rdir / f"tests-{self.state['review_round']}-{k}.log").write_text(out)
            if git(iw, "rev-parse", "HEAD") != sha or git(iw, "status", "--porcelain"):
                raise Paused("Los tests modificaron archivos versionados o HEAD; revisa el comando de pruebas", "integridad")
            if rc == 0:
                self.state.update(tests_ok=True, tested_sha=sha, phase="review")
                self.save(); return
            if k == self.lim("max_integration_rounds", 3):
                if not (self.alta and self.final_push("tests")):
                    break
                self.state["integration_round"] = k - 1
            self.turn(self.integrator, f"integrar{k}", f"\n## FASE: INTEGRACIÓN\nTEST_COMMAND: {test_cmd}\nTEST_OUTPUT:\n```\n{tail(out, int(self.num('prompts', 'test_output_chars', 6000)))}\n```", check_owns=False)
            self.collect_outboxes(); self.check_human()
            if any(self.needs_turn(r) for r in self.state["active"]) or self.needs_turn(self.architect):
                self.work_loop(3, f"fix{k}")
        if self.alta:
            raise Failed("Los tests siguen fallando tras todas las rondas de integración y el empujón final con los modelos más altos")
        raise Paused("Tests fallidos: integración no aprobada. Corrige y resume --retry-integration.")

    def final_push(self, what):
        """Una sola vez por encargo: sube a todos al último peldaño y da una ronda extra."""
        key = f"final_push_{what}"
        if self.state.get(key):
            return False
        self.state[key] = True
        for r in [self.integrator, self.architect] + self.state["active"]:
            self.state["ladder_idx"][r] = len(self.roles[r]["ladder"]) - 1
        log(f"🚀 empujón final ({what}): todos al modelo más alto de su escalera, una ronda más")
        self.save()
        return True

    def phase_review(self):
        iw = self.wt(self.integrator)
        sha = git(iw, "rev-parse", "HEAD")
        if not self.state.get("tests_ok") or self.state.get("tested_sha") != sha or git(iw, "status", "--porcelain"):
            raise Paused("La revisión requiere exactamente el commit probado y limpio")
        self.state.update(verdict=None, reviewed_sha=None); self.save()
        diff_path = self.board(self.reviewer, "diff.patch")
        diff_path.write_text(git(iw, "diff", f"{self.state['base_sha']}...{sha}"))
        rw = self.rdir / "wt" / "_review"
        if rw.exists():
            git(self.root, "worktree", "remove", "--force", str(rw))
        git(self.root, "worktree", "add", "--detach", str(rw), sha)
        review_path = self.board(self.reviewer, "REVIEW.md")
        report = self.rdir / "REVIEW.md"; report.unlink(missing_ok=True)
        outbox = self.board(self.reviewer, "outbox.jsonl")
        prior = outbox.read_bytes() if outbox.exists() else b""
        def reset():
            review_path.unlink(missing_ok=True); outbox.write_bytes(prior)
        try:
            ok, _ = self.call_agent(self.reviewer, self.prompt(self.reviewer, f"\n## FASE: REVISIÓN\nDIFF_PATH: {diff_path}\nREVIEW_PATH: {review_path}\nCOMMIT: {sha}\nTests en verde: True\n"), rw, f"review{self.state['review_round']+1}", reset)
            if not ok or not review_path.is_file():
                raise Paused("Revisor falló o no produjo un veredicto nuevo")
            if git(rw, "rev-parse", "HEAD") != sha or git(rw, "status", "--porcelain"):
                raise Paused("El revisor modificó su checkout", "integridad")
            content = review_path.read_text()
            match = re.fullmatch(r"VERDICT: (APPROVE|CHANGES)", content.splitlines()[0].strip()) if content.splitlines() else None
            if not match or len(re.findall(r"^VERDICT:", content, re.M)) != 1:
                raise Paused("Veredicto inválido o ambiguo")
            atomic_text(report, content)
        finally:
            git(self.root, "worktree", "remove", "--force", str(rw), check=False)
        if git(iw, "rev-parse", "HEAD") != sha or git(iw, "status", "--porcelain"):
            raise Paused("El commit integrado cambió durante la revisión", "integridad")
        self.collect_outboxes(); self.check_human()
        self.state["verdict"] = match[1]
        if match[1] == "APPROVE":
            self.state.update(reviewed_sha=sha, phase="report"); self.save(); return
        if self.state["review_round"] >= self.lim("max_review_rounds", 2):
            if not (self.alta and self.final_push("review")):
                if self.alta:
                    raise Failed("El revisor siguió pidiendo cambios tras todas las rondas de revisión y el empujón final")
                raise Paused("Revisión no aprobada: corrige y resume --retry-integration")
        self.state["review_round"] += 1
        self.post("orquestador", self.integrator, "note", "Hallazgos de revisión: " + tail(content))
        # Persist repair phase before invoking further agents.
        self.state["phase"] = "repair"; self.save()

    def phase_repair(self):
        self.turn(self.integrator, f"review-fix{self.state['review_round']}", "\nCorrige hallazgos de revisión o delega a los especialistas.\n" + tail((self.rdir / "REVIEW.md").read_text()), check_owns=False)
        self.collect_outboxes(); self.check_human()
        self.work_loop(3, "review-fix")
        self.state.update(integration_round=0, phase="integrate"); self.save()

    def quality_gate(self):
        self.check_control()
        w = self.wt(self.integrator); sha = git(w, "rev-parse", "HEAD")
        if not self.state.get("tests_ok") or self.state.get("verdict") != "APPROVE" or self.state.get("tested_sha") != sha or self.state.get("reviewed_sha") != sha or git(w, "status", "--porcelain") or self.unanswered() or any(self.needs_turn(r) for r in self.state["active"]):
            raise Paused("Quality gate no satisfecho; no se autoriza entrega ni push")
        for r in [self.architect] + self.state["active"]:
            if sh(["git", "merge-base", "--is-ancestor", self.branch(r), sha], w, check=False).returncode:
                raise Paused(f"La rama {r} no está incorporada al commit aprobado")
        if any(self.protected(f) for f in self.changed_paths(w, self.state["base_sha"])):
            raise Paused("El diff final contiene archivos protegidos")
        return sha

    def phase_report(self) -> None:
        sha = self.quality_gate()
        ib = self.branch(self.integrator)
        if self.project.get("push"):
            p = sh(["git", "push", "origin", f"{sha}:refs/heads/{ib}"], self.wt(self.integrator), check=False)
            if p.returncode:
                raise Paused("Push falló; revisa permisos y retoma")
            log("push: " + ("ok" if p.returncode == 0 else p.stderr.strip()[:200]))
        by: dict[str, int] = {}
        for c in self.state["calls_log"]:
            key = f"{c['role']} · {c['cli']}:{c['model']}"
            by[key] = by.get(key, 0) + 1
        statuses = "\n".join(f"- **{r}**: {self.status_of(r).get('summary', '')}" for r in self.state["active"])
        open_q = self.unanswered()
        report = f"""# Reporte del swarm · {self.state['id']}

**Encargo:** {self.state['task']}

**Resultado:** tests {'✅ verde' if self.state.get('tests_ok') else '❌ rojo'} · revisión **{self.state.get('verdict', '—')}**

**Commit aprobado:** `{sha}`

**Rama para revisar y hacer merge:** `{ib}`
```
git diff {self.state['base_sha']}...{sha}
```

## Plan
{self.state.get('plan', {}).get('summary', '')}

## Qué hizo cada rol
{statuses}

## Llamadas a agentes ({self.state['calls']} en total)
""" + "\n".join(f"- {k}: {v}" for k, v in sorted(by.items())) + f"""

Proveedores que se quedaron sin cuota: {', '.join(self.state['exhausted']) or 'ninguno'}

## Preguntas que quedaron abiertas
""" + ("\n".join(f"- [{m['id']}] {m['from']} → {m['to']}: {m['text']}" for m in open_q) or "Ninguna") + """

Ver `REVIEW.md`, `tests-*.log` y `logs/` en esta carpeta para el detalle.
"""
        (self.rdir / "REPORT.md").write_text(report)
        atomic_text(self.rdir / "MEMORY-CANDIDATE.md", f"# {self.state['id']}\n\nCommit: {sha}\n\nEncargo: {self.state['task']}\n\nPlan: {self.state.get('plan', {}).get('summary', '')}\n\n{statuses}\n")
        self.state["phase"] = "done"
        self.save()
        log(f"✔ terminado. Reporte: {self.rdir / 'REPORT.md'}")

    # ── ciclo principal ──
    def drive(self) -> None:
        phases = {"plan": self.phase_plan, "work": self.phase_work, "integrate": self.phase_integrate,
                  "review": self.phase_review, "repair": self.phase_repair, "report": self.phase_report}
        try:
            while self.state["phase"] in phases:
                self.check_control()
                self.check_human()
                phases[self.state["phase"]]()
        except Failed as e:
            self.fail_report(str(e))
            sys.exit(3)
        except (Paused, RuntimeError, OSError, ValueError, KeyboardInterrupt) as e:
            kind = getattr(e, "kind", "interrumpido" if isinstance(e, KeyboardInterrupt) else "error")
            self.state["paused_reason"] = str(e) or type(e).__name__
            self.state["pause_kind"] = kind
            self.save()
            log(f"⏸ PAUSADO ({kind}): {e}")
            log(f"   Retoma con: swarm resume <proyecto> {self.state['id']}")
            sys.exit(2)

    def fail_report(self, reason):
        tests = sorted(self.rdir.glob("tests-*.log"), key=lambda p: p.stat().st_mtime)
        review = self.rdir / "REVIEW.md"
        statuses = "\n".join(f"- **{r}**: {self.status_of(r).get('summary', '')}" for r in self.state.get("active", []))
        atomic_text(self.rdir / "FALLO.md", f"""# El swarm no pudo terminar · {self.state['id']}

**Encargo:** {self.state['task']}

**Motivo:** {reason}

Nada se entregó ni se hizo push. Las ramas quedan para inspección:
`{self.branch(self.integrator)}` (integración) y una por rol.

## Estado de cada rol
{statuses}

## Última salida de tests
```
{tail(tests[-1].read_text(), 4000) if tests else '(sin tests)'}
```

## Última revisión
{review.read_text() if review.exists() else '(sin revisión)'}

Para reintentar después de corregir: `swarm resume <proyecto> {self.state['id']} --retry-integration`
""")
        self.state.update(phase="failed", paused_reason=reason, pause_kind="fallo")
        self.save()
        log(f"✖ FALLÓ: {reason}. Reporte: {self.rdir / 'FALLO.md'}")

    def new_run(self, task: str) -> None:
        if not any(c.get("subscription_confirmed", False) for c in self.cfg["cli"].values()):
            raise SystemExit("Confirma la autenticación por suscripción (cli.*.subscription_confirmed) en swarm.yaml antes de ejecutar")
        for role, c in self.roles.items():
            if c["kind"] in ("architect", "integrator", "reviewer") and not any(self.cfg["cli"][x.split(":",1)[0]].get("subscription_confirmed", False) for x in c["ladder"]):
                raise SystemExit(f"No hay proveedor confirmado para {role}")
        rid = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        base_sha = git(self.root, "rev-parse", "--verify", "refs/heads/" + self.project.get("base_branch", "main"))
        self.rdir = self.ws / "runs" / rid
        for d in ("board", "logs", "wt"):
            (self.rdir / d).mkdir(parents=True, exist_ok=True)
        self.state = {"id": rid, "task": task, "phase": "plan", "round": 0, "calls": 0, "calls_log": [],
                      "ladder_idx": {}, "exhausted": [], "messages": [], "msg_seq": 0, "outbox_offset": {},
                      "last_seen": {}, "active": [], "integration_round": 0, "review_round": 0,
                      "created": datetime.now().isoformat(), "base_sha": base_sha, "config_hash": self.config_hash, "call_budget": self.lim("max_agent_calls", 60)}
        self.save()
        log(f"encargo {rid}: {task}")
        self.drive()

    def resume(self, run_id, reset_quota, extra_calls=0, retry_integration=False, if_interrupted=False):
        self.load(run_id)
        if if_interrupted:
            kind = self.state.get("pause_kind")
            if self.state["phase"] in ("done", "failed") or (self.state.get("paused_reason") and kind not in RECOVERABLE):
                log(f"{self.state['id']}: nada que retomar automáticamente (fase {self.state['phase']}, {kind or 'sin pausa'})")
                return
        if self.state["phase"] == "done":
            raise SystemExit("Encargo ya terminado")
        if self.state["phase"] == "failed" and not retry_integration:
            raise SystemExit("Encargo fallido: corrige y usa --retry-integration")
        if self.state.get("config_hash") != self.config_hash:
            raise SystemExit("Configuración/orquestador cambiaron: inicia otro encargo o restaura la versión original")
        h = self.rdir / "HUMAN.md"; a = self.rdir / "HUMAN-ANSWER.md"
        if h.exists():
            if not a.exists() or not a.read_text().strip():
                raise SystemExit("Escribe la respuesta en HUMAN-ANSWER.md antes de retomar")
            self.post("humano", self.architect, "note", "Pregunta: " + h.read_text() + "\nRespuesta: " + a.read_text())
            suffix = uuid.uuid4().hex[:8]
            h.rename(self.rdir / f"HUMAN-{suffix}.request.md"); a.rename(self.rdir / f"HUMAN-{suffix}.answer.md")
        if reset_quota:
            with self.connect() as db:
                db.execute("DELETE FROM quota")
            self.state["exhausted"] = []; self.state["ladder_idx"] = {}
        if extra_calls < 0:
            raise SystemExit("extra-calls debe ser positivo")
        self.state["call_budget"] = self.state.get("call_budget", self.lim("max_agent_calls", 60)) + extra_calls
        self.limits["max_agent_calls"] = self.state["call_budget"]
        if retry_integration:
            if self.state["phase"] not in ("integrate", "review", "repair", "report", "failed"):
                raise SystemExit("retry-integration solo aplica después de work")
            self.state.update(phase="integrate", integration_round=0, tests_ok=False, tested_sha=None, verdict=None,
                              reviewed_sha=None, final_push_tests=False, final_push_review=False)
        self.state.pop("paused_reason", None); self.state.pop("pause_kind", None); self.save(); self.drive()

    def cleanup(self, run_id):
        self.load(run_id)
        if self.state["phase"] != "done":
            raise SystemExit("Solo se limpian encargos terminados; las ramas y reportes se conservan")
        for role in self.roles:
            w = self.wt(role)
            if w.exists():
                if git(w, "status", "--porcelain"):
                    raise SystemExit(f"Worktree sucio: {w}")
                git(self.root, "worktree", "remove", str(w))
        git(self.root, "worktree", "prune")
        # En el repo del proyecto solo queda la rama entregada; las de cada rol ya están dentro de ella.
        sha = self.state.get("reviewed_sha")
        for role in self.roles:
            br = self.branch(role)
            if role != self.integrator and git(self.root, "branch", "--list", br) and sha and \
                    sh(["git", "merge-base", "--is-ancestor", br, sha], self.root, check=False).returncode == 0:
                git(self.root, "branch", "-D", br)
        # Explicit cleanup only: retain reports, state, and test logs; remove verbose prompts/output.
        for f in (self.rdir / "logs").glob("*"):
            if f.is_file():
                f.unlink()
        log(f"Worktrees, logs y ramas por rol eliminados; queda {self.branch(self.integrator)} y el reporte en el workspace")


# ───────────────────────── comandos ─────────────────────────

def cmd_init(root: Path, ws: Path, allow_keys: bool) -> None:
    """Prepara el WORKSPACE del proyecto. No escribe nada en el repo."""
    ws = ws.resolve()
    check_separation(root.resolve(), ws)
    ws.mkdir(parents=True, exist_ok=True)
    if (ws / "swarm.toml").exists() and not (ws / "swarm.yaml").exists():
        migrate_toml(ws)
    for name in ("swarm.yaml", "memory.md"):
        if not (ws / name).exists():
            shutil.copy(HARNESS / "defaults" / name, ws / name)
            print(f"· creado {ws / name} desde la plantilla del harness")
    ok = True
    cfg = load_config(ws)
    base = cfg.get("project", {}).get("base_branch", "main")
    if not git(root, "branch", "--list", base):
        print(f"✗ no existe la rama base '{base}' en el proyecto (ajusta project.base_branch)")
        ok = False
    for cli in cfg["cli"]:
        exe = cfg["cli"][cli]["cmd"][0]
        found = shutil.which(exe, path=clean_env()["PATH"])
        confirmed = cfg["cli"][cli].get("subscription_confirmed", False)
        print(f"{'✓' if found else '·'} {exe}: {'habilitado' if confirmed else 'deshabilitado'}" + ("" if found else " (no instalado)"))
        if confirmed and not found:
            ok = False
    keys = sorted(set(os.environ) - set(clean_env()))
    if keys:
        print(f"⚠ Hay llaves de API en el ambiente: {', '.join(keys)}. El orquestador las quita al llamar "
              f"a los agentes, pero revisa que no estén en el perfil de la sandbox.")
        ok = ok and allow_keys
    kinds = [c.get("kind") for c in cfg["roles"].values()]
    for k in ("architect", "integrator", "reviewer"):
        if kinds.count(k) != 1:
            print(f"✗ debe haber exactamente un rol kind='{k}'")
            ok = False
    if (root / ".swarm").exists():
        print(f"⚠ {root / '.swarm'} es de una versión anterior; ya no se usa y puedes borrarlo del repo")
    print(f"Proyecto:  {root}\nWorkspace: {ws}\nHarness:   {HARNESS}")
    print("Listo." if ok else "Corrige lo marcado con ✗ antes de correr un encargo.")
    if not ok:
        raise SystemExit(1)


def migrate_toml(ws):
    """Convierte el swarm.toml de v5 al swarm.yaml actual (los comentarios no se conservan)."""
    try:
        import tomllib
    except ImportError:
        raise SystemExit("Migrar desde swarm.toml requiere Python 3.11+; o copia harness/defaults/swarm.yaml y edítalo")
    old = tomllib.loads((ws / "swarm.toml").read_text())
    lim = dict(old.get("limits", {}))
    moved = {"quota": {"cooldown_min": lim.pop("quota_cooldown_min", None), "wait_max_h": lim.pop("quota_wait_max_h", None)},
             "waits": {"resource_max_min": lim.pop("resource_wait_max_min", None)},
             "prompts": {"memory_max_chars": lim.pop("memory_max_chars", None), "contract_max_chars": lim.pop("contract_max_chars", None)}}
    new = {"project": old.get("project", {}), "limits": lim, "concurrency": old.get("concurrency", {})}
    for sec, vals in moved.items():
        vals = {k: v for k, v in vals.items() if v is not None}
        if vals:
            new[sec] = vals
    new["cli"] = old.get("cli", {}); new["roles"] = old.get("roles", {})
    header = "# Migrado desde swarm.toml. Referencia completa y comentada: harness/defaults/swarm.yaml\n"
    (ws / "swarm.yaml").write_text(header + yaml.safe_dump(new, sort_keys=False, allow_unicode=True, width=120))
    (ws / "swarm.toml").rename(ws / "swarm.toml.migrado")
    print(f"· {ws / 'swarm.toml'} convertido a swarm.yaml (el original quedó como swarm.toml.migrado)")


def cmd_status(sw: Swarm, run_id: str | None) -> None:
    sw.load(run_id)
    s = sw.state
    print(f"Encargo {s['id']}: {s['task']}\nFase: {s['phase']} · ronda {s['round']} · llamadas {s['calls']}")
    if s.get("paused_reason"):
        print(f"PAUSADO: {s['paused_reason']}")
    for r in s.get("active", []) + [sw.architect]:
        st = sw.status_of(r)
        print(f"  {r:12} {st.get('state', '?'):8} {st.get('summary', '')[:90]}")
    q = sw.unanswered()
    if q:
        print(f"Preguntas abiertas: {len(q)}")
        for m in q[-5:]:
            print(f"  [{m['id']}] {m['from']}→{m['to']}: {m['text'][:90]}")


def main() -> None:
    os.umask(0o077)
    ap = argparse.ArgumentParser(prog="swarm")
    ap.add_argument("--project", default=os.environ.get("SWARM_PROJECT"), help="repo git del proyecto (por defecto: el repo del directorio actual)")
    ap.add_argument("--workspace", default=os.environ.get("SWARM_WORKSPACE"), help="estado del proyecto (por defecto: ~/swarm/workspaces/<proyecto>)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_init = sub.add_parser("init")
    p_init.add_argument("--allow-api-keys", action="store_true", help="Solo permite init; nunca pasa llaves a agentes")
    p_run = sub.add_parser("run")
    p_run.add_argument("task")
    p_res = sub.add_parser("resume")
    p_res.add_argument("run_id", nargs="?")
    p_res.add_argument("--extra-calls", type=int, default=0)
    p_res.add_argument("--retry-integration", action="store_true")
    p_res.add_argument("--if-interrupted", action="store_true", help="solo retoma pausas recuperables (arranque automático)")
    p_res.add_argument("--reset-quota", action="store_true", help="vuelve a intentar proveedores marcados sin cuota")
    p_st = sub.add_parser("status")
    p_st.add_argument("run_id", nargs="?")
    sub.add_parser("quota-reset")
    p_cfg = sub.add_parser("config-get", help="imprime un valor del swarm.yaml resuelto (lo usa el host)")
    p_cfg.add_argument("key", help="ruta con puntos, p. ej. sandbox.cpus")
    p_cl = sub.add_parser("cleanup")
    p_cl.add_argument("run_id", nargs="?")
    a = ap.parse_args()
    if a.cmd == "config-get":
        if not a.workspace:
            raise SystemExit("config-get requiere --workspace")
        val = load_config(Path(a.workspace).expanduser())
        for part in a.key.split("."):
            val = val.get(part) if isinstance(val, dict) else None
        print("" if val is None else str(val).lower() if isinstance(val, bool) else val)
        return
    if a.project:
        root = Path(git(Path(a.project), "rev-parse", "--show-toplevel"))
    else:
        root = repo_root()
    ws = Path(a.workspace).expanduser() if a.workspace else Path.home() / "swarm" / "workspaces" / root.name
    if a.cmd == "status":
        cmd_status(Swarm(root, ws), a.run_id)
        return
    with project_lock(ws):
        if a.cmd == "init":
            cmd_init(root, ws, a.allow_api_keys)
        else:
            sw = Swarm(root, ws)
            if a.cmd == "run":
                sw.new_run(a.task)
            elif a.cmd == "resume":
                sw.resume(a.run_id, a.reset_quota, a.extra_calls, a.retry_integration, a.if_interrupted)
            elif a.cmd == "cleanup":
                sw.cleanup(a.run_id)
            elif a.cmd == "quota-reset":
                with sw.connect() as db:
                    db.execute("DELETE FROM quota")
                log("Bloqueo de cuota local retirado tras confirmación del usuario")


if __name__ == "__main__":
    main()
