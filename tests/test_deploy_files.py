"""Deploy examples: valid YAML, every variable documented, no personal host names."""
from __future__ import annotations

import re

import yaml
from envvars import ROOT, example_vars, interpolated_names

TRAEFIK = ROOT / "deploy" / "compose.traefik.example.yml"


def test_traefik_example_is_valid_and_uses_only_documented_variables() -> None:
    data = yaml.safe_load(TRAEFIK.read_text(encoding="utf-8"))
    assert set(data["services"]) == {"gateway", "drive"}
    assert data["networks"]["proxy"]["external"] is True
    assert interpolated_names(TRAEFIK.read_text(encoding="utf-8")) <= example_vars()


def test_traefik_example_has_no_literal_domain() -> None:
    hosts = re.findall(r"Host\(`([^`]+)`\)", TRAEFIK.read_text(encoding="utf-8"))
    assert hosts and all(h.startswith("${") for h in hosts)


def test_main_compose_is_the_only_compose_file_with_services_of_the_stack() -> None:
    found = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("docker-compose*.yml") if ".venv" not in p.parts]
    assert sorted(found) == ["docker-compose.yml", "services/drive/docker-compose.local.yml"]
