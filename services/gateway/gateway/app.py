"""Application factory."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from gateway.config import Settings, drive_host_looks_public
from gateway.drive_upstream import DriveUpstream
from gateway.ratelimit import BucketLimiter
from gateway.lms_policy import BUCKET_LIVE, BUCKET_SNAPSHOT
from gateway.db import Database
from gateway.logging_setup import AccessLogMiddleware, setup_logging
from gateway import proxy, static_routes
from gateway.oauth import authorize, logo, metadata, register, revoke, token
from gateway.oauth.cimd import Fetcher, fetch_cimd
from gateway.oauth.logo import LogoCache, LogoFetcher
from gateway.oauth.jwks import JwksStore
from gateway.security import RateLimiter, SecurityHeadersMiddleware

PURGE_INTERVAL = 600


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


async def _purge_loop(app: Starlette) -> None:
    while True:
        await asyncio.sleep(PURGE_INTERVAL)
        try:
            app.state.db.purge(app.state.clock(), app.state.settings.dcr_client_expiry_days)
        except Exception:  # keep the loop alive
            app.state.log.exception("purge failed")


def _warn_drive_config(settings: Settings, log: logging.Logger) -> None:
    if not settings.drive_upstream_enabled:
        return
    if drive_host_looks_public(settings.drive_upstream_mcp_url):
        log.warning("DRIVE_UPSTREAM_MCP_URL host looks public; prefer an internal network name")
    for name in settings.lms_tool_allowlist:
        if any(word in name.lower() for word in settings.tool_denylist):
            log.warning("LMS_TOOL_ALLOWLIST entry matches TOOL_DENYLIST and is ignored")


def create_app(
    settings: Settings | None = None,
    *,
    clock: Callable[[], float] = time.time,
    cimd_fetcher: Fetcher | None = None,
    logo_fetcher: LogoFetcher | None = None,
    extra_routes: list[Route] | None = None,
    upstream_client: httpx.AsyncClient | None = None,
    drive_client: httpx.AsyncClient | None = None,
) -> Starlette:
    settings = settings or Settings.from_env()
    log = setup_logging(settings.log_level, settings.secrets_to_redact)
    db = Database(Path(settings.state_dir) / "gateway.db")

    owns_upstream = upstream_client is None
    upstream = upstream_client or httpx.AsyncClient(follow_redirects=False)

    owns_drive = drive_client is None
    drive_http = drive_client or httpx.AsyncClient(follow_redirects=False)
    _warn_drive_config(settings, log)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        db.purge(clock(), settings.dcr_client_expiry_days)
        task = asyncio.create_task(_purge_loop(app))
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            db.close()
            if owns_upstream:
                await upstream.aclose()
            if owns_drive:
                await drive_http.aclose()

    routes = [Route("/health", health), *metadata.routes, *register.routes, *authorize.routes,
              *token.routes, *revoke.routes, *static_routes.routes, *logo.routes, *proxy.routes, *(extra_routes or [])]
    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[Middleware(AccessLogMiddleware), Middleware(SecurityHeadersMiddleware, hsts=settings.is_https)],
    )
    app.state.settings = settings
    app.state.db = db
    app.state.clock = clock
    app.state.log = logging.getLogger("gateway")
    app.state.upstream = upstream
    app.state.drive = DriveUpstream(settings, drive_http, clock)
    app.state.lms_limiter = BucketLimiter({BUCKET_SNAPSHOT: settings.lms_rate_limit_per_minute,
                                           BUCKET_LIVE: settings.lms_live_rate_limit_per_minute},
                                          clock=clock)
    app.state.cimd_fetcher = cimd_fetcher
    app.state.logo_fetcher = logo_fetcher
    app.state.logo_cache = LogoCache(clock)
    app.state.jwks = JwksStore(lambda: app.state.cimd_fetcher or fetch_cimd, clock,
                               settings.jwks_cache_ttl, settings.jwks_max_bytes)
    app.state.register_limiter = RateLimiter(10, 3600, clock)
    app.state.authorize_limiter = RateLimiter(120, 60, clock)
    app.state.token_limiter = RateLimiter(60, 60, clock)
    log.info("gateway configured")
    return app
