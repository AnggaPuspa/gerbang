"""Every environment variable the code reads is documented in .env.example and reaches its container."""
from __future__ import annotations

import pytest
from envvars import NOT_IN_COMPOSE, NOT_IN_EXAMPLE, SERVICES, code_vars, compose_env, compose_file, example_vars

COMPOSE_SERVICE = {"bot": "bot", "gateway": "gateway", "drive": "drive"}


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_code_reads_are_found(service: str) -> None:
    assert len(code_vars(service)) > 40, "the AST scan stopped finding variables"


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_every_variable_is_in_env_example(service: str) -> None:
    missing = code_vars(service) - example_vars() - set(NOT_IN_EXAMPLE)
    assert not missing, f"{service} reads variables missing from .env.example: {sorted(missing)}"


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_every_variable_reaches_the_container(service: str) -> None:
    env = compose_env(compose_file()["services"][COMPOSE_SERVICE[service]])
    missing = code_vars(service) - set(env) - NOT_IN_COMPOSE
    assert not missing, f"{service}: compose does not pass {sorted(missing)}"


def test_exclusions_are_documented_and_still_needed() -> None:
    read = set().union(*(code_vars(s) for s in SERVICES))
    for name, reason in NOT_IN_EXAMPLE.items():
        assert reason.strip(), name
        assert name in read, f"{name} is no longer read: drop it from NOT_IN_EXAMPLE"
        assert name not in example_vars(), f"{name} is listed in .env.example: drop the exclusion"


def test_example_has_no_unknown_service_variables() -> None:
    known = set().union(*(code_vars(s) for s in SERVICES)) | {
        "HINDSIGHT_VERSION", "HINDSIGHT_API_LLM_API_KEY", "HINDSIGHT_API_LLM_PROVIDER", "HINDSIGHT_API_LLM_MODEL",
        "HINDSIGHT_API_LLM_BASE_URL", "HINDSIGHT_MEM_LIMIT", "HINDSIGHT_UI_HOST_PORT", "GERBANG_VERSION",
        "GATEWAY_HOST_PORT", "GERBANG_TIMEZONE", "GATEWAY_DOMAIN", "DRIVE_DOMAIN", "DRIVE_TRAEFIK_ENABLE", "TRAEFIK_NETWORK", "TRAEFIK_ENTRYPOINT_HTTP", "TRAEFIK_ENTRYPOINT_HTTPS", "TRAEFIK_CERT_RESOLVER", "DRIVE_PUBLIC_BASE_URL", "DRIVE_HOST_PORT", "HINDSIGHT_API_TENANT_API_KEY",
    }
    assert example_vars() - known == set(), "variables in .env.example that no service or compose entry uses"
