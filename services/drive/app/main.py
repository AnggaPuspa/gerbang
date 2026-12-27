"""ASGI entry point: ``uvicorn --factory app.main:create_app``."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp

from app.auth import BearerAuthMiddleware
from app.config import ConfigError, Settings
from app.hindsight import HindsightClient
from app.ingest import IngestService
from app.lms_live.logfilter import install_log_filter
from app.lms_live.tools import make_context, make_live_client
from app.mapping import BankMapper
from app.mcp_server import build_mcp_server
from app.paths import Drive
from app.preview.files import PreviewPolicy, preview_supported
from app.preview.routes import make_preview_routes
from app.preview.service import PreviewService
from app.preview.tokens import TokenSigner, derive_key
from app.state import StateStore
from app.upload import UPLOAD_ROUTE_METHODS, make_upload_endpoint
from app.writer import DEFAULT_PROTECTED_PATHS, DriveWriter, write_supported

log = logging.getLogger("bridge")


def _host_allowlist(hosts: tuple[str, ...]) -> list[str]:
    allowed: list[str] = []
    for host in hosts:
        allowed += [host, f"{host}:*"]
    return allowed


async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def _protected_paths(settings: Settings, drive: Drive) -> list[str]:
    protected = [*DEFAULT_PROTECTED_PATHS, *settings.protected_paths]
    # The state database normally lives outside the drive; protect it if it does not.
    state_real = os.path.realpath(settings.state_db)
    if drive.within_root(state_real) and state_real != str(drive.root):
        protected.append(os.path.relpath(state_real, drive.root).replace(os.sep, "/"))
    return protected


_ACCESS_TOKEN_RE = re.compile(r"/p/(?!static/)[^/?#\s\"]+")


class RedactPreviewTokens(logging.Filter):
    """Replace the token in ``/p/<token>[/raw]`` with ``[redacted]`` in uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        def scrub(value: object) -> object:
            return _ACCESS_TOKEN_RE.sub("/p/[redacted]", value) if isinstance(value, str) else value

        if isinstance(record.args, tuple):
            record.args = tuple(scrub(a) for a in record.args)
        record.msg = scrub(record.msg)
        return True


def _install_access_log_filter() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactPreviewTokens) for f in access.filters):
        access.addFilter(RedactPreviewTokens())


def _build_preview(settings: Settings, drive: Drive) -> PreviewService | None:
    if not settings.preview_enabled:
        return None
    if not preview_supported():
        log.warning("File preview disabled: this system lacks dir_fd/O_NOFOLLOW support")
        return None
    policy = PreviewPolicy(
        drive,
        max_bytes=settings.preview_max_bytes,
        text_max_bytes=settings.preview_text_max_bytes,
        protected_paths=tuple(_protected_paths(settings, drive)),
    )
    signer = TokenSigner(derive_key(settings.drive_mcp_token, settings.preview_signing_key))
    return PreviewService(
        drive, signer, policy, settings.public_base_url, settings.preview_ttl_minutes * 60
    )


def _build_writer(settings: Settings, drive: Drive) -> DriveWriter | None:
    if not settings.write_enabled:
        return None
    if not write_supported():
        raise ConfigError("DRIVE_WRITE_ENABLED needs a POSIX system with dir_fd support")
    protected = _protected_paths(settings, drive)
    return DriveWriter(
        drive,
        max_bytes=settings.write_max_bytes,
        max_file_bytes=settings.write_max_file_bytes,
        extensions=settings.write_extensions,
        protected_paths=tuple(protected),
        upload_max_bytes=settings.upload_max_bytes,
        upload_extensions=settings.upload_extensions,
    )


def create_app(
    settings: Settings | None = None,
    *,
    hindsight_transport: httpx.AsyncBaseTransport | None = None,
    lms_transport: httpx.AsyncBaseTransport | None = None,
) -> ASGIApp:
    """Build the ASGI app. The ``*_transport`` arguments let tests swap in mock APIs."""
    settings = settings or Settings.from_env()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    drive = Drive(settings.drive_root)
    store = StateStore(settings.state_db)
    mapper = BankMapper(settings.project_banks, settings.exclude_paths)
    client = (
        HindsightClient(
            settings.hindsight_api_url,
            settings.hindsight_api_key,
            timeout=settings.hindsight_timeout_seconds,
            max_retries=settings.hindsight_max_retries,
            backoff_base=settings.backoff_base_seconds,
            backoff_max=settings.backoff_max_seconds,
            transport=hindsight_transport,
        )
        if settings.ingest_active
        else None
    )
    ingest = IngestService(settings, drive, store, mapper, client)

    writer = _build_writer(settings, drive)
    preview = _build_preview(settings, drive)
    _install_access_log_filter()
    live_client = None
    if settings.lms_live_active:
        install_log_filter(settings.lms_ws_token)
        live_client = make_live_client(settings, lms_transport)
    mcp = build_mcp_server(
        drive,
        ingest,
        settings.max_extract_bytes,
        writer=writer,
        preview=preview,
        live=make_context(settings, live_client) if live_client is not None else None,
        live_grades=settings.lms_grades_enabled,
        lms_snapshot=settings.lms_live_enabled,
    )
    security = TransportSecuritySettings(
        allowed_hosts=_host_allowlist(settings.allowed_hosts),
        allowed_origins=list(settings.allowed_origins),
    )
    mcp_app = mcp.streamable_http_app(stateless_http=True, transport_security=security)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        log.info(
            "Drive MCP ready: root=%s state=%s ingest_active=%s write_enabled=%s lms_live=%s",
            drive.root,
            settings.state_db,
            settings.ingest_active,
            writer is not None,
            live_client is not None,
        )
        async with mcp.session_manager.run():
            await ingest.start()
            try:
                yield
            finally:
                await ingest.stop()
                if client is not None:
                    await client.aclose()
                if live_client is not None:
                    await live_client.aclose()
                store.close()

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/upload", make_upload_endpoint(writer), methods=UPLOAD_ROUTE_METHODS),
            *(make_preview_routes(preview) if preview is not None else []),
            Mount("/", app=mcp_app),
        ],
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.ingest = ingest
    app.state.preview = preview
    return BearerAuthMiddleware(
        app,
        settings.drive_mcp_token,
        exempt_paths=("/health",),
        exempt_prefixes=("/p/",) if preview is not None else (),
    )
