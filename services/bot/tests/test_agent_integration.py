"""Integration tests for the personal agent in the real application (task 10.3).

``main.build_application`` runs with a fake token and Settings that enable the agent.
Real ``telegram.Update`` objects go through ``process_update``. Only the edges are
faked:

* the Telegram HTTP layer (``Bot._do_post``),
* the language model providers (NIM and Gemini behind ``httpx.MockTransport``,
  injected through ``build_agent(llm_http=...)``),
* the MCP server (``FakeServer`` behind ``MockTransport``, ``mcp_http``),
* Hindsight (``MockTransport`` behind a real ``HindsightReader``),
* Moodle: a real ``LmsStore`` with seeded data (no network client).

Time is a ``FakeClock``; nothing sleeps. Requirements 1.1, 1.2, 1.6, 14.7, 17.2.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import os
import time
from datetime import datetime, time as dtime, timedelta, timezone

import httpx
import pytest
from telegram import Bot, Update, User

from app import main
from app.agent import copy as agent_copy
from app.config import Settings
from app.memory.hindsight import HindsightReader
from app.routines.model import BankScope, ScheduleSpec
from tests.conftest import FakeClock, FakeRouter, FakeTranscriber, FakeVision
from tests.test_agent_llm_examples import ok
from tests.test_agent_mcp_examples import FakeServer, tool_dict
from tests.test_agent_tools_lms_examples import NoNetSync, seeded
from tests.test_integration_wiring import FORWARD, JPEG, PHOTO, VOICE, FakeLinks, WiringHarness

REAL_BUILD_AGENT = main.build_agent  # harnesses patch main.build_agent; keep the original

USER_ID = 42
OTHER_ID = 777
CHAT_ID = 4242
MCP_URL = "http://drive.test/mcp"
HINDSIGHT_URL = "http://hs.test"
NIM_KEY = "nv-test-key-123"
LOCAL_TZ = timezone(timedelta(hours=8))

START = datetime(2025, 6, 9, 1, 0, tzinfo=timezone.utc)  # Monday 09:00 WITA
DUE = datetime(2025, 6, 9, 1, 30, 30, tzinfo=timezone.utc)  # just after 09:30 WITA
UTC = timezone.utc

SAVE_MEMORY = "📝 Simpan ke Memori"
NEW_CHAT = "🆕 Obrolan Baru"
SAVE_NOTE = "💾 Simpan ke Second Brain"
OPEN_LMS = "🎓 Buka Hub LMS"


# --------------------------------------------------------------------------
# Fake providers (NIM, Gemini)
# --------------------------------------------------------------------------


def tc(call_id: str, tool: str, /, **args) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": tool, "arguments": json.dumps(args)},
    }


def tools_reply(*calls: dict) -> httpx.Response:
    return ok(None, tool_calls=list(calls))


class Providers:
    """Scriptable OpenAI-compatible providers. One queue per (provider, mode).

    ``mode`` is ``"routine"`` when the system prompt is the routine prompt, else ``"chat"``.
    A queue item is an ``httpx.Response``, an exception (raised), a ``str`` (a plain text
    answer) or a callable ``(body) -> Response | str | Exception``.
    """

    HOSTS = {"nim.test": "nim", "gem.test": "gemini"}

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.queues: dict[tuple[str, str], list] = {}
        self.unscripted: list[tuple[str, str]] = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    def script(self, provider: str, *items, mode: str = "chat") -> None:
        self.queues.setdefault((provider, mode), []).extend(items)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        provider = self.HOSTS[request.url.host]
        body = json.loads(request.content)
        system = body["messages"][0].get("content", "") if body.get("messages") else ""
        mode = "routine" if isinstance(system, str) and "Mode rutinitas" in system else "chat"
        self.calls.append(
            {"provider": provider, "mode": mode, "body": body, "headers": dict(request.headers)}
        )
        queue = self.queues.get((provider, mode))
        if not queue:
            self.unscripted.append((provider, mode))
            return httpx.Response(500)
        item = queue.pop(0)
        if callable(item):
            item = item(body)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return ok(item)
        return item

    def of(self, provider: str | None = None, mode: str | None = None) -> list[dict]:
        return [
            c
            for c in self.calls
            if (provider is None or c["provider"] == provider)
            and (mode is None or c["mode"] == mode)
        ]

    def order(self) -> list[str]:
        return [c["provider"] for c in self.calls]


# --------------------------------------------------------------------------
# Fake Hindsight and a downable MCP server
# --------------------------------------------------------------------------


class HindsightMock:
    BANKS = ("personal", "courses", "notes")

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.retained: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "GET" and path == "/v1/default/banks":
            banks = [{"bank_id": b} for b in self.BANKS]
            return httpx.Response(200, json={"banks": banks, "total": len(banks)})
        if request.method == "POST" and path.endswith("/memories"):
            bank = path.split("/")[-2]
            self.retained.append((bank, json.loads(request.content)))
            return httpx.Response(200, json={"operation_id": "op-1"})
        if request.method == "POST" and path.endswith("/memories/recall"):
            return httpx.Response(200, json={"results": [{"id": "1", "text": "Fakta ERD"}]})
        return httpx.Response(404)


class DownableServer(FakeServer):
    """FakeServer that raises a connection error while ``down`` is true."""

    def __init__(self, *args, **kw) -> None:
        super().__init__(*args, **kw)
        self.down = False
        self.attempts = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.attempts += 1
        if self.down:
            raise httpx.ConnectError("server down")
        return super().__call__(request)

    def calls(self, name: str | None = None) -> list[dict]:
        found = [b for b in self.bodies if b.get("method") == "tools/call"]
        if name is not None:
            found = [b for b in found if b["params"]["name"] == name]
        return found


class LmsSync(NoNetSync):
    async def aclose(self) -> None:
        self.store.close()


def mcp_files_server(**kw) -> DownableServer:
    schema = {"type": "object", "properties": {"query": {"type": "string"}}}
    server = DownableServer(
        tools=[
            tool_dict("search_files", True, schema=schema),
            tool_dict(
                "delete_file",
                False,
                schema={"type": "object", "properties": {"path": {"type": "string"}}},
            ),
        ],
        **kw,
    )
    server.call_result = {"content": [{"type": "text", "text": "Ditemukan: laporan-erd.pdf"}]}
    return server


# --------------------------------------------------------------------------
# The harness: the real application, only the edges are fake
# --------------------------------------------------------------------------


def buttons(markup) -> list[tuple[str, str]]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


def rows_of(markup) -> list[list[tuple[str, str]]]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard]


class AgentHarness:
    def __init__(
        self,
        tmp_path,
        monkeypatch,
        *,
        keys: bool = True,
        mcp: DownableServer | None = None,
        clock: FakeClock | None = None,
        lms: bool = True,
    ) -> None:
        self.api: list[tuple[str, dict]] = []
        self.closed = False
        self.clock = clock or FakeClock(START)
        self.providers = Providers()
        self.hindsight_mock = HindsightMock()
        self.hindsight_http = httpx.AsyncClient(transport=httpx.MockTransport(self.hindsight_mock))
        self.mcp = mcp
        self.mono = [1000.0]
        self._ids = itertools.count(9000)
        self._update_ids = itertools.count(1)
        self._mids = itertools.count(100)
        harness = self

        async def fake_do_post(bot, endpoint, data, **kwargs):
            harness.api.append((endpoint, dict(data)))
            return {
                "message_id": next(harness._ids),
                "date": int(time.time()),
                "chat": {"id": CHAT_ID, "type": "private"},
                "text": str(data.get("text", "")),
            }

        async def fake_agent_download(file_id):
            return bytearray(JPEG), "photos/f.jpg"

        monkeypatch.setattr(Bot, "_do_post", fake_do_post)
        monkeypatch.setattr(
            "app.agent.handlers.telegram_downloader", lambda bot: fake_agent_download
        )
        monkeypatch.setattr(main, "SystemClock", lambda: harness.clock)
        monkeypatch.setattr(
            HindsightReader,
            "from_settings",
            classmethod(
                lambda cls, s: HindsightReader(
                    HINDSIGHT_URL,
                    "",
                    ["personal"],
                    auto_discover=True,
                    client=harness.hindsight_http,
                )
            ),
        )
        real_build = REAL_BUILD_AGENT

        def build(settings, bot_data, hindsight):
            mcp_http = (
                httpx.AsyncClient(transport=httpx.MockTransport(mcp)) if mcp is not None else None
            )
            return real_build(
                settings, bot_data, hindsight, llm_http=harness.providers.http, mcp_http=mcp_http
            )

        monkeypatch.setattr(main, "build_agent", build)

        env = {
            "TELEGRAM_BOT_TOKEN": "123456:FAKE-token-for-tests",
            "TELEGRAM_ALLOWED_USER_ID": str(USER_ID),
            "NOTES_DIR": str(tmp_path / "notes"),
            "STATE_DB_PATH": str(tmp_path / "bot.db"),
            "BRIDGE_DB_PATH": str(tmp_path / "missing-bridge.db"),
            "DRIVE_MCP_HEALTH_URL": "http://127.0.0.1:9/health",
        }
        if keys:
            env.update(
                NVIDIA_API_KEY=NIM_KEY,
                NVIDIA_MODEL="nim-test-model",
                NVIDIA_BASE_URL="https://nim.test/v1",
                GEMINI_API_KEY="gem-key-456",
                GEMINI_MODEL="gem-model",
                GEMINI_BASE_URL="https://gem.test/v1",
            )
        if lms:
            env.update(
                LMS_ENABLED="true",
                LMS_BASE_URL="https://lms.example.com",
                LMS_WS_TOKEN="lms-test-token",
                LMS_DB_PATH=str(tmp_path / "lms.db"),
                LMS_DOCS_DIR="off",
            )
        if mcp is not None:
            env["MCP_SERVER_URL"] = MCP_URL
        self.settings = Settings.from_env(env)
        self.app = main.build_application(self.settings)
        self.app.bot._bot_user = User(id=1, first_name="Bot", is_bot=True, username="fake_bot")
        self.app._initialized = True
        self.data = self.app.bot_data
        self.store = self.data["store"]
        self.agent = self.data.get("agent")
        if self.agent is not None:
            self.agent._clock = lambda: harness.mono[0]
        # Capture side: fake providers behind the real CaptureService (as WiringHarness does).
        from app.capture.service import CaptureQueue, CaptureService

        self.data["router"] = FakeRouter(["Hasil rapi."])
        self.data["capture_service"] = CaptureService(
            self.store,
            str(self.settings.notes_dir),
            self.settings,
            FakeTranscriber("eh halo dunia"),
            FakeVision("Sebuah kucing di sofa.", "MENU"),
            FakeLinks(),
            FakeRouter(["Hasil rapi."]),
            self.clock,
            downloader=WiringHarness._download,
        )
        self.data["capture_queue"] = CaptureQueue(2)
        self.lms_store = None
        if lms:
            self.lms_store = seeded()
            self.data["lms_sync"] = LmsSync(self.lms_store)

    # ----------------------------------------------------------------- lifecycle

    @property
    def runner(self):
        return self.data["routine_runner"]

    @property
    def engine(self):
        return self.data["routine_engine"]

    @property
    def repo(self):
        return self.data["routine_repo"]

    def run(self, scenario, *, startup: bool = True):
        """Real startup and shutdown around one scenario, in one event loop."""

        async def go():
            if startup:
                await main.on_startup(self.app)
            try:
                return await scenario()
            finally:
                await self.shutdown()

        return asyncio.run(go())

    async def shutdown(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await main.post_shutdown(self.app)  # stops runner, closes agent, MCP, store
        finally:
            await self.providers.http.aclose()
            await self.hindsight_http.aclose()

    def close(self) -> None:
        if not self.closed:
            asyncio.run(self.shutdown())

    # ------------------------------------------------------------------ delivery

    async def deliver(self, payload) -> None:
        """Feed one update and wait for the tasks it spawned (dispatch, capture, MCP refresh).

        The routine worker and engine tasks existed before, so they are not awaited here.
        """
        self.api.clear()
        before = set(asyncio.all_tasks())
        await self.app.process_update(Update.de_json(payload, self.app.bot))
        me = asyncio.current_task()
        while True:
            pending = [
                t for t in asyncio.all_tasks() if t not in before and t is not me and not t.done()
            ]
            if not pending:
                return
            await asyncio.gather(*pending)

    def _message(self, mid: int, user_id: int, **fields) -> dict:
        return {
            "message_id": mid,
            "date": int(time.time()),
            "chat": {"id": CHAT_ID, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            **fields,
        }

    async def send(self, text: str, user_id: int = USER_ID) -> int:
        mid = next(self._mids)
        fields: dict = {"text": text}
        if text.startswith("/"):
            fields["entities"] = [
                {"type": "bot_command", "offset": 0, "length": len(text.split()[0])}
            ]
        await self.deliver(
            {"update_id": next(self._update_ids), "message": self._message(mid, user_id, **fields)}
        )
        return mid

    async def send_raw(self, user_id: int = USER_ID, **fields) -> int:
        mid = next(self._mids)
        await self.deliver(
            {"update_id": next(self._update_ids), "message": self._message(mid, user_id, **fields)}
        )
        return mid

    async def tap(self, data: str, user_id: int = USER_ID, mid: int = 800) -> None:
        await self.deliver(
            {
                "update_id": next(self._update_ids),
                "callback_query": {
                    "id": "cb1",
                    "chat_instance": "ci",
                    "from": {"id": user_id, "is_bot": False, "first_name": "T"},
                    "data": data,
                    "message": self._message(mid, 1, text="kartu"),
                },
            }
        )

    # ---------------------------------------------------------------- inspection

    def calls(self, endpoint: str) -> list[dict]:
        return [d for e, d in self.api if e == endpoint]

    def sends(self) -> list[dict]:
        return self.calls("sendMessage")

    def texts(self) -> list[str]:
        return [d.get("text", "") for e, d in self.api if e in ("sendMessage", "editMessageText")]

    def toasts(self) -> list[str | None]:
        return [d.get("text") for d in self.calls("answerCallbackQuery")]

    def answers(self) -> list[dict]:
        """The agent answers: sendMessage calls that carry the save button."""
        return [
            d for d in self.sends() if "ag:s" in [c for _, c in buttons(d.get("reply_markup"))]
        ]

    def notes(self) -> list[str]:
        return [f for _, _, files in os.walk(self.settings.notes_dir) for f in files]

    def routines(self) -> dict:
        return {r.name: r for r in self.repo.list_routines()}

    def make_routine(self, name, kind, schedule, prompt):
        return self.repo.create_routine(name, kind, schedule, prompt, BankScope("none"), self.clock.now())


@pytest.fixture
def make(tmp_path, monkeypatch):
    made: list[AgentHarness] = []

    def factory(**kw) -> AgentHarness:
        root = kw.pop("root", None) or tmp_path / f"h{len(made)}"
        harness = AgentHarness(root, monkeypatch, **kw)
        made.append(harness)
        return harness

    try:
        yield factory
    finally:
        for harness in made:
            try:
                harness.close()
            finally:
                if harness.lms_store is not None:
                    try:
                        harness.lms_store.close()
                    except Exception:  # noqa: BLE001 - already closed by LmsSync.aclose
                        pass


def daily(hh: int, mm: int) -> ScheduleSpec:
    return ScheduleSpec(kind="daily", tz="Asia/Makassar", time=dtime(hh, mm))


def assert_tool_ids_match(messages: list[dict]) -> None:
    """Every assistant tool call is followed by tool messages with the same ids."""
    for i, m in enumerate(messages):
        if m["role"] != "assistant" or not m.get("tool_calls"):
            continue
        ids = [c["id"] for c in m["tool_calls"]]
        following = []
        for later in messages[i + 1 :]:
            if later["role"] != "tool":
                break
            following.append(later["tool_call_id"])
        assert following == ids


def tool_messages(body: dict) -> dict[str, str]:
    return {m["tool_call_id"]: m["content"] for m in body["messages"] if m["role"] == "tool"}


# --------------------------------------------------------------------------
# (1) free text is answered by the agent, with the previous turn as context
# --------------------------------------------------------------------------


def test_free_text_is_answered_by_the_agent_with_context(make):
    h = make()
    h.providers.script("nim", "JAWABAN SATU", "JAWABAN DUA")

    async def scenario():
        mid1 = await h.send("apa kabar dunia")
        (answer,) = h.answers()
        assert answer["text"] == "JAWABAN SATU"
        assert buttons(answer["reply_markup"]) == [(SAVE_MEMORY, "ag:s"), (NEW_CHAT, "ag:new")]
        assert h.notes() == [] and h.store.get_capture(mid1) is None  # not saved as a note
        assert len(h.providers.calls) == 1
        first = h.providers.calls[0]
        assert first["headers"]["authorization"] == f"Bearer {NIM_KEY}"
        assert [m["role"] for m in first["body"]["messages"]] == ["system", "user"]
        assert first["body"]["messages"][1]["content"].startswith("apa kabar dunia\n\n[Info saat ini]\nSekarang: ")

        mid2 = await h.send("lanjutkan dong")
        assert [d["text"] for d in h.answers()] == ["JAWABAN DUA"]
        assert h.notes() == [] and h.store.get_capture(mid2) is None
        second = h.providers.calls[1]["body"]["messages"]
        assert [(m["role"], m["content"]) for m in second[1:-1]] == [
            ("user", "apa kabar dunia"),  # history is the raw text: the tail is not persisted
            ("assistant", "JAWABAN SATU"),
        ]
        assert second[-1]["content"].startswith("lanjutkan dong\n\n[Info saat ini]\nSekarang: ")
        assert h.providers.unscripted == []

    h.run(scenario)


# --------------------------------------------------------------------------
# (2) a multi-tool request: LMS, an MCP read tool and memory_retain
# --------------------------------------------------------------------------


def test_multi_tool_request_combines_all_results_in_one_answer(make):
    server = mcp_files_server()
    h = make(mcp=server)
    seen: dict = {}

    def final(body):
        results = tool_messages(body)
        seen["results"] = results
        n_tasks = ("Tugas 1 API" in results["call_lms"]) + ("Laporan ERD" in results["call_lms"])
        file_ok = "laporan-erd.pdf" in results["call_mcp"]
        bank = "courses" if "courses" in results["call_mem"] else "?"
        return f"TUGAS:{n_tasks} FILE:{'laporan-erd.pdf' if file_ok else '?'} MEMORI:{bank}"

    h.providers.script(
        "nim",
        tools_reply(tc("call_lms", "lms_tugas")),
        tools_reply(tc("call_mcp", "mcp_search_files", query="ERD")),
        tools_reply(
            tc("call_mem", "memory_retain", content="Laporan ERD dikumpulkan lusa", bank="courses")
        ),
        final,
    )

    async def scenario():
        assert "mcp_search_files" in h.agent.registry.mcp_names()
        await h.send("cek tugas, cari file ERD, lalu ingat deadline-nya")
        (answer,) = h.answers()
        assert answer["text"] == "TUGAS:2 FILE:laporan-erd.pdf MEMORI:courses"
        assert [c for _, c in buttons(answer["reply_markup"])] == ["ag:s", "ag:lms", "ag:new"]
        assert len(h.sends()) == 1  # a single final answer

        calls = h.providers.of("nim")
        assert len(calls) == 4 and h.providers.unscripted == []
        names = {t["function"]["name"] for t in calls[0]["body"]["tools"]}
        assert {"lms_tugas", "mcp_search_files", "memory_retain"} <= names
        for call in calls[1:]:
            assert_tool_ids_match(call["body"]["messages"])
        assert list(tool_messages(calls[1]["body"])) == ["call_lms"]
        assert list(tool_messages(calls[2]["body"])) == ["call_lms", "call_mcp"]
        assert list(seen["results"]) == ["call_lms", "call_mcp", "call_mem"]
        assert "Ditemukan: laporan-erd.pdf" in seen["results"]["call_mcp"]

        searches = server.calls("search_files")
        assert len(searches) == 1 and searches[0]["params"]["arguments"] == {"query": "ERD"}

        ((bank, body),) = h.hindsight_mock.retained
        assert bank == "courses"
        (item,) = body["items"]
        assert item["update_mode"] == "append" and item["content"] == "Laporan ERD dikumpulkan lusa"
        assert "document_id" not in item and "document_id" not in body
        banks_gets = [
            r for r in h.hindsight_mock.requests if r.method == "GET" and r.url.path == "/v1/default/banks"
        ]
        assert banks_gets, "the bank was discovered before retaining"

    h.run(scenario)


# --------------------------------------------------------------------------
# (3) an image goes to a vision provider as a data URI
# --------------------------------------------------------------------------


def test_image_goes_to_the_vision_provider_and_is_not_saved(make):
    h = make()
    h.providers.script("nim", "ITU KUCING DI SOFA")

    async def scenario():
        mid = await h.send_raw(caption="ini apa?", **PHOTO)
        (call,) = h.providers.calls
        user = call["body"]["messages"][-1]
        assert user["role"] == "user" and isinstance(user["content"], list)
        text_part, image_part = user["content"]
        assert text_part["type"] == "text" and text_part["text"].startswith("ini apa?\n\n[Info saat ini]\nSekarang: ")
        assert image_part["type"] == "image_url"
        url = image_part["image_url"]["url"]
        prefix = "data:image/jpeg;base64,"
        assert url.startswith(prefix)
        assert base64.b64decode(url[len(prefix):]) == bytes(JPEG)

        (answer,) = h.answers()
        assert answer["text"] == "ITU KUCING DI SOFA"
        assert buttons(answer["reply_markup"]) == [(SAVE_NOTE, "ag:s"), (NEW_CHAT, "ag:new")]
        assert h.notes() == [] and h.store.get_capture(mid) is None  # nothing saved by itself

    h.run(scenario)


# --------------------------------------------------------------------------
# (4) a destructive MCP tool asks for confirmation
# --------------------------------------------------------------------------


def test_destructive_mcp_tool_needs_confirmation_and_runs_once(make):
    server = mcp_files_server()
    server.call_result = {"content": [{"type": "text", "text": "File dihapus: /lama.txt"}]}
    h = make(mcp=server)
    h.providers.script("nim", tools_reply(tc("c1", "mcp_delete_file", path="/lama.txt")))

    async def scenario():
        await h.send("hapus file lama.txt")
        (confirm,) = h.sends()
        assert agent_copy.CONFIRM_TITLE in confirm["text"] and "delete_file" in confirm["text"]
        (row,) = rows_of(confirm["reply_markup"])
        assert [t for t, _ in row] == [agent_copy.BTN_CANCEL, agent_copy.BTN_CONFIRM]
        cancel_cb, yes_cb = (c for _, c in row)
        assert cancel_cb.startswith("ag:n:") and yes_cb.startswith("ag:y:")
        assert cancel_cb[5:] == yes_cb[5:]
        assert server.calls() == []  # nothing ran yet
        assert len(h.providers.calls) == 1  # no second model call after a confirmation

        await h.tap(yes_cb)
        assert len(server.calls("delete_file")) == 1
        assert server.calls("delete_file")[0]["params"]["arguments"] == {"path": "/lama.txt"}
        assert any("File dihapus: /lama.txt" in t for t in h.texts())

        await h.tap(yes_cb)  # a second tap
        assert agent_copy.CONFIRM_EXPIRED in h.toasts()
        assert len(server.calls("delete_file")) == 1

    h.run(scenario)


def test_cancelling_a_pending_confirmation_runs_nothing(make):
    server = mcp_files_server()
    h = make(mcp=server)
    h.providers.script("nim", tools_reply(tc("c1", "mcp_delete_file", path="/b.txt")))

    async def scenario():
        await h.send("hapus b.txt")
        (confirm,) = h.sends()
        (row,) = rows_of(confirm["reply_markup"])
        cancel_cb, yes_cb = (c for _, c in row)

        await h.tap(cancel_cb)
        assert agent_copy.CONFIRM_CANCELLED in h.texts()
        assert server.calls() == []

        await h.tap(yes_cb)  # the cancelled action is gone
        assert agent_copy.CONFIRM_EXPIRED in h.toasts()
        assert server.calls() == []

    h.run(scenario)


# --------------------------------------------------------------------------
# (5) routines by chat
# --------------------------------------------------------------------------


def test_routines_are_created_by_chat_and_listed(make):
    h = make()
    created = [
        tc(
            "r1", "routine_create", name="Ringkasan pagi", kind="agent",
            schedule={"type": "daily", "time": "07:30"}, prompt="Ringkas tugas hari ini",
        ),
        tc(
            "r2", "routine_create", name="Review mingguan", kind="agent",
            schedule={"type": "weekly", "time": "20:00", "weekdays": [7]},
            prompt="Rangkum progres minggu ini",
        ),
        tc(
            "r3", "routine_create", name="Bayar kos", kind="reminder",
            schedule={"type": "once", "time": "09:00", "date": "2025-06-10"},
            prompt="Bayar kos besok",
        ),
    ]
    h.providers.script("nim", tools_reply(*created), "Sudah kubuat tiga rutinitas.")

    async def scenario():
        await h.send("buatkan tiga rutinitas ini")
        (answer,) = h.answers()
        assert answer["text"] == "Sudah kubuat tiga rutinitas."
        assert "ag:rt" in [c for _, c in buttons(answer["reply_markup"])]
        results = tool_messages(h.providers.calls[1]["body"])
        assert list(results) == ["r1", "r2", "r3"]
        assert all("dibuat" in text for text in results.values())
        assert_tool_ids_match(h.providers.calls[1]["body"]["messages"])

        routines = h.routines()
        daily_r, weekly_r, once_r = (
            routines["Ringkasan pagi"], routines["Review mingguan"], routines["Bayar kos"],
        )
        assert (daily_r.kind, daily_r.schedule.kind, daily_r.schedule.time) == ("agent", "daily", dtime(7, 30))
        assert daily_r.schedule.tz == "Asia/Makassar" and daily_r.status == "active"
        assert daily_r.next_run_at == datetime(2025, 6, 9, 23, 30, tzinfo=UTC)
        assert (weekly_r.schedule.kind, weekly_r.schedule.weekdays) == ("weekly", frozenset({6}))
        assert weekly_r.schedule.time == dtime(20, 0)
        assert weekly_r.next_run_at == datetime(2025, 6, 15, 12, 0, tzinfo=UTC)
        assert (once_r.kind, once_r.schedule.kind) == ("reminder", "once")
        assert once_r.next_run_at == datetime(2025, 6, 10, 1, 0, tzinfo=UTC)

        await h.send("/routine")
        (listing,) = h.sends()
        for name in routines:
            assert name in listing["text"]
        assert listing["text"].count("Aktif") >= 3
        cbs = [c for _, c in buttons(listing["reply_markup"])]
        for r in (daily_r, weekly_r, once_r):
            assert f"rt:o:{r.id}" in cbs

        await h.tap("nv:rt", mid=801)
        (edit,) = h.calls("editMessageText")
        assert int(edit["message_id"]) == 801
        for name in ("Ringkasan pagi", "Review mingguan", "Bayar kos"):
            assert name in edit["text"]
        assert "Aktif" in edit["text"] and "Dijeda" in edit["text"]  # seeded Brief pagi is paused
        edit_cbs = [c for _, c in buttons(edit["reply_markup"])]
        assert f"rt:o:{daily_r.id}" in edit_cbs and "nv:h" in edit_cbs

    h.run(scenario)


def test_run_now_by_tool_and_by_button_sends_the_agent_result(make):
    h = make()
    routine = h.make_routine("Ringkasan pagi", "agent", daily(7, 30), "Ringkas tugas hari ini")
    before = h.repo.get_routine(routine.id)
    h.providers.script(
        "nim", tools_reply(tc("n1", "routine_run_now", id=routine.id)), "Oke, sedang dijalankan."
    )
    h.providers.script("nim", "HASIL RUTINITAS PAGI", "HASIL KEDUA", mode="routine")

    async def scenario():
        await h.send("jalankan ringkasan pagi sekarang")
        await h.runner.drain()
        assert [d["text"] for d in h.answers()] == ["Oke, sedang dijalankan."]
        routine_texts = [t for t in h.texts() if "HASIL RUTINITAS PAGI" in t]
        assert len(routine_texts) == 1 and "Ringkasan pagi" in routine_texts[0]
        assert "manual" in routine_texts[0]

        (rcall,) = h.providers.of("nim", "routine")
        msgs = rcall["body"]["messages"]
        assert [m["role"] for m in msgs] == ["system", "user"]  # no chat context
        assert msgs[1]["content"].startswith("Ringkas tugas hari ini\n\n[Info saat ini]\nSekarang: Senin, 9 Juni 2025, 09:00 WITA.")
        offered = {t["function"]["name"] for t in rcall["body"]["tools"]}
        assert "routine_delete" not in offered and "lms_tugas" in offered

        await h.tap(f"rt:r:{routine.id}")
        assert "Dijalankan, hasilnya segera dikirim." in h.toasts()
        await h.runner.drain()
        assert len([t for t in h.texts() if "HASIL KEDUA" in t]) == 1
        assert h.repo.get_routine(routine.id).next_run_at == before.next_run_at  # manual run

    h.run(scenario)


def test_pause_and_resume_by_chat_show_in_the_list(make):
    h = make()
    routine = h.make_routine("Ringkasan pagi", "agent", daily(7, 30), "Ringkas")
    h.providers.script(
        "nim",
        tools_reply(tc("p1", "routine_pause", id=routine.id)), "Sudah dijeda.",
        tools_reply(tc("p2", "routine_resume", id=routine.id)), "Sudah lanjut.",
    )

    async def scenario():
        await h.send("jeda ringkasan pagi")
        paused = h.repo.get_routine(routine.id)
        assert paused.status == "paused" and paused.next_run_at is None
        await h.send("/routine")
        (listing,) = h.sends()
        assert "Dijeda" in listing["text"]
        labels = [t for t, c in buttons(listing["reply_markup"]) if c == f"rt:o:{routine.id}"]
        assert labels and labels[0].startswith("⏸")

        await h.send("lanjutkan ringkasan pagi")
        resumed = h.repo.get_routine(routine.id)
        assert resumed.status == "active"
        assert resumed.next_run_at == datetime(2025, 6, 9, 23, 30, tzinfo=UTC)
        await h.tap("nv:rt", mid=802)
        (edit,) = h.calls("editMessageText")
        labels = [t for t, c in buttons(edit["reply_markup"]) if c == f"rt:o:{routine.id}"]
        assert labels and labels[0].startswith("🟢")

    h.run(scenario)


def test_routine_delete_asks_for_confirmation_then_deletes(make):
    h = make()
    routine = h.make_routine("Ringkasan pagi", "agent", daily(7, 30), "Ringkas")
    h.providers.script("nim", tools_reply(tc("d1", "routine_delete", id=routine.id)))

    async def scenario():
        await h.send("hapus rutinitas ringkasan pagi")
        (confirm,) = h.sends()
        assert f"Hapus rutinitas #{routine.id}" in confirm["text"]
        (row,) = rows_of(confirm["reply_markup"])
        assert [t for t, _ in row] == [agent_copy.BTN_CANCEL, agent_copy.BTN_CONFIRM]
        assert h.repo.get_routine(routine.id) is not None  # not deleted yet

        await h.tap(row[1][1])
        assert h.repo.get_routine(routine.id) is None
        assert any("dihapus" in t for t in h.texts())
        await h.send("/routine")
        assert "Ringkasan pagi" not in h.sends()[0]["text"]

    h.run(scenario)


# --------------------------------------------------------------------------
# (6) quiet routines, normal routines and a restart
# --------------------------------------------------------------------------


def test_quiet_routine_sends_nothing_and_a_normal_one_sends_once(make):
    h = make()
    h.make_routine("Cek diam", "agent", daily(9, 30), "Kabari kalau ada kabar baru")
    h.make_routine("Ringkas harian", "agent", daily(9, 30), "Ringkas hari ini")

    def routine_model(body):
        prompt = body["messages"][-1]["content"]
        return "[[DIAM]]" if prompt.startswith("Kabari") else "RINGKASAN HARI INI"

    h.providers.script("nim", routine_model, routine_model, mode="routine")

    async def scenario():
        h.clock.set(DUE)
        await h.engine.tick()
        await h.runner.drain()
        texts = h.texts()
        assert len([t for t in texts if "RINGKASAN HARI INI" in t]) == 1
        assert not any("DIAM" in t or "Cek diam" in t for t in texts)
        assert len(h.providers.of("nim", "routine")) == 2

        await h.engine.tick()  # nothing is due again
        await h.runner.drain()
        assert len(h.providers.of("nim", "routine")) == 2
        assert len([t for t in h.texts() if "RINGKASAN HARI INI" in t]) == 1  # still one

    h.run(scenario)


def test_restart_keeps_agent_routines_and_fires_a_due_one_once(make, tmp_path):
    root = tmp_path / "restart"
    clock = FakeClock(START)

    first = make(root=root, clock=clock)
    first.providers.script(
        "nim",
        tools_reply(
            tc(
                "c1", "routine_create", name="Ringkas harian", kind="agent",
                schedule={"type": "daily", "time": "09:30"}, prompt="Ringkas hari ini",
            )
        ),
        "Rutinitas dibuat.",
    )

    async def create():
        await first.send("buat rutinitas ringkas harian jam 09:30")
        assert "Ringkas harian" in first.routines()
        await first.runner.drain()
        assert [t for t in first.texts() if "RINGKAS" in t] == []

    first.run(create)

    clock.set(DUE)  # the routine is due when the bot comes back
    second = make(root=root, clock=clock)
    second.providers.script("nim", "RINGKASAN SETELAH RESTART", mode="routine")

    async def restarted():
        await second.runner.drain()
        sent = [t for t in second.texts() if "RINGKASAN SETELAH RESTART" in t]
        assert len(sent) == 1 and "Ringkas harian" in sent[0]
        routine = second.routines()["Ringkas harian"]  # kept across the restart
        assert routine.next_run_at == datetime(2025, 6, 10, 1, 30, tzinfo=UTC)
        await second.engine.tick()
        await second.runner.drain()
        assert len(second.providers.of("nim", "routine")) == 1  # fired once only
        assert set(second.routines()) >= {"Ringkas harian", "Refresher pagi", "Brief pagi"}

    second.run(restarted)


# --------------------------------------------------------------------------
# (7) provider fallback
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(429, headers={"retry-after": "30"}),
        httpx.ReadTimeout("slow"),
        httpx.Response(401, json={"error": "bad key"}),
    ],
    ids=["429", "timeout", "401"],
)
def test_nim_failure_falls_back_to_gemini(make, failure):
    h = make()
    h.providers.script("nim", failure)
    h.providers.script("gemini", "JAWABAN GEMINI", "JAWABAN GEMINI DUA")

    async def scenario():
        await h.send("halo")
        assert [d["text"] for d in h.answers()] == ["JAWABAN GEMINI"]
        assert h.providers.order() == ["nim", "gemini"]
        assert agent_copy.AGENT_BUSY not in h.texts()
        if isinstance(failure, httpx.Response):  # 429 and 401 put NIM on cooldown
            await h.send("halo lagi")
            assert [d["text"] for d in h.answers()] == ["JAWABAN GEMINI DUA"]
            assert h.providers.order() == ["nim", "gemini", "gemini"]

    h.run(scenario)


def test_all_providers_failing_gives_one_busy_line_and_no_crash(make):
    h = make()
    h.providers.script("nim", httpx.Response(500), "NIM SUDAH PULIH")
    h.providers.script("gemini", httpx.Response(503))

    async def scenario():
        await h.send("halo")
        assert h.texts() == [agent_copy.AGENT_BUSY]
        assert agent_copy.AGENT_BUSY.startswith("AI lagi penuh")
        assert h.sends()[0].get("reply_markup") is None
        assert h.store.agent_turns_recent(0, 10) == []  # a failed turn is not kept
        assert h.notes() == []

        await h.send("coba lagi")  # the bot is still alive
        assert [d["text"] for d in h.answers()] == ["NIM SUDAH PULIH"]

    h.run(scenario)


# --------------------------------------------------------------------------
# (8) the agent is off without provider keys: the old behavior
# --------------------------------------------------------------------------


def test_agent_off_saves_free_text_as_a_note_and_baru_still_replies(make):
    h = make(keys=False, lms=False)
    assert "agent" not in h.data

    async def scenario():
        mid = await h.send("catatan biasa tanpa agent")
        capture = h.store.get_capture(mid)
        assert capture is not None and capture.kind == "text"
        assert len(h.notes()) == 1
        assert any("Tersimpan" in t for t in h.texts())
        assert h.providers.calls == []

        await h.send("/baru")
        assert h.texts() == [agent_copy.NEW_CHAT_STARTED]

    h.run(scenario)


# --------------------------------------------------------------------------
# (9) /baru resets the context
# --------------------------------------------------------------------------


def test_baru_command_resets_the_context(make):
    h = make()
    h.providers.script("nim", "JAWABAN SATU", "JAWABAN DUA")

    async def scenario():
        await h.send("pertanyaan pertama")
        await h.send("/baru")
        assert h.texts() == [agent_copy.NEW_CHAT_STARTED]
        await h.send("pertanyaan kedua")
        msgs = h.providers.calls[1]["body"]["messages"]
        assert [m["role"] for m in msgs] == ["system", "user"]
        assert msgs[1]["content"].startswith("pertanyaan kedua\n\n[Info saat ini]\nSekarang: ")

    h.run(scenario)


def test_new_chat_button_resets_the_context(make):
    h = make()
    h.providers.script("nim", "JAWABAN SATU", "JAWABAN DUA")

    async def scenario():
        await h.send("pertanyaan pertama")
        await h.tap("ag:new")
        assert agent_copy.NEW_CHAT_STARTED in h.toasts()
        await h.send("pertanyaan kedua")
        assert [m["role"] for m in h.providers.calls[1]["body"]["messages"]] == ["system", "user"]

    h.run(scenario)


# --------------------------------------------------------------------------
# (10) a non-allowlisted user is dropped
# --------------------------------------------------------------------------


def test_non_allowlisted_user_reaches_neither_api_nor_providers(make):
    server = mcp_files_server()
    h = make(mcp=server)
    h.providers.script("nim", tools_reply(tc("c1", "mcp_delete_file", path="/x.txt")))

    async def scenario():
        await h.send("hapus x.txt")  # the owner creates a pending confirmation
        (confirm,) = h.sends()
        token = rows_of(confirm["reply_markup"])[0][1][1][5:]
        calls_before = len(h.providers.calls)

        results = []
        mids = [
            await h.send("pesan dari orang lain", user_id=OTHER_ID),
        ]
        results.append(list(h.api))
        mids.append(await h.send_raw(user_id=OTHER_ID, **PHOTO))
        results.append(list(h.api))
        mids.append(await h.send("/baru", user_id=OTHER_ID))
        results.append(list(h.api))
        for data in ("ag:s", "ag:new", f"ag:y:{token}", "ag:rt", "ag:lms"):
            await h.tap(data, user_id=OTHER_ID)
            results.append(list(h.api))
        assert all(r == [] for r in results)
        assert len(h.providers.calls) == calls_before  # no provider request
        assert server.calls() == []
        assert h.notes() == [] and all(h.store.get_capture(m) is None for m in mids)

        await h.tap(f"ag:y:{token}")  # the pending action is still the owner's
        assert len(server.calls("delete_file")) == 1

    h.run(scenario)


# --------------------------------------------------------------------------
# (11) forwards, URL-only messages and voice still go to capture
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind,fields",
    [
        ("forward", FORWARD),
        ("link", {"text": "https://example.com/a"}),
        ("voice", VOICE),
    ],
)
def test_forward_url_and_voice_still_go_to_capture(make, kind, fields):
    h = make()

    async def scenario():
        mid = await h.send_raw(**fields)
        capture = h.store.get_capture(mid)
        assert capture is not None and capture.kind == kind
        assert len(h.notes()) == 1
        assert h.answers() == [] and h.texts()
        assert h.providers.calls == []  # the agent never ran

    h.run(scenario)


# --------------------------------------------------------------------------
# (12) MCP down at boot, back later
# --------------------------------------------------------------------------


def files_model(body):
    """Scripted model: uses a file tool when offered, otherwise says files are unavailable."""
    names = {t["function"]["name"] for t in body.get("tools", [])}
    if any(n.startswith("mcp_") for n in names):
        return tools_reply(tc("f1", "mcp_search_files", query="ERD"))
    return "Maaf, akses file lagi tidak tersedia."


def offered(call: dict) -> set[str]:
    return {t["function"]["name"] for t in call["body"].get("tools", [])}


def test_mcp_down_at_boot_the_bot_uses_native_tools_and_says_files_are_unavailable(make):
    server = mcp_files_server()
    server.down = True
    h = make(mcp=server)
    h.providers.script(
        "nim",
        tools_reply(tc("t1", "lms_tugas")),
        lambda body: "TUGAS ADA: " + ("Tugas 1 API" if "Tugas 1 API" in tool_messages(body)["t1"] else "?"),
        files_model,
    )

    async def scenario():
        assert h.agent.registry.mcp_names() == []  # the boot refresh failed, the bot still runs
        await h.send("tugas apa yang ada?")
        assert [d["text"] for d in h.answers()] == ["TUGAS ADA: Tugas 1 API"]

        await h.send("cari file ERD")
        assert [d["text"] for d in h.answers()] == ["Maaf, akses file lagi tidak tersedia."]
        for call in h.providers.calls:
            names = offered(call)
            assert "lms_tugas" in names and not any(n.startswith("mcp_") for n in names)
        assert server.calls() == []

    h.run(scenario)


def test_mcp_tools_appear_after_the_background_refresh_once_the_server_is_back(make):
    server = mcp_files_server()
    server.down = True
    h = make(mcp=server)
    h.providers.script(
        "nim",
        files_model,  # message 1: server still down, inside the retry backoff
        files_model,  # message 2: triggers the background refresh, tools not there yet
        files_model,  # message 3: the MCP tool is offered and called
        lambda body: "KETEMU: " + tool_messages(body)["f1"],
    )

    async def scenario():
        await h.send("cari file ERD")
        attempts = server.attempts
        assert h.agent.registry.mcp_names() == []

        server.down = False
        h.mono[0] += 61  # past the 60 s retry backoff
        await h.send("cari file ERD lagi")  # the refresh runs in the background
        assert h.agent.registry.mcp_names() == ["mcp_search_files", "mcp_delete_file"]
        assert server.attempts > attempts
        assert [d["text"] for d in h.answers()] == ["Maaf, akses file lagi tidak tersedia."]

        await h.send("sekarang cari file ERD")
        assert [d["text"] for d in h.answers()] == ["KETEMU: Ditemukan: laporan-erd.pdf"]
        calls = h.providers.calls
        assert not any(n.startswith("mcp_") for n in offered(calls[0]) | offered(calls[1]))
        assert {"mcp_search_files", "mcp_delete_file"} <= offered(calls[2])
        assert len(server.calls("search_files")) == 1

    h.run(scenario)
