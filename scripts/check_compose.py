#!/usr/bin/env python3
"""Validate docker-compose.yml without Docker: structure, hardening, fail-fast secrets.

Exit code 0 when clean. This does not replace `docker compose config` on a real host.
Usage: python scripts/check_compose.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from envvars import ROOT, compose_env, compose_file, interpolated_names  # noqa: E402

REQUIRED_VARS = {
    "hindsight": ("HINDSIGHT_API_LLM_API_KEY", "HINDSIGHT_API_TENANT_API_KEY"),
    "gateway": ("PUBLIC_BASE_URL", "OWNER_PASSWORD_HASH", "SESSION_SECRET", "UPSTREAM_API_KEY"),
}
PROFILES = {"drive": "drive", "bot": "bot"}


def check(compose: dict, text: str) -> list[str]:
    problems: list[str] = []
    services = compose.get("services", {})
    for name in ("hindsight", "gateway", "drive", "bot"):
        if name not in services:
            problems.append(f"missing service: {name}")
    if re.search(r"traefik\.|^\s+labels:", text, re.I | re.M):
        problems.append("compose file must not contain Traefik labels")
    for name, svc in services.items():
        if "labels" in svc or "container_name" in svc:
            problems.append(f"{name}: no labels or container_name (breaks proxies and scaling)")
        if "healthcheck" not in svc:
            problems.append(f"{name}: healthcheck missing")
        if svc.get("cap_drop") != ["ALL"]:
            problems.append(f"{name}: cap_drop must be [ALL]")
        if "no-new-privileges:true" not in svc.get("security_opt", []):
            problems.append(f"{name}: no-new-privileges missing")
        if svc.get("user") != "1000:1000":
            problems.append(f"{name}: user must be 1000:1000")
        if "mem_limit" not in svc:
            problems.append(f"{name}: mem_limit missing")
        if name != "hindsight" and svc.get("read_only") is not True:
            problems.append(f"{name}: read_only must be true")
        if svc.get("networks") != ["gerbang"]:
            problems.append(f"{name}: must use the single network 'gerbang'")
        for volume in svc.get("volumes", []):
            target = str(volume).split(":")[1]
            if "$" in target:
                problems.append(f"{name}: variable in volume container path {volume} (Coolify rejects it)")
            if str(volume).split(":")[0].startswith(("/", ".")):
                problems.append(f"{name}: use named volumes, not host paths: {volume}")
        for port in svc.get("ports", []):
            if not str(port).startswith("127.0.0.1:"):
                problems.append(f"{name}: published port must bind 127.0.0.1: {port}")
        if name in PROFILES and svc.get("profiles") != [PROFILES[name]]:
            problems.append(f"{name}: must be in profile {PROFILES[name]}")
        if name not in PROFILES and "profiles" in svc:
            problems.append(f"{name}: core service must not use profiles")
    for name, required in REQUIRED_VARS.items():
        env = compose_env(services.get(name, {}))
        for var in required:
            value = env.get(var) or ""
            if not re.search(r"\$\{[A-Z0-9_]+:\?", value):
                problems.append(f"{name}: {var} must use ${{VAR:?message}}")
    if "networks" not in compose or list(compose["networks"]) != ["gerbang"]:
        problems.append("top-level networks must be exactly: gerbang")
    unknown = interpolated_names(text) - set(
        re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(), re.M)
    )
    if unknown:
        problems.append(f"variables used in compose but missing from .env.example: {sorted(unknown)}")
    return problems


def main() -> int:
    path = ROOT / "docker-compose.yml"
    text = path.read_text(encoding="utf-8")
    problems = check(compose_file(), text)
    for problem in problems:
        print(f"FAIL {problem}")
    print("compose OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
