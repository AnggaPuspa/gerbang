"""The environment compose gives each service must load with that service's own settings parser."""
from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest
from envvars import ROOT, compose_env, compose_file

SECRET = "k" * 48  # built at runtime, not a real secret
HASH = "scrypt:16384:8:1:c2FsdHNhbHRzYWx0c2FsdA:" + "A" * 43
SUPPLIED = {
    "HINDSIGHT_API_TENANT_API_KEY": SECRET, "PUBLIC_BASE_URL": "http://localhost:8000", "SESSION_SECRET": SECRET,
    "OWNER_PASSWORD_HASH": HASH, "DRIVE_MCP_TOKEN": SECRET, "TELEGRAM_BOT_TOKEN": "1" * 9 + ":" + "a" * 35,
    "TELEGRAM_ALLOWED_USER_ID": "42", "DRIVE_PUBLIC_BASE_URL": "http://localhost:8001",
}
LOADERS = {
    "gateway": "from gateway.config import Settings; Settings.from_env(ENV)",
    "drive": "from app.config import Settings; Settings.from_env(ENV)",
    "bot": "from app.config import Settings; Settings.from_env(ENV)",
}


def resolve(value: str | None) -> str:
    """Resolve ${NAME:-default} and ${NAME:?msg} the way Compose does, with an empty .env."""
    if value is None:
        return ""

    def sub(match: re.Match[str]) -> str:
        name, op, rest = match.group(1), match.group(2), match.group(3)
        if name in SUPPLIED:
            return SUPPLIED[name]
        return rest if op == ":-" else "x"

    return re.sub(r"\$\{([A-Z0-9_]+)(:-|:\?)([^}]*)\}", sub, value)


@pytest.mark.parametrize("service", sorted(LOADERS))
def test_service_accepts_the_compose_environment(service: str) -> None:
    env = {k: resolve(v) for k, v in compose_env(compose_file()["services"][service]).items()}
    code = f"import json, sys; ENV = json.loads(sys.argv[1]); {LOADERS[service]}"
    result = subprocess.run(
        [sys.executable, "-c", code, json.dumps(env)],
        cwd=ROOT / "services" / service, capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": "."},
    )
    assert result.returncode == 0, result.stderr[-800:]
