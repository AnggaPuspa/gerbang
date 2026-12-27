"""Wiring of the personal agent in ``app.main`` (task 10.1).

Requirements 1.2, 9.1, 16.4. The real application is built with a fake token.
The MCP server is an ``httpx.MockTransport``; nothing touches the network.
"""
from __future__ import annotations

import asyncio
import itertools
import time

import httpx
import pytest
from telegram import Bot, Update, User
from telegram.ext import CallbackQueryHandler, CommandHandler

from app import main
from app.agent import copy as agent_copy
from app.agent.handlers import AG_PATTERN, agent_callback, new_chat_command
from app.agent.setup import AgentBundle, build_agent
from app.config import Settings
from app.ui import home
from tests.test_agent_mcp_examples import FakeServer, tool_dict

USER_ID = 42
OTHER_ID = 777
CHAT_ID = 4242
MCP_URL = "http://drive.test/mcp"


class Wired:
    def __init__(self, tmp_path, monkeypatch, *, keys: bool, mcp: FakeServer | None = None):
        self.api: list[tuple[str, dict]] = []
        ids = itertools.count(9000)
        self._update_ids = itertools.count(1)
        wired = self

        async def fake_do_post(bot, endpoint, data, **kwargs):
            wired.api.append((endpoint, dict(data)))
            return {
                "message_id": next(ids),
                "date": int(time.time()),
                "chat": {"id": CHAT_ID, "type": "private"},
                "text": str(data.get("text", "")),
            }

        monkeypatch.setattr(Bot, "_do_post", fake_do_post)
        env = {
            "TELEGRAM_BOT_TOKEN": "123456:FAKE-token-for-tests",
            "TELEGRAM_ALLOWED_USER_ID": str(USER_ID),
            "NOTES_DIR": str(tmp_path / "notes"),
            "STATE_DB_PATH": str(tmp_path / "bot.db"),
            "BRIDGE_DB_PATH": str(tmp_path / "missing-bridge.db"),
            "DRIVE_MCP_HEALTH_URL": "http://127.0.0.1:9/health",
        }
        if keys:
            env["NVIDIA_API_KEY"] = "nv-test-key-123"
            env["NVIDIA_MODEL"] = "nim-test-model"
        if mcp is not None:
            env["MCP_SERVER_URL"] = MCP_URL
            real_build = main.build_agent

            def build(settings, bot_data, hindsight):
                http = httpx.AsyncClient(transport=httpx.MockTransport(mcp))
                return real_build(settings, bot_data, hindsight, mcp_http=http)

            monkeypatch.setattr(main, "build_agent", build)
        self.settings = Settings.from_env(env)
        self.app = main.build_application(self.settings)
        self.app.bot._bot_user = User(id=1, first_name="Bot", is_bot=True, username="fake_bot")
        self.app._initialized = True
        self.data = self.app.bot_data

    def close(self):
        store = self.data.get("store")
        if store is not None:
            store.close()

    def _message(self, text, user_id):
        msg = {
            "message_id": 11,
            "date": int(time.time()),
            "chat": {"id": CHAT_ID, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            "text": text,
        }
        if text.startswith("/"):
            msg["entities"] = [
                {"type": "bot_command", "offset": 0, "length": len(text.split()[0])}
            ]
        return msg

    async def _deliver(self, payload):
        self.api.clear()
        await self.app.process_update(Update.de_json(payload, self.app.bot))
        me = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
        if pending:
            await asyncio.gather(*pending)

    async def send(self, text, user_id=USER_ID):
        await self._deliver(
            {"update_id": next(self._update_ids), "message": self._message(text, user_id)}
        )

    async def tap(self, data, user_id=USER_ID):
        await self._deliver(
            {
                "update_id": next(self._update_ids),
                "callback_query": {
                    "id": "cb1",
                    "chat_instance": "ci",
                    "from": {"id": user_id, "is_bot": False, "first_name": "T"},
                    "data": data,
                    "message": self._message("kartu", 1),
                },
            }
        )

    def sent(self):
        return [d.get("text", "") for e, d in self.api if e in ("sendMessage", "editMessageText")]

    def handlers(self, kind):
        return [h for hs in self.app.handlers.values() for h in hs if isinstance(h, kind)]


def make(tmp_path, monkeypatch, **kw):
    w = Wired(tmp_path, monkeypatch, **kw)
    return w


def mcp_server(*names):
    return FakeServer(tools=[tool_dict(n, True) for n in names])


@pytest.fixture
def cleanup():
    items: list[Wired] = []
    yield items
    for w in items:
        w.close()


def test_agent_present_iff_a_provider_key_is_set(tmp_path, monkeypatch, cleanup):
    on = make(tmp_path / "on", monkeypatch, keys=True)
    cleanup.append(on)
    off = make(tmp_path / "off", monkeypatch, keys=False)
    cleanup.append(off)
    agent = on.data["agent"]
    assert isinstance(agent, AgentBundle)
    assert agent.runner is not None and agent.config.enabled and agent.registry is not None
    assert agent.mcp_client is None  # no MCP_SERVER_URL
    assert "agent" not in off.data
    assert build_agent(off.settings, off.data, off.data["hindsight"]) is None


def test_native_tools_are_registered(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True)
    cleanup.append(w)
    names = {t.name for t in w.data["agent"].registry.tools}
    assert any(n.startswith("routine_") for n in names)
    assert not any(n.startswith("mcp_") for n in names)
    assert len(names) >= 4


def test_routine_runner_gets_agent_runner_and_bot_data(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path / "on", monkeypatch, keys=True)
    cleanup.append(w)
    runner = w.data["routine_runner"]
    assert runner.agent_runner is w.data["agent"].runner
    assert runner.bot_data is w.data
    off = make(tmp_path / "off", monkeypatch, keys=False)
    cleanup.append(off)
    assert off.data["routine_runner"].agent_runner is None


@pytest.mark.parametrize("keys", [True, False])
def test_baru_and_ag_handlers_registered_once(tmp_path, monkeypatch, cleanup, keys):
    w = make(tmp_path, monkeypatch, keys=keys)
    cleanup.append(w)
    baru = [h for h in w.handlers(CommandHandler) if "baru" in h.commands]
    assert len(baru) == 1 and baru[0].callback is new_chat_command
    ag = [
        h for h in w.handlers(CallbackQueryHandler)
        if h.pattern is not None and h.pattern.pattern == AG_PATTERN
    ]
    assert len(ag) == 1 and ag[0].callback is agent_callback


def test_callback_handlers_come_before_the_generic_message_handlers(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True)
    cleanup.append(w)
    order = [h for h in w.app.handlers[0]]
    pos_ag = next(
        i for i, h in enumerate(order)
        if isinstance(h, CallbackQueryHandler) and h.callback is agent_callback
    )
    pos_msg = next(
        i for i, h in enumerate(order)
        if type(h).__name__ == "MessageHandler"
    )
    assert pos_ag < pos_msg


def test_menu_is_still_six_commands_without_baru(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True)
    cleanup.append(w)

    async def go():
        await main.post_init(w.app)
        try:
            menus = [d for e, d in w.api if e == "setMyCommands"]
            assert len(menus) == 1
            return [c.command for c in menus[0]["commands"]]
        finally:
            await main.on_shutdown(w.app)

    commands = asyncio.run(go())
    assert commands == ["menu", "ask", "catat", "tugas", "routine", "help"]
    assert "baru" not in commands
    assert "baru" not in {c.command for c in getattr(home, "BOT_COMMANDS", [])}


def test_mcp_tools_populate_registry_after_startup_and_refresh(tmp_path, monkeypatch, cleanup):
    server = mcp_server("search_files", "read_doc")
    w = make(tmp_path, monkeypatch, keys=True, mcp=server)
    cleanup.append(w)
    agent = w.data["agent"]
    assert agent.mcp_client is not None
    assert not [t for t in agent.registry.tools if t.name.startswith("mcp_")]
    native = {t.name for t in agent.registry.tools}

    async def go():
        await main.on_startup(w.app)
        try:
            first = {t.name for t in agent.registry.tools}
            server.tools = [tool_dict("read_doc", True), tool_dict("list_new", True)]
            assert await agent.refresh_mcp_tools() is True
            second = {t.name for t in agent.registry.tools}
            return first, second
        finally:
            await main.on_shutdown(w.app)

    first, second = asyncio.run(go())
    assert first - native == {"mcp_search_files", "mcp_read_doc"}
    assert second - native == {"mcp_read_doc", "mcp_list_new"}  # replaced, vanished one dropped
    assert native <= second  # native tools untouched
    offered = {t["function"]["name"] for t in agent.registry.openai_tools(True)}
    assert {"mcp_read_doc", "mcp_list_new"} <= offered


def test_tool_list_already_offered_survives_a_refresh(tmp_path, monkeypatch, cleanup):
    server = mcp_server("search_files")
    w = make(tmp_path, monkeypatch, keys=True, mcp=server)
    cleanup.append(w)
    agent = w.data["agent"]

    async def go():
        assert await agent.refresh_mcp_tools() is True
        offered = agent.registry.openai_tools(False)
        server.tools = []
        assert await agent.refresh_mcp_tools() is True
        return offered

    offered = asyncio.run(go())
    assert any(t["function"]["name"] == "mcp_search_files" for t in offered)
    assert agent.registry.get("mcp_search_files") is None
    assert agent.registry.get("routine_list") is not None or agent.registry.tools


def test_refresh_failure_keeps_the_bot_starting_and_old_tools(tmp_path, monkeypatch, cleanup):
    server = mcp_server("search_files")
    w = make(tmp_path, monkeypatch, keys=True, mcp=server)
    cleanup.append(w)
    agent = w.data["agent"]

    async def go():
        assert await agent.refresh_mcp_tools() is True
        server.fail_next = [500]
        server.always_404 = False
        ok = await agent.refresh_mcp_tools()
        return ok

    async def boot_with_dead_server():
        server.always_404 = True
        server.session = True
        await main.on_startup(w.app)  # must not raise
        await main.on_shutdown(w.app)

    ok = asyncio.run(go())
    assert ok is False
    assert agent.registry.get("mcp_search_files") is not None  # old list kept
    asyncio.run(boot_with_dead_server())  # startup refresh fails, bot still starts
    assert agent.registry.get("mcp_search_files") is not None


def test_startup_survives_a_raising_refresh(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True)
    cleanup.append(w)

    async def boom():
        raise RuntimeError("secret-url http://x")

    w.data["agent"].refresh_mcp_tools = boom

    async def go():
        await main.on_startup(w.app)
        await main.on_shutdown(w.app)

    asyncio.run(go())  # no exception


def test_shutdown_closes_llm_mcp_and_http_clients(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True, mcp=mcp_server("search_files"))
    agent = w.data["agent"]
    calls: list[str] = []

    class Fake:
        def __init__(self, name):
            self.name = name

        async def aclose(self):
            calls.append(self.name)

    agent.llm, agent.mcp_client, agent.http = Fake("llm"), Fake("mcp"), Fake("http")
    asyncio.run(main.post_shutdown(w.app))
    assert sorted(calls) == ["http", "llm", "mcp"]
    assert calls.index("mcp") < calls.index("http")  # DELETE needs the open http client


def test_shutdown_close_error_does_not_stop_other_closes(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True, mcp=mcp_server("a"))
    agent = w.data["agent"]
    calls: list[str] = []

    class Bad:
        async def aclose(self):
            calls.append("mcp")
            raise RuntimeError("x")

    class Ok:
        async def aclose(self):
            calls.append("ok")

    agent.mcp_client, agent.http, agent.llm = Bad(), Ok(), Ok()
    asyncio.run(main.post_shutdown(w.app))
    assert calls == ["mcp", "ok", "ok"]


def test_mcp_session_is_deleted_on_close(tmp_path, monkeypatch, cleanup):
    server = mcp_server("search_files")
    w = make(tmp_path, monkeypatch, keys=True, mcp=server)

    async def go():
        await w.data["agent"].refresh_mcp_tools()
        await main.post_shutdown(w.app)

    asyncio.run(go())
    assert [r.method for r in server.requests].count("DELETE") == 1


def test_allowed_user_can_start_a_new_chat(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True)
    cleanup.append(w)
    asyncio.run(w.send("/baru"))
    assert agent_copy.NEW_CHAT_STARTED in w.sent()


def test_non_allowlisted_user_cannot_use_baru_or_ag_callbacks(tmp_path, monkeypatch, cleanup):
    w = make(tmp_path, monkeypatch, keys=True)
    cleanup.append(w)

    async def go():
        await w.send("/baru", user_id=OTHER_ID)
        first = list(w.api)
        await w.tap("ag:new", user_id=OTHER_ID)
        second = list(w.api)
        await w.tap("ag:no:abc", user_id=OTHER_ID)
        third = list(w.api)
        return first, second, third

    for calls in asyncio.run(go()):
        assert calls == []
