from __future__ import annotations

import io
import json
import logging
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from gateway import admin
from gateway.config import ConfigError, Settings
from gateway.db import Database
from gateway.hashpw import hash_password, verify_password
from gateway.logging_setup import JsonFormatter, RedactingFilter
from gateway.oauth.metadata import authorization_server_metadata
from tests.conftest import BASE, make_env, register_client


async def test_metadata(client: httpx.AsyncClient) -> None:
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        prm = (await client.get(path)).json()
        assert prm["resource"] == f"{BASE}/mcp" and prm["authorization_servers"] == [BASE]
        assert prm["scopes_supported"] == ["mcp"] and prm["bearer_methods_supported"] == ["header"]
    meta = (await client.get("/.well-known/oauth-authorization-server")).json()
    assert meta["issuer"] == BASE
    for key, suffix in (("authorization_endpoint", "authorize"), ("token_endpoint", "token"),
                        ("registration_endpoint", "register"), ("revocation_endpoint", "revoke")):
        assert meta[key] == f"{BASE}/{suffix}"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["client_id_metadata_document_supported"] is True
    assert meta["authorization_response_iss_parameter_supported"] is True
    assert "refresh_token" in meta["grant_types_supported"]
    assert "none" in meta["token_endpoint_auth_methods_supported"]
    assert meta["scopes_supported"] == ["mcp"]
    assert (await client.get("/.well-known/openid-configuration")).status_code == 404


@pytest.mark.parametrize("name,value", [
    ("PUBLIC_BASE_URL", "http://example.com"), ("PUBLIC_BASE_URL", "https://x.example/path"),
    ("OWNER_PASSWORD_HASH", "plain"), ("SESSION_SECRET", "short"), ("UPSTREAM_API_KEY", ""),
    ("STATIC_API_KEYS", "tooshort"), ("ACCESS_TOKEN_TTL_SECONDS", "abc"), ("BANK_ID_REGEX", "(["),
    ("ALLOW_ANY_HTTPS_REDIRECT", "maybe"), ("MCP_INSTRUCTIONS", "x" * 513),
    ("STATIC_KEY_TOOL_POLICY", "other"), ("UPSTREAM_MCP_URL", "ftp://x"),
])
def test_config_errors_name_only_variable(tmp_path: Path, name: str, value: str) -> None:
    secret_value = value or "x"
    env = make_env(tmp_path, **{name: value})
    with pytest.raises(ConfigError) as exc:
        Settings.from_env(env)
    assert exc.value.name == name and name in str(exc.value)
    if len(secret_value) > 3:
        assert secret_value not in str(exc.value)


def test_config_missing_and_defaults(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    del env["SESSION_SECRET"]
    with pytest.raises(ConfigError, match="SESSION_SECRET"):
        Settings.from_env(env)
    s = Settings.from_env(make_env(tmp_path, PUBLIC_BASE_URL="https://mcp.example.com/"))
    assert s.resource == "https://mcp.example.com/mcp" and s.tool_allowlist == ("list_banks", "recall", "reflect", "retain")
    assert len(s.mcp_instructions) <= 512
    assert not re.search(r"(?i)\b(acme|secretproject)\b", s.mcp_instructions)


def test_hashpw_round_trip() -> None:
    h = hash_password("a long enough password", n=2**4)
    assert "$" not in h and h.startswith("scrypt:16:8:1:")
    assert verify_password("a long enough password", h)
    assert not verify_password("wrong", h) and not verify_password("x", "garbage")


def test_revoke_all_cli_and_purge(tmp_path: Path, capsys: Any) -> None:
    db = Database(admin.db_path(str(tmp_path)))
    db.execute("INSERT INTO access_tokens VALUES ('h','c','r','mcp','f',9e12,0)")
    db.execute("INSERT INTO refresh_tokens VALUES ('h','f','c','r','mcp',9e12,NULL,0)")
    db.execute("INSERT INTO clients VALUES ('c',NULL,'n','[]','[]','none',1,0)")
    db.execute("INSERT INTO sessions VALUES ('s','c',1,9e12)")
    db.close()
    assert admin.main(["revoke-all"], state_dir=str(tmp_path)) == 0
    db = Database(admin.db_path(str(tmp_path)))
    assert db.one("SELECT COUNT(*) n FROM access_tokens WHERE revoked=0")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM refresh_tokens WHERE revoked=0")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM sessions")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM clients")["n"] == 1
    db.close()
    assert admin.main(["revoke-all", "--delete-clients"], state_dir=str(tmp_path)) == 0
    assert admin.main(["purge"], state_dir=str(tmp_path)) == 0
    db = Database(admin.db_path(str(tmp_path)))
    assert db.one("SELECT COUNT(*) n FROM clients")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM access_tokens")["n"] == 1  # revoked but unexpired rows are kept
    db.close()
    assert "access_tokens" in capsys.readouterr().out


def test_purge_removes_expired(tmp_path: Path) -> None:
    db = Database(tmp_path / "p.db")
    db.execute("INSERT INTO access_tokens VALUES ('a','c','r','mcp','f',10,0)")
    db.execute("INSERT INTO clients VALUES ('old',NULL,'n','[]','[]','none',0,0)")
    db.execute("INSERT INTO clients VALUES ('used',NULL,'n','[]','[]','none',0,1)")
    counts = db.purge(40 * 86400, 30)
    assert counts["access_tokens"] == 1 and counts["clients"] == 1
    assert db.one("SELECT client_id FROM clients")["client_id"] == "used"


def test_log_redaction() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactingFilter(["super-secret-value"]))
    logger = logging.getLogger("redaction-test")
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.warning("key super-secret-value and Authorization: Bearer abc.def-123 used")
    logger.warning("fmt %s", "super-secret-value", extra={"path": "/x/super-secret-value"})
    for line in stream.getvalue().splitlines():
        assert "super-secret-value" not in line and "abc.def-123" not in line
        assert json.loads(line)["level"] == "WARNING"


def test_metadata_function_is_pure(settings: Settings) -> None:
    assert authorization_server_metadata(settings)["issuer"] == BASE


async def test_register_client_limit(client: httpx.AsyncClient, app: Any) -> None:
    object.__setattr__(app.state.settings, "max_dcr_clients", 1)
    await register_client(client)
    r = await client.post("/register", json={"redirect_uris": ["http://localhost/cb"]})
    assert r.status_code == 429
