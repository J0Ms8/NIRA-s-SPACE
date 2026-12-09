#!/usr/bin/env python3
"""NIRA SPACE — Local Development & Integration Test Runner.

Single entry point for starting, verifying, and cleanly stopping the local
NIRA SPACE development stack defined in ``infra/docker-compose.yml``.
Uses only the Python standard library and never alters production configs,
volumes, databases, or pre-existing running services.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent
COMPOSE_FILE = REPO_ROOT / "infra" / "docker-compose.yml"
ENV_FILE = REPO_ROOT / ".env.development"
BACKEND_DOCKERFILE = REPO_ROOT / "backend" / "Dockerfile"
FRONTEND_DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
ALEMBIC_INI = REPO_ROOT / "backend" / "alembic.ini"
ALEMBIC_VERSIONS_DIR = REPO_ROOT / "backend" / "alembic" / "versions"
STATE_FILE = REPO_ROOT / "tmp" / "prueba_runner_state.json"

INFRA_SERVICES: tuple[str, ...] = ("postgres", "redis", "minio")
APP_SERVICES: tuple[str, ...] = ("backend", "frontend")
ORDERED_SERVICES: tuple[str, ...] = INFRA_SERVICES + APP_SERVICES

REQUIRED_ENV_VARS: tuple[str, ...] = (
    "ENVIRONMENT",
    "JWT_SECRET_KEY",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "MINIO_ROOT_USER",
    "MINIO_ROOT_PASSWORD",
    "NEXT_PUBLIC_API_BASE_URL",
)

MIN_PYTHON = (3, 10)
DEFAULT_WAIT_TIMEOUT_SEC = 180.0
POLL_INTERVAL_SEC = 2.0


@dataclass
class ServiceRuntimeStatus:
    service: str
    container_name: str
    state: str
    health: str
    status_text: str


@dataclass
class ResolvedEndpoints:
    frontend_url: str
    backend_url: str
    api_docs_url: str
    minio_api_url: str
    minio_console_url: str
    postgres_host: str
    postgres_port: int
    redis_host: str
    redis_port: int
    services_present: list[str] = field(default_factory=list)


@dataclass
class PreflightResult:
    python_version: str
    docker_version: str
    docker_server_version: str
    compose_version: str
    env_vars: dict[str, str]
    warnings: list[str]
    endpoints: ResolvedEndpoints


class RunnerError(RuntimeError):
    """Raised when a prerequisite, startup step, or healthcheck fails."""


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(Exception):
                reconfigure(encoding="utf-8", errors="replace")


def _log(level: str, message: str) -> None:
    print(f"[{level}] {message}", flush=True)


def _compose_base_cmd() -> list[str]:
    return [
        "docker",
        "compose",
        "-f",
        str(COMPOSE_FILE),
        "--env-file",
        str(ENV_FILE),
    ]


def _run_cmd(
    cmd: list[str],
    *,
    timeout: float | None = 30.0,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=capture,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RunnerError(f"Comando no encontrado: '{cmd[0]}'") from exc
    except subprocess.TimeoutExpired as exc:
        raise RunnerError(
            f"Tiempo de espera agotado ejecutando: {' '.join(cmd)}"
        ) from exc


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and (
            (val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")
        ):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _format_http_url(host_ip: str | None, port: str | int, path: str = "") -> str:
    host = (
        "localhost"
        if not host_ip or host_ip in ("0.0.0.0", "127.0.0.1", "::")
        else host_ip
    )
    suffix = path if (not path or path.startswith("/")) else f"/{path}"
    return f"http://{host}:{port}{suffix}"


def _extract_published_port(
    service_cfg: dict[str, Any], target_port: int
) -> tuple[str, int] | None:
    for mapping in service_cfg.get("ports") or []:
        if not isinstance(mapping, dict):
            continue
        target = mapping.get("target")
        published = mapping.get("published")
        if str(target) == str(target_port) and published is not None:
            host_ip = str(mapping.get("host_ip") or "127.0.0.1")
            return host_ip, int(published)
    return None


def _resolve_endpoints(compose_cfg: dict[str, Any]) -> ResolvedEndpoints:
    services = compose_cfg.get("services") or {}
    missing = [svc for svc in ORDERED_SERVICES if svc not in services]
    if missing:
        raise RunnerError(
            f"infra/docker-compose.yml no contiene los servicios esperados: {', '.join(missing)}"
        )

    fe_port = _extract_published_port(services["frontend"], 3000) or ("127.0.0.1", 3000)
    be_port = _extract_published_port(services["backend"], 8000) or ("127.0.0.1", 8000)
    pg_port = _extract_published_port(services["postgres"], 5432) or ("127.0.0.1", 5433)
    rd_port = _extract_published_port(services["redis"], 6379) or ("127.0.0.1", 6379)
    minio_api_port = _extract_published_port(services["minio"], 9000) or ("127.0.0.1", 9000)
    minio_console_port = _extract_published_port(services["minio"], 9001) or ("127.0.0.1", 9001)

    backend_url = _format_http_url(be_port[0], be_port[1])
    frontend_url = _format_http_url(fe_port[0], fe_port[1])
    minio_api_url = _format_http_url(minio_api_port[0], minio_api_port[1])
    minio_console_url = _format_http_url(minio_console_port[0], minio_console_port[1])

    return ResolvedEndpoints(
        frontend_url=frontend_url,
        backend_url=backend_url,
        api_docs_url=f"{backend_url}/docs",
        minio_api_url=minio_api_url,
        minio_console_url=minio_console_url,
        postgres_host="localhost" if pg_port[0] in ("0.0.0.0", "127.0.0.1") else pg_port[0],
        postgres_port=pg_port[1],
        redis_host="localhost" if rd_port[0] in ("0.0.0.0", "127.0.0.1") else rd_port[0],
        redis_port=rd_port[1],
        services_present=list(services.keys()),
    )


def run_preflight_checks() -> PreflightResult:
    """Validate Python, Docker, Docker Compose, config files, env vars, and ports."""
    if sys.version_info < MIN_PYTHON:
        raise RunnerError(
            f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ requerido; detectado {sys.version.split()[0]}"
        )
    py_ver = sys.version.split()[0]

    required_files = [
        ("Docker Compose dev", COMPOSE_FILE),
        ("Archivo .env.development", ENV_FILE),
        ("Backend Dockerfile", BACKEND_DOCKERFILE),
        ("Frontend Dockerfile", FRONTEND_DOCKERFILE),
        ("Alembic config", ALEMBIC_INI),
    ]
    for label, path in required_files:
        if not path.is_file():
            hint = (
                " Copia .env.development.example a .env.development."
                if path == ENV_FILE
                else ""
            )
            raise RunnerError(f"Falta archivo requerido ({label}): {path}.{hint}")

    env_vars = _parse_env_file(ENV_FILE)
    warnings: list[str] = []
    missing_vars = [k for k in REQUIRED_ENV_VARS if not env_vars.get(k, "").strip()]
    if missing_vars:
        raise RunnerError(
            "Variables de entorno faltantes o vacias en .env.development: "
            + ", ".join(missing_vars)
        )
    for key in REQUIRED_ENV_VARS:
        if env_vars[key].strip().upper().startswith("CHANGE_ME"):
            warnings.append(
                f"La variable {key} usa un marcador CHANGE_ME en .env.development; "
                "reemplazala antes de compartir o exponer el entorno."
            )

    docker_cli = _run_cmd(["docker", "--version"])
    if docker_cli.returncode != 0:
        raise RunnerError(
            "Docker CLI no responde correctamente: "
            + (docker_cli.stderr.strip() or docker_cli.stdout.strip())
        )
    docker_version = docker_cli.stdout.strip()

    docker_daemon = _run_cmd(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=15.0)
    if docker_daemon.returncode != 0:
        detail = docker_daemon.stderr.strip() or docker_daemon.stdout.strip()
        raise RunnerError(
            "El daemon de Docker no esta ejecutandose o no es accesible. "
            f"Inicia Docker Desktop / dockerd e intentalo de nuevo. Detalle: {detail}"
        )
    docker_server_version = docker_daemon.stdout.strip()

    compose_res = _run_cmd(["docker", "compose", "version"])
    if compose_res.returncode != 0:
        raise RunnerError(
            "Docker Compose v2 (`docker compose`) no esta disponible: "
            + (compose_res.stderr.strip() or compose_res.stdout.strip())
        )
    compose_version = compose_res.stdout.strip()

    cfg_res = _run_cmd(_compose_base_cmd() + ["config", "--format", "json"], timeout=20.0)
    if cfg_res.returncode != 0:
        raise RunnerError(
            "La configuracion de infra/docker-compose.yml no es valida: "
            + (cfg_res.stderr.strip() or cfg_res.stdout.strip())
        )
    try:
        compose_cfg = json.loads(cfg_res.stdout)
    except json.JSONDecodeError as exc:
        raise RunnerError(
            f"No se pudo interpretar `docker compose config --format json`: {exc}"
        ) from exc

    endpoints = _resolve_endpoints(compose_cfg)
    return PreflightResult(
        python_version=py_ver,
        docker_version=docker_version,
        docker_server_version=docker_server_version,
        compose_version=compose_version,
        env_vars=env_vars,
        warnings=warnings,
        endpoints=endpoints,
    )


def inspect_compose_services() -> dict[str, ServiceRuntimeStatus]:
    """Query `docker compose ps` status for all services in the dev stack."""
    res = _run_cmd(_compose_base_cmd() + ["ps", "--all", "--format", "json"], timeout=20.0)
    if res.returncode != 0:
        raise RunnerError(
            "No se pudo consultar el estado de contenedores Compose: "
            + (res.stderr.strip() or res.stdout.strip())
        )
    raw = res.stdout.strip()
    if not raw:
        return {}

    entries: list[dict[str, Any]] = []
    if raw.startswith("["):
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            entries = [e for e in parsed if isinstance(e, dict)]
    else:
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                entries.append(item)

    statuses: dict[str, ServiceRuntimeStatus] = {}
    for entry in entries:
        svc = str(entry.get("Service") or "").strip()
        if not svc:
            continue
        statuses[svc] = ServiceRuntimeStatus(
            service=svc,
            container_name=str(entry.get("Name") or entry.get("Names") or svc),
            state=str(entry.get("State") or "").lower(),
            health=str(entry.get("Health") or "").lower(),
            status_text=str(entry.get("Status") or ""),
        )
    return statuses


def _load_state() -> dict[str, Any]:
    if not STATE_FILE.is_file():
        return {"managed_services": []}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("managed_services"), list):
            return data
    except Exception:
        pass
    return {"managed_services": []}


def _save_state(managed_services: list[str], pre_existing: list[str]) -> None:
    clean_managed = [s for s in ORDERED_SERVICES if s in managed_services and s not in pre_existing]
    if not clean_managed:
        _clear_state()
        return
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "compose_file": str(COMPOSE_FILE),
        "env_file": str(ENV_FILE),
        "managed_services": clean_managed,
        "pre_existing_services": [s for s in ORDERED_SERVICES if s in pre_existing],
        "pid": os.getpid(),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    STATE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _clear_state() -> None:
    if STATE_FILE.is_file():
        with contextlib.suppress(OSError):
            STATE_FILE.unlink()


def _http_get_status(url: str, timeout: float = 5.0) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return exc.code, body
    except Exception as exc:
        return 0, str(exc)


def _wait_for_service_health(
    service: str,
    probe_fn: Any,
    *,
    timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
) -> None:
    deadline = time.monotonic() + timeout
    last_reason = "sin respuesta"
    while time.monotonic() < deadline:
        statuses = inspect_compose_services()
        st = statuses.get(service)
        if st is None or st.state != "running":
            last_reason = (
                f"estado actual: {st.state if st else 'no creado'}"
                f"{f' ({st.status_text})' if st and st.status_text else ''}"
            )
            time.sleep(POLL_INTERVAL_SEC)
            continue

        if st.health and st.health != "healthy":
            last_reason = f"Docker health={st.health} ({st.status_text})"
            time.sleep(POLL_INTERVAL_SEC)
            continue

        ok, detail = probe_fn()
        if ok:
            return
        last_reason = detail
        time.sleep(POLL_INTERVAL_SEC)

    raise RunnerError(
        f"Tiempo de espera agotado esperando disponibilidad real de '{service}': {last_reason}"
    )


def _probe_postgres(env_vars: dict[str, str]) -> tuple[bool, str]:
    pg_user = env_vars["POSTGRES_USER"]
    pg_db = env_vars["POSTGRES_DB"]
    ready = _run_cmd(
        _compose_base_cmd() + ["exec", "-T", "postgres", "pg_isready", "-U", pg_user, "-d", pg_db],
        timeout=10.0,
    )
    if ready.returncode != 0:
        return False, ready.stderr.strip() or ready.stdout.strip() or "pg_isready fallo"
    query = _run_cmd(
        _compose_base_cmd()
        + ["exec", "-T", "postgres", "psql", "-U", pg_user, "-d", pg_db, "-tAc", "SELECT 1;"],
        timeout=10.0,
    )
    if query.returncode != 0 or query.stdout.strip() != "1":
        return False, f"SELECT 1 fallo: {query.stderr.strip() or query.stdout.strip()}"
    return True, "PostgreSQL listo"


def _probe_redis(env_vars: dict[str, str]) -> tuple[bool, str]:
    rd_pass = env_vars["REDIS_PASSWORD"]
    ping = _run_cmd(
        _compose_base_cmd()
        + ["exec", "-T", "redis", "redis-cli", "-a", rd_pass, "--no-auth-warning", "ping"],
        timeout=10.0,
    )
    if ping.returncode != 0 or "PONG" not in ping.stdout:
        return False, ping.stderr.strip() or ping.stdout.strip() or "redis-cli ping fallo"
    return True, "Redis PONG"


def _probe_minio(minio_api_url: str) -> tuple[bool, str]:
    code, body = _http_get_status(f"{minio_api_url}/minio/health/live", timeout=4.0)
    if code == 200:
        return True, "MinIO /minio/health/live HTTP 200"
    mc = _run_cmd(
        _compose_base_cmd() + ["exec", "-T", "minio", "mc", "ready", "local"],
        timeout=10.0,
    )
    if mc.returncode == 0:
        return True, "MinIO mc ready local"
    return False, f"MinIO no listo (HTTP={code}: {body})"


def _probe_backend_http(endpoints: ResolvedEndpoints) -> tuple[bool, str]:
    live_url = f"{endpoints.backend_url}/api/v1/system/live"
    live_code, live_body = _http_get_status(live_url, timeout=4.0)
    if live_code != 200:
        return False, f"GET /api/v1/system/live devolvio HTTP {live_code} ({live_body})"
    try:
        payload = json.loads(live_body)
    except json.JSONDecodeError:
        return False, f"Respuesta invalida en /api/v1/system/live: {live_body}"
    if payload.get("status") != "ok":
        return False, f"Estado inesperado en /api/v1/system/live: {payload}"

    health_code, _ = _http_get_status(f"{endpoints.backend_url}/api/v1/system/health", timeout=4.0)
    if health_code not in (200, 401):
        return False, f"GET /api/v1/system/health devolvio HTTP inesperado {health_code}"

    docs_code, _ = _http_get_status(endpoints.api_docs_url, timeout=4.0)
    if docs_code != 200:
        return False, f"GET {endpoints.api_docs_url} devolvio HTTP {docs_code}"

    return True, "Backend HTTP endpoints activos"


def _verify_backend_dependencies() -> None:
    """Confirm FastAPI backend container can reach both PostgreSQL and Redis."""
    probe_code = (
        "import asyncio\n"
        "from sqlalchemy import text\n"
        "from app.config.settings import get_settings\n"
        "from app.storage.db import create_engine_and_sessionmaker\n"
        "from app.storage.redis_client import RedisWrapper\n"
        "async def main():\n"
        "    s = get_settings()\n"
        "    eng, _ = create_engine_and_sessionmaker(s.database_url)\n"
        "    rd = RedisWrapper(s.redis_url)\n"
        "    try:\n"
        "        async with eng.connect() as conn:\n"
        "            val = await conn.scalar(text('SELECT 1'))\n"
        "            assert val == 1\n"
        "        ok = await rd.ping()\n"
        "        assert ok is True\n"
        "    finally:\n"
        "        await rd.close()\n"
        "        await eng.dispose()\n"
        "asyncio.run(main())\n"
    )
    res = _run_cmd(
        _compose_base_cmd() + ["exec", "-T", "backend", "python", "-c", probe_code],
        timeout=30.0,
    )
    if res.returncode != 0:
        raise RunnerError(
            "El backend no pudo verificar conectividad con PostgreSQL/Redis: "
            + (res.stderr.strip() or res.stdout.strip())
        )


def _probe_frontend_http(endpoints: ResolvedEndpoints) -> tuple[bool, str]:
    code, body = _http_get_status(f"{endpoints.frontend_url}/", timeout=5.0)
    if 200 <= code < 400:
        return True, f"Frontend HTTP {code}"
    return False, f"GET {endpoints.frontend_url}/ devolvio HTTP {code} ({body[:120]})"


def _local_migration_revisions() -> set[str]:
    revs: set[str] = set()
    if not ALEMBIC_VERSIONS_DIR.is_dir():
        return revs
    pattern = re.compile(r'^revision(?:\s*:\s*[^=]+)?\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
    for py_file in ALEMBIC_VERSIONS_DIR.glob("*.py"):
        if py_file.name.startswith("__"):
            continue
        match = pattern.search(py_file.read_text(encoding="utf-8", errors="replace"))
        if match:
            revs.add(match.group(1))
    return revs


def _run_alembic_migrations(backend_was_running: bool) -> tuple[str, list[str]]:
    """Run non-destructive `alembic upgrade head` inside the backend container."""
    warnings: list[str] = []
    if backend_was_running:
        upgrade_cmd = _compose_base_cmd() + ["exec", "-T", "backend", "alembic", "upgrade", "head"]
    else:
        upgrade_cmd = _compose_base_cmd() + [
            "run",
            "--rm",
            "--no-deps",
            "backend",
            "alembic",
            "upgrade",
            "head",
        ]

    up_res = _run_cmd(upgrade_cmd, timeout=120.0)
    if up_res.returncode != 0:
        raise RunnerError(
            "Fallo al ejecutar migraciones Alembic (`alembic upgrade head`): "
            + (up_res.stderr.strip() or up_res.stdout.strip())
        )

    inspect_cmd_base = (
        _compose_base_cmd() + ["exec", "-T", "backend", "alembic"]
        if backend_was_running
        else _compose_base_cmd() + ["run", "--rm", "--no-deps", "backend", "alembic"]
    )
    cur_res = _run_cmd(inspect_cmd_base + ["current"], timeout=45.0)
    heads_res = _run_cmd(inspect_cmd_base + ["heads"], timeout=45.0)
    if cur_res.returncode != 0 or heads_res.returncode != 0:
        raise RunnerError(
            "No se pudo verificar el estado actual de Alembic tras upgrade head."
        )

    cur_lines = [
        ln.strip()
        for ln in cur_res.stdout.splitlines()
        if ln.strip() and not ln.startswith("INFO")
    ]
    head_lines = [
        ln.strip()
        for ln in heads_res.stdout.splitlines()
        if ln.strip() and not ln.startswith("INFO")
    ]
    current_rev = cur_lines[-1] if cur_lines else "desconocida"
    head_rev = head_lines[-1] if head_lines else "desconocida"

    if "(head)" not in current_rev and current_rev != head_rev:
        raise RunnerError(
            f"Alembic no quedo alineado en head: current={current_rev}, heads={head_rev}"
        )

    clean_rev = current_rev.replace("(head)", "").strip()
    local_revs = _local_migration_revisions()
    if local_revs and clean_rev not in local_revs:
        warnings.append(
            f"La revision activa en el contenedor ({clean_rev}) no coincide con las "
            "revisiones locales; si ejecutaste `--no-build`, reconstruye sin `--no-build`."
        )
    elif local_revs:
        highest_prefix = max(
            (int(r.split("_", 1)[0]) for r in local_revs if r.split("_", 1)[0].isdigit()),
            default=0,
        )
        cur_prefix_str = clean_rev.split("_", 1)[0]
        if cur_prefix_str.isdigit() and int(cur_prefix_str) < highest_prefix:
            warnings.append(
                f"La imagen de backend actual llega hasta `{clean_rev}`, pero el repositorio "
                f"local incluye migraciones hasta `{highest_prefix:04d}`. Ejecuta sin `--no-build`."
            )

    return clean_rev, warnings


def stop_managed_services(
    explicit_services: list[str] | None = None,
    *,
    pre_existing: list[str] | None = None,
) -> list[str]:
    """Stop ONLY services started by `prueba.py`, without deleting volumes or images."""
    state_data = _load_state()
    candidates = (
        list(explicit_services)
        if explicit_services is not None
        else list(state_data.get("managed_services") or [])
    )
    pre_set = set(pre_existing or state_data.get("pre_existing_services") or [])
    to_stop = [
        svc for svc in reversed(ORDERED_SERVICES) if svc in candidates and svc not in pre_set
    ]

    if not to_stop:
        _clear_state()
        return []

    statuses = inspect_compose_services()
    running_targets = [
        svc for svc in to_stop if statuses.get(svc) and statuses[svc].state == "running"
    ]
    if running_targets:
        _log(
            "INFO",
            "Deteniendo de forma ordenada los servicios iniciados por prueba.py: "
            + ", ".join(running_targets),
        )
        res = _run_cmd(_compose_base_cmd() + ["stop", *running_targets], timeout=90.0)
        if res.returncode != 0:
            raise RunnerError(
                "No se pudieron detener limpiamente los servicios administrados: "
                + (res.stderr.strip() or res.stdout.strip())
            )
    else:
        _log("INFO", "Los servicios administrados ya se encontraban detenidos.")

    _clear_state()
    return running_targets


def _print_check_report(
    preflight: PreflightResult,
    statuses: dict[str, ServiceRuntimeStatus],
) -> None:
    ep = preflight.endpoints
    print("========================================")
    print("       NIRA SPACE PREFLIGHT CHECK       ")
    print("========================================")
    print(f"[OK] Python {preflight.python_version}")
    print(f"[OK] {preflight.docker_version} (daemon {preflight.docker_server_version})")
    print(f"[OK] {preflight.compose_version}")
    print(f"[OK] Config Compose valida ({COMPOSE_FILE.relative_to(REPO_ROOT)})")
    print(f"[OK] Variables requeridas verificadas ({ENV_FILE.relative_to(REPO_ROOT)})")
    for warn in preflight.warnings:
        print(f"[WARN] {warn}")
    print("----------------------------------------")
    print("Estado actual de servicios:")
    for svc in ORDERED_SERVICES:
        st = statuses.get(svc)
        if st:
            health_info = f", health={st.health}" if st.health else ""
            print(f"  - {svc:8s}: {st.state}{health_info} ({st.container_name})")
        else:
            print(f"  - {svc:8s}: no creado")
    print("----------------------------------------")
    print(f"FRONTEND:  {ep.frontend_url}")
    print(f"BACKEND:   {ep.backend_url}")
    print(f"API DOCS:  {ep.api_docs_url}")
    print(f"MINIO API: {ep.minio_api_url} (Console: {ep.minio_console_url})")
    print(f"POSTGRES:  {ep.postgres_host}:{ep.postgres_port}")
    print(f"REDIS:     {ep.redis_host}:{ep.redis_port}")
    print("========================================")


def _print_ready_banner(
    endpoints: ResolvedEndpoints,
    alembic_rev: str,
    managed_services: list[str],
    pre_existing: list[str],
    warnings: list[str],
) -> None:
    print()
    print("========================================")
    print("          NIRA SPACE TEST RUNNER")
    print("========================================")
    print()
    print("[OK] Docker")
    print("[OK] PostgreSQL")
    print("[OK] Redis")
    print("[OK] MinIO")
    print("[OK] Backend FastAPI")
    print("[OK] Frontend Next.js")
    print(f"[OK] Alembic migrations ({alembic_rev})")
    print("[OK] Health checks")
    if warnings:
        print()
        for warn in warnings:
            print(f"[WARN] {warn}")
    print()
    print("----------------------------------------")
    print(f"FRONTEND: {endpoints.frontend_url}")
    print(f"BACKEND:  {endpoints.backend_url}")
    print(f"API DOCS: {endpoints.api_docs_url}")
    print("----------------------------------------")
    print(
        "Servicios previos intactos: "
        + (", ".join(pre_existing) if pre_existing else "ninguno")
    )
    print(
        "Servicios gestionados por prueba.py: "
        + (", ".join(managed_services) if managed_services else "ninguno (solo verificacion)")
    )
    print()
    print("NIRA SPACE esta listo para pruebas.")
    print("Presiona Ctrl+C para detener el entorno.")
    print(flush=True)


def run_environment(*, no_build: bool) -> int:
    """Start missing dev services, run Alembic migrations, verify health, and hold until Ctrl+C."""
    preflight = run_preflight_checks()
    endpoints = preflight.endpoints
    statuses_before = inspect_compose_services()

    pre_existing = [
        svc
        for svc in ORDERED_SERVICES
        if statuses_before.get(svc) and statuses_before[svc].state == "running"
    ]
    prior_state = _load_state()
    prior_managed = [
        svc
        for svc in (prior_state.get("managed_services") or [])
        if svc in ORDERED_SERVICES and svc not in pre_existing
    ]

    to_start = [svc for svc in ORDERED_SERVICES if svc not in pre_existing]
    managed_services: list[str] = list(dict.fromkeys(prior_managed))

    _log(
        "INFO",
        "Servicios ya activos detectados (no seran detenidos ni duplicados): "
        + (", ".join(pre_existing) if pre_existing else "ninguno"),
    )

    stop_requested = False

    def _handle_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_signal)

    try:
        infra_to_start = [svc for svc in INFRA_SERVICES if svc in to_start]
        if infra_to_start:
            managed_services = list(dict.fromkeys(managed_services + infra_to_start))
            _save_state(managed_services, pre_existing)
            _log("INFO", "Iniciando servicios base: " + ", ".join(infra_to_start))
            up_infra = _run_cmd(
                _compose_base_cmd() + ["up", "-d", "--no-recreate", *infra_to_start],
                timeout=120.0,
            )
            if up_infra.returncode != 0:
                raise RunnerError(
                    "Fallo iniciando infraestructura base: "
                    + (up_infra.stderr.strip() or up_infra.stdout.strip())
                )

        _log("INFO", "Esperando disponibilidad real de PostgreSQL, Redis y MinIO...")
        _wait_for_service_health(
            "postgres", lambda: _probe_postgres(preflight.env_vars), timeout=120.0
        )
        _wait_for_service_health(
            "redis", lambda: _probe_redis(preflight.env_vars), timeout=120.0
        )
        _wait_for_service_health(
            "minio", lambda: _probe_minio(endpoints.minio_api_url), timeout=120.0
        )

        app_to_start = [svc for svc in APP_SERVICES if svc in to_start]
        if app_to_start and not no_build:
            _log("INFO", "Construyendo imagenes de aplicacion: " + ", ".join(app_to_start))
            build_res = _run_cmd(
                _compose_base_cmd() + ["build", *app_to_start],
                timeout=900.0,
                capture=False,
            )
            if build_res.returncode != 0:
                raise RunnerError(
                    "Fallo durante `docker compose build` de: " + ", ".join(app_to_start)
                )
        elif app_to_start and no_build:
            _log(
                "INFO",
                "Modo `--no-build`: usando imagenes existentes para " + ", ".join(app_to_start),
            )

        backend_was_running = "backend" in pre_existing
        if backend_was_running:
            _log("INFO", "Verificando migraciones Alembic en backend activo...")
        else:
            _log("INFO", "Ejecutando migraciones Alembic pendientes (`alembic upgrade head`)...")
        alembic_rev, migration_warnings = _run_alembic_migrations(backend_was_running)
        all_warnings = preflight.warnings + migration_warnings

        if app_to_start:
            managed_services = list(dict.fromkeys(managed_services + app_to_start))
            _save_state(managed_services, pre_existing)
            _log("INFO", "Iniciando servicios de aplicacion: " + ", ".join(app_to_start))
            up_app = _run_cmd(
                _compose_base_cmd() + ["up", "-d", "--no-deps", *app_to_start],
                timeout=120.0,
            )
            if up_app.returncode != 0:
                raise RunnerError(
                    "Fallo iniciando servicios de aplicacion: "
                    + (up_app.stderr.strip() or up_app.stdout.strip())
                )

        _log("INFO", "Esperando disponibilidad real de Backend FastAPI y Frontend Next.js...")
        _wait_for_service_health(
            "backend", lambda: _probe_backend_http(endpoints), timeout=DEFAULT_WAIT_TIMEOUT_SEC
        )
        _verify_backend_dependencies()
        _wait_for_service_health(
            "frontend", lambda: _probe_frontend_http(endpoints), timeout=DEFAULT_WAIT_TIMEOUT_SEC
        )

        _print_ready_banner(endpoints, alembic_rev, managed_services, pre_existing, all_warnings)

        while not stop_requested:
            time.sleep(0.5)

    except KeyboardInterrupt:
        stop_requested = True
    finally:
        print()
        try:
            stopped = stop_managed_services(managed_services, pre_existing=pre_existing)
            if stopped:
                _log(
                    "OK",
                    "Servicios detenidos limpiamente (volumenes y datos intactos): "
                    + ", ".join(stopped),
                )
            else:
                _log("OK", "No habia servicios propios para detener; servicios previos intactos.")
        except Exception as cleanup_exc:
            _log("ERROR", f"Error al detener servicios administrados: {cleanup_exc}")
            return 1

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Lanzador local de pruebas para NIRA SPACE (infra/docker-compose.yml)."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--check",
        action="store_true",
        help="Comprueba requisitos, configuracion y estado sin iniciar servicios.",
    )
    mode_group.add_argument(
        "--no-build",
        action="store_true",
        help="Inicia el entorno usando imagenes Docker existentes, sin reconstruirlas.",
    )
    mode_group.add_argument(
        "--stop",
        action="store_true",
        help="Detiene unicamente los servicios iniciados por este lanzador (sin borrar volumenes).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = parse_args(argv)
    try:
        if args.check:
            preflight = run_preflight_checks()
            statuses = inspect_compose_services()
            _print_check_report(preflight, statuses)
            return 0

        if args.stop:
            run_preflight_checks()
            stopped = stop_managed_services()
            if stopped:
                _log(
                    "OK",
                    "Servicios detenidos (volumenes intactos): " + ", ".join(stopped),
                )
            else:
                _log(
                    "OK",
                    "No se encontraron servicios administrados activos para detener.",
                )
            return 0

        return run_environment(no_build=args.no_build)
    except RunnerError as exc:
        _log("ERROR", str(exc))
        return 1
    except KeyboardInterrupt:
        _log("INFO", "Ejecucion interrumpida por el usuario.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
