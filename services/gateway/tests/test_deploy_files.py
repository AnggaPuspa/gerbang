from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = ("PUBLIC_BASE_URL", "OWNER_PASSWORD_HASH", "SESSION_SECRET", "UPSTREAM_API_KEY")


def _service() -> dict:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    return compose["services"]["gerbang-gateway"]


def test_compose_hardening() -> None:
    svc = _service()
    assert svc["user"] == "1000:1000"
    assert svc["mem_limit"] == "128m"
    assert svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in svc["security_opt"]
    assert "/tmp:size=16m" in svc["tmpfs"]
    assert svc["expose"] == ["8000"]
    assert "ports" not in svc


def test_compose_networks_and_volume() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert set(compose["networks"]) == {"coolify", "gerbang-net"}
    assert all(n["external"] is True for n in compose["networks"].values())
    for volume in _service()["volumes"]:
        target = volume.split(":")[1]
        assert "$" not in target
    assert "./state:/state" in _service()["volumes"]


def test_compose_required_envs_fail_fast() -> None:
    env = _service()["environment"]
    for name in REQUIRED:
        assert env[name].startswith("${" + name + ":?"), name


def test_compose_covers_every_setting_in_env_example() -> None:
    env = _service()["environment"]
    example = (ROOT / ".env.example").read_text()
    names = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", example, re.M))
    assert names and names <= set(env)
    assert set(env) <= names


def test_traefik_host_is_placeholder() -> None:
    labels = " ".join(_service()["labels"])
    assert "Host(`mcp.example.com`)" in labels


def test_image_carries_static_assets_and_runs_as_1000() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    ignored = {line.strip().rstrip("/") for line in (ROOT / ".dockerignore").read_text().splitlines()}
    assert "COPY gateway ./gateway" in dockerfile
    assert (ROOT / "gateway" / "static" / "css" / "app.css").is_file()
    assert not {"gateway", "gateway/static", "static", "*.woff2", "*.css", "*.svg", "*.png"} & ignored
    assert "USER 1000:1000" in dockerfile
    assert dockerfile.index("COPY gateway") < dockerfile.index("USER 1000:1000")
    assert _service()["read_only"] is True
    assert _service()["user"] == "1000:1000"
    # Aset hanya dibaca saat impor, tidak ada penulisan runtime ke direktori static.
    assert not any("static" in v for v in _service()["volumes"])
