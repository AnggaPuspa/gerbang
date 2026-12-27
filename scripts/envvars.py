"""Shared helpers for the config/compose checks: which env vars the code reads, which the docs list."""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICES = {"bot": "app", "gateway": "gateway", "drive": "app"}
_NAME = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$")

# Functions that read an environment variable, with the index of the argument holding its name.
READERS = {
    "_get": 1, "_get_abs_path": 1, "_get_bool": 1, "_get_int": 1, "_get_time": 1, "_chain": 1,
    "_http_origin": 0, "_http_origin_url": 0, "_name_env": 0, "_validate_cron": 0,
    "_bank_env": 0, "_bool": 1, "_csv": 1, "_float": 1, "_int": 1, "boolean": 0, "integer": 0,
    "text": 0, "choice": 0, "_tool_names": 1, "getenv": 0, "ConfigError": 0,
}
ENV_RECEIVERS = {"env", "environ", "os.environ", "e.env"}

# Read by the code but not listed in .env.example. Each entry says why.
NOT_IN_EXAMPLE = {
    "NOTES_DIR": "container path, fixed by docker-compose.yml (inside the drive volume)",
    "STATE_DB_PATH": "container path, fixed by docker-compose.yml (bot-state volume)",
    "LMS_DB_PATH": "container path, fixed by docker-compose.yml (bot-state volume)",
    "LMS_DOCS_DIR": "container path, fixed by docker-compose.yml (inside the drive volume)",
    "LMS_MATERI_DIR": "container path, fixed by docker-compose.yml (inside the drive volume)",
    "DRIVE_ROOT_DIR": "container path, fixed by docker-compose.yml (drive volume)",
    "DRIVE_ROOT": "container path, set in the drive Dockerfile",
    "STATE_DB": "container path, set in the drive Dockerfile",
    "STATE_DIR": "container path, set in the gateway Dockerfile",
    "TZ": "libc fallback of GERBANG_TIMEZONE; the compose file does not pass it",
    "LMS_LIVE_ENABLED": "old name of LMS_ENABLED, still accepted by the drive service",
    "UPSTREAM_API_KEY": "compose passes HINDSIGHT_API_TENANT_API_KEY under this name",
    "DRIVE_UPSTREAM_TOKEN": "compose passes DRIVE_MCP_TOKEN under this name",
}
# Read by the code, not passed to the container by docker-compose.yml.
NOT_IN_COMPOSE = {"TZ", "LMS_LIVE_ENABLED", "DRIVE_ROOT", "STATE_DB", "STATE_DIR"}


def _name_arg(call: ast.Call) -> str | None:
    func = call.func
    fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    index = READERS.get(fname)
    if index is None and fname == "get" and isinstance(func, ast.Attribute):
        if ast.unparse(func.value) in ENV_RECEIVERS:
            index = 0
    if index is None or len(call.args) <= index:
        return None
    arg = call.args[index]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and _NAME.match(arg.value):
        return arg.value
    return None


def code_vars(service: str) -> set[str]:
    """Names of the environment variables the service code reads (static scan, no imports)."""
    found: set[str] = set()
    for path in (ROOT / "services" / service / SERVICES[service]).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call) and (name := _name_arg(node)):
                found.add(name)
            elif isinstance(node, ast.Subscript) and ast.unparse(node.value) in ENV_RECEIVERS:
                if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                    found.add(node.slice.value)
    return found


def example_vars() -> set[str]:
    """Names listed in .env.example, active or commented out."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", text, re.M))


def compose_file() -> dict:
    import yaml

    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def compose_env(service: dict) -> dict[str, str | None]:
    """The environment of one compose service as {name: value or None for a pass-through}."""
    env = service.get("environment", {})
    if isinstance(env, dict):
        return {k: (None if v is None else str(v)) for k, v in env.items()}
    out: dict[str, str | None] = {}
    for item in env:
        name, sep, value = str(item).partition("=")
        out[name] = value if sep else None
    return out


def interpolated_names(compose_text: str) -> set[str]:
    """Variables referenced as ${NAME...} in the compose file."""
    code = "\n".join(line for line in compose_text.splitlines() if not line.lstrip().startswith("#"))
    return set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", code))
