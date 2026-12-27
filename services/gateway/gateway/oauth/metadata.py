"""RFC 9728 protected resource metadata and RFC 8414 authorization server metadata.

OpenID Connect discovery is deliberately not served: there is no id_token or userinfo endpoint.
"""
from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from gateway.config import Settings

AUTH_METHODS = ["none", "client_secret_basic", "client_secret_post", "private_key_jwt"]
SIGNING_ALGS = ["RS256", "ES256"]


def protected_resource_metadata(s: Settings) -> dict[str, Any]:
    return {
        "resource": s.resource,
        "authorization_servers": [s.issuer],
        "scopes_supported": list(s.scopes),
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata(s: Settings) -> dict[str, Any]:
    return {
        "issuer": s.issuer,
        "authorization_endpoint": f"{s.issuer}/authorize",
        "token_endpoint": f"{s.issuer}/token",
        "registration_endpoint": f"{s.issuer}/register",
        "revocation_endpoint": f"{s.issuer}/revoke",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": AUTH_METHODS,
        "token_endpoint_auth_signing_alg_values_supported": SIGNING_ALGS,
        "revocation_endpoint_auth_methods_supported": AUTH_METHODS,
        "revocation_endpoint_auth_signing_alg_values_supported": SIGNING_ALGS,
        "scopes_supported": list(s.scopes),
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


async def prm(request: Request) -> JSONResponse:
    return JSONResponse(protected_resource_metadata(request.app.state.settings))


async def as_metadata(request: Request) -> JSONResponse:
    return JSONResponse(authorization_server_metadata(request.app.state.settings))


routes = [
    Route("/.well-known/oauth-protected-resource", prm),
    Route("/.well-known/oauth-protected-resource/mcp", prm),
    Route("/.well-known/oauth-authorization-server", as_metadata),
]
