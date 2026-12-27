"""Structure of docker-compose.yml (no Docker needed)."""
from __future__ import annotations

import re

from check_compose import check
from envvars import ROOT, compose_env, compose_file

TEXT = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
SERVICES = compose_file()["services"]


def test_check_script_reports_no_problem() -> None:
    assert check(compose_file(), TEXT) == []


def test_every_service_has_a_healthcheck() -> None:
    for name, svc in SERVICES.items():
        assert svc["healthcheck"]["test"], name
        assert svc["healthcheck"]["interval"], name


def test_no_traefik_labels_or_domains() -> None:
    assert not re.search(r"traefik|Host\(", TEXT, re.I)
    assert not re.search(r"https?://(?!localhost|127\.0\.0\.1|hindsight|drive|\$)", TEXT.replace("images.hindsight.ai", ""))
    assert all("labels" not in svc for svc in SERVICES.values())


def test_core_secrets_fail_fast() -> None:
    for service, names in {
        "hindsight": ["HINDSIGHT_API_LLM_API_KEY", "HINDSIGHT_API_TENANT_API_KEY"],
        "gateway": ["PUBLIC_BASE_URL", "OWNER_PASSWORD_HASH", "SESSION_SECRET", "UPSTREAM_API_KEY"],
    }.items():
        env = compose_env(SERVICES[service])
        for name in names:
            assert re.match(r"\$\{[A-Z_]+:\?.+\}$", env[name]), (service, name)


def test_no_weak_default_for_a_secret() -> None:
    secret = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|HASH)$")
    for svc in SERVICES.values():
        for name, value in compose_env(svc).items():
            if value and secret.search(name):
                assert re.fullmatch(r"\$\{[A-Z_]+:[-?][^}]*\}", value), name
                if ":-" in value:
                    assert value.endswith(":-}"), f"{name} has a default value"


def test_profiles() -> None:
    assert "profiles" not in SERVICES["hindsight"] and "profiles" not in SERVICES["gateway"]
    assert SERVICES["drive"]["profiles"] == ["drive"]
    assert SERVICES["bot"]["profiles"] == ["bot"]


def test_volume_container_paths_are_literal() -> None:
    for svc in SERVICES.values():
        for volume in svc.get("volumes", []):
            assert "$" not in volume.split(":")[1]


def test_gateway_waits_for_hindsight() -> None:
    assert SERVICES["gateway"]["depends_on"]["hindsight"]["condition"] == "service_healthy"


def test_hindsight_official_image_pinned() -> None:
    image = SERVICES["hindsight"]["image"]
    assert image.startswith("images.hindsight.ai/hindsight:")
    assert not image.endswith(":latest")
    assert SERVICES["hindsight"]["volumes"] == ["hindsight-data:/home/hindsight/.pg0"]
