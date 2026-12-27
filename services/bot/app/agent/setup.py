"""Build the personal agent (LLM, tools, runner) for ``app.main``.

``build_agent`` returns ``None`` when no provider has a key and a model, so the
caller stores nothing in ``bot_data["agent"]`` and ``Route.AGENT`` stays off.
MCP tool discovery is async and may fail, so MCP tools are added later by
``AgentBundle.refresh_mcp_tools``. Logs carry exception type names only.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

import httpx

from app.agent.config import AgentConfig
from app.agent.llm import LlmClient
from app.agent.mcp_client import McpClient
from app.agent.preview import PreviewService
from app.agent.runner import AgentRunner
from app.agent.tools import Tool, ToolRegistry
from app.agent.tools_drive import build_drive_tools
from app.agent.tools_lms import build_lms_tools
from app.agent.tools_lms_academic import build_lms_academic_tools
from app.agent.tools_lms_detail import build_lms_detail_tools
from app.agent.tools_lms_files import build_lms_file_tools
from app.agent.tools_lms_submit import build_submit_tools
from app.agent.tools_mcp import McpToolProvider
from app.agent.tools_memory import build_memory_tools
from app.agent.tools_notes import build_note_tools
from app.agent.tools_preview import build_preview_tools
from app.agent.tools_routines import build_routine_tools
from app.agent.tools_upload import build_upload_tools
from app.config import Settings
from app.drive.reader import DriveReader
from app.memory.hindsight import HindsightWriter
from app.uploads.client import DriveUploader
from app.store_attachments import AttachmentRows
from app.uploads.recent import RECENT_KEY, RecentAttachments

log = logging.getLogger(__name__)

MCP_GROUP = "mcp"
MCP_PREFIX = "mcp_"
MCP_HTTP_TIMEOUT = httpx.Timeout(30.0, read=120.0)
MCP_RETRY_BACKOFF_SECONDS = 60.0


def _is_mcp(tool: Tool) -> bool:
    return tool.group == MCP_GROUP or tool.name.startswith(MCP_PREFIX)


class AgentToolRegistry(ToolRegistry):
    """ToolRegistry whose MCP tools can be swapped atomically."""

    def replace_mcp_tools(self, tools: list[Tool]) -> None:
        """Add or replace ``mcp_*`` tools and drop the ones that vanished.

        The dict is rebuilt and assigned in one step with no ``await`` in
        between, so a loop that already built its tool list keeps working.
        A call to a vanished tool gets the registry's normal
        "Tool tidak dikenal" error result.
        """
        merged = {n: t for n, t in self._tools.items() if not _is_mcp(t)}
        for tool in tools:
            if tool.name not in merged:  # never shadow a native tool
                merged[tool.name] = tool
        self._tools = merged

    def mcp_names(self) -> list[str]:
        return [t.name for t in self._tools.values() if _is_mcp(t)]


class AgentBundle:
    def __init__(
        self,
        *,
        runner: AgentRunner,
        config: AgentConfig,
        registry: AgentToolRegistry,
        llm: LlmClient,
        mcp_client: McpClient | None,
        mcp_provider: McpToolProvider | None,
        http: httpx.AsyncClient | None,
        uploader: DriveUploader | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.runner = runner
        self.config = config
        self.registry = registry
        self.llm = llm
        self.mcp_client = mcp_client
        self.mcp_provider = mcp_provider
        self.http = http
        self.uploader = uploader
        self._clock = clock
        self._mcp_last_attempt: float | None = None
        self._mcp_last_ok = False
        self._mcp_task: asyncio.Task | None = None

    async def refresh_mcp_tools(self) -> bool:
        """Reload MCP tools into the registry. Never raises.

        On failure the registry keeps its current MCP tools and False returns.
        The attempt time and outcome feed ``maybe_refresh_mcp``.
        """
        provider = self.mcp_provider
        if provider is None:
            return False
        ok = False
        try:
            if await provider.refresh():
                tools = await provider.tools()
                self.registry.replace_mcp_tools(tools)
                ok = True
        except Exception as exc:  # noqa: BLE001 - the bot must keep running
            log.warning("mcp tool refresh failed: %s", type(exc).__name__)
        try:
            self._mcp_last_attempt = self._clock()
        except Exception:  # noqa: BLE001
            self._mcp_last_attempt = None
        self._mcp_last_ok = ok
        return ok

    def maybe_refresh_mcp(self) -> None:
        """Schedule a background MCP refresh when due. Sync, never raises.

        Due means: no refresh is running and the last attempt is older than
        the provider ttl (it succeeded) or 60 s (it failed).
        """
        try:
            if self.mcp_provider is None:
                return
            task = self._mcp_task
            if task is not None and not task.done():
                return
            last = self._mcp_last_attempt
            if last is not None:
                wait = (
                    float(self.config.mcp_tools_ttl_seconds)
                    if self._mcp_last_ok
                    else MCP_RETRY_BACKOFF_SECONDS
                )
                if self._clock() - last < wait:
                    return
            asyncio.get_running_loop()  # no loop: nothing to schedule on
            task = asyncio.create_task(self.refresh_mcp_tools())
            self._mcp_task = task
            task.add_done_callback(self._mcp_task_done)
        except Exception as exc:  # noqa: BLE001 - never break the message flow
            log.warning("mcp refresh schedule failed: %s", type(exc).__name__)

    def _mcp_task_done(self, task: asyncio.Task) -> None:
        if self._mcp_task is task:
            self._mcp_task = None
    async def aclose(self) -> None:
        """Close the MCP session (DELETE), the shared http client and the LLM client."""
        steps: list[Any] = []
        if self.mcp_client is not None:
            steps.append(self.mcp_client.aclose)
        if self.http is not None:
            steps.append(self.http.aclose)
        if self.uploader is not None:
            steps.append(self.uploader.aclose)
        steps.append(self.llm.aclose)
        for step in steps:
            try:
                await step()
            except Exception as exc:  # noqa: BLE001 - close every resource
                log.warning("agent close failed: %s", type(exc).__name__)


def _attachment_rows(bot_data: dict) -> Any:
    """SQLite rows for the attachment list, or None when the store is unavailable."""
    store = bot_data.get("store")
    return AttachmentRows(store) if hasattr(store, "transaction") else None


def build_agent(
    settings: Settings,
    bot_data: dict,
    hindsight: Any,
    *,
    llm_http: httpx.AsyncClient | None = None,
    mcp_http: httpx.AsyncClient | None = None,
) -> AgentBundle | None:
    """Build the agent, or return None when it is disabled."""
    config = AgentConfig.from_settings(settings)
    if not config.enabled:
        return None
    llm = LlmClient(config, http=llm_http)
    registry = AgentToolRegistry()
    tools: list[Tool] = []
    tools += build_memory_tools(hindsight, HindsightWriter(hindsight))
    lms = settings.lms
    if lms.enabled:
        tools += build_lms_tools()
        tools += build_lms_file_tools()
        tools += build_lms_academic_tools(grades=lms.grades_enabled)
    reader = None
    if settings.drive_root_dir:
        reader = DriveReader(
            settings.drive_root_dir,
            send_max_bytes=settings.drive_send_max_mb * 1024 * 1024,
            scan_max=settings.drive_scan_max_entries,
        )
        tools += build_drive_tools(reader)
    if reader is not None or settings.mcp_server_url:  # previews need Drive files or the Drive MCP
        tools += build_preview_tools(reader)
    if lms.enabled and lms.submit_enabled:
        tools += build_submit_tools(reader)
    tools += build_note_tools()
    tools += build_routine_tools(bot_data)
    uploader: DriveUploader | None = None
    if settings.drive_mcp_base_url and settings.drive_mcp_token:
        uploader = DriveUploader(
            settings.drive_mcp_base_url,
            settings.drive_mcp_token,
            timeout_seconds=settings.drive_upload_timeout_seconds,
        )
        tools += build_upload_tools(uploader, settings, reader)
        bot_data.setdefault(
            RECENT_KEY,
            RecentAttachments(
                settings.attachment_ttl_minutes * 60,
                max_items=getattr(settings, "attachment_max_items", 10),
                rows=_attachment_rows(bot_data),
            ),
        )
    if lms.enabled:
        tools += build_lms_detail_tools(uploader)
    for tool in tools:
        registry.register(tool)

    http: httpx.AsyncClient | None = None
    client: McpClient | None = None
    provider: McpToolProvider | None = None
    if config.mcp_enabled:
        http = mcp_http or httpx.AsyncClient(timeout=MCP_HTTP_TIMEOUT)
        client = McpClient(
            config.mcp_server_url,
            config.mcp_auth_token,
            http=http,
            max_bytes=config.mcp_max_response_bytes,
        )
        provider = McpToolProvider(client, ttl_seconds=config.mcp_tools_ttl_seconds)
        if settings.preview_button_enabled:
            bot_data["preview"] = PreviewService(client, enabled=True)
    runner = AgentRunner(llm, registry, config)
    return AgentBundle(
        runner=runner,
        config=config,
        registry=registry,
        llm=llm,
        mcp_client=client,
        mcp_provider=provider,
        http=http,
        uploader=uploader,
    )
