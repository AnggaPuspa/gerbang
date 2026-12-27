"""End-to-end check: the real gerbang-drive ASGI app behind the gateway, all in one process.

Run it with the Drive repo's interpreter (it has the mcp SDK; the gateway deps are importable there too):

    cd ../gerbang-drive && .venv/bin/python ../gerbang-gateway/tools/e2e_local.py

Drive path: DRIVE_MCP_SERVER_PATH (default: ../gerbang-drive next to this repo).
Real: the Drive ASGI app (tools, snapshot reader, live LMS client, host check, bearer auth) and the gateway app.
Mocked: Hindsight (tests/upstream_mock.py) and Moodle (httpx.MockTransport). No network is used.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

GATEWAY = Path(__file__).resolve().parent.parent
DRIVE = Path(os.environ.get("DRIVE_MCP_SERVER_PATH") or GATEWAY.parent / "gerbang-drive").resolve()
sys.path[:0] = [str(DRIVE), str(GATEWAY)]

import httpx  # noqa: E402

from app.config import Settings as DriveSettings  # noqa: E402  (Drive package)
from app.main import create_app as create_drive_app  # noqa: E402
from gateway.app import create_app as create_gateway_app  # noqa: E402
from gateway.config import Settings as GatewaySettings  # noqa: E402
from gateway.hashpw import hash_password  # noqa: E402
from gateway.oauth.store import hash_token  # noqa: E402

BASE = "https://mcp.example.com"
DRIVE_TOKEN = "drive-e2e-token-0123456789abcdef"
HINDSIGHT_KEY = "upstream-secret-key-value"
LMS_BASE = "https://lms.example.ac.id"
WS_TOKEN = "ws-secret-token-1234567890abcdef"
H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
STAGE2 = ("lms_jadwal,lms_tugas,lms_cari_materi,lms_status,lms_tugas_detail,lms_baca_materi,"
          "lms_materi_baru,lms_pengumuman,lms_quiz")
HINDSIGHT_TOOLS = ["list_banks", "recall", "reflect", "retain"]


def _load_upstream_mock() -> Any:
    spec = importlib.util.spec_from_file_location("gw_upstream_mock", GATEWAY / "tests" / "upstream_mock.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["gw_upstream_mock"] = module
    spec.loader.exec_module(module)
    return module


class Moodle:
    def __init__(self) -> None:
        now = int(time.time())
        self.functions: list[str] = []
        self.fixtures: dict[str, Any] = {
            "core_webservice_get_site_info": {"userid": 7, "fullname": "Budi"},
            "core_enrol_get_users_courses": [{"id": 11, "fullname": "IF1 - Pemrograman Web", "shortname": "WEB"}],
            "mod_quiz_get_quizzes_by_courses": {"quizzes": [
                {"id": 1, "course": 11, "coursemodule": 401, "name": "Kuis E2E", "timeopen": now - 3600,
                 "timeclose": now + 7200, "timelimit": 1800}]},
        }

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        name = form["wsfunction"][0]
        self.functions.append(name)
        return httpx.Response(200, json=self.fixtures[name])


def write_snapshot(root: Path) -> None:
    now = time.time()
    folder = root / "courses" / "_lms"
    folder.mkdir(parents=True)
    data = {
        "schema_version": 1, "timezone": "Asia/Makassar",
        "courses": [{"id": 11, "shortname": "WEB", "name": "Pemrograman Web"}],
        "schedule": [],
        "assignments": [{"id": "assign:1", "course_id": 11, "course": "Pemrograman Web", "name": "Tugas E2E",
                         "deadline_ts": int(now + 5 * 3600), "deadline": "2099-01-01T00:00+08:00", "url": ""}],
        "materials": [],
    }
    (folder / "snapshot.json").write_text(json.dumps(data), encoding="utf-8")


def drive_app(tmp: Path, hosts: tuple[str, ...], moodle: Moodle) -> Any:
    root = tmp / "drive"
    write_snapshot(root)
    settings = DriveSettings(
        drive_mcp_token=DRIVE_TOKEN, drive_root=root, state_db=tmp / "state" / "bridge.db",
        allowed_hosts=hosts, hindsight_api_url="", hindsight_api_key="",
        lms_live_enabled=True, lms_ws_token=WS_TOKEN, lms_base_url=LMS_BASE,
    )
    return create_drive_app(settings, lms_transport=httpx.MockTransport(moodle))


@asynccontextmanager
async def running(app: Any) -> Any:
    inner = getattr(app, "app", app)
    async with inner.router.lifespan_context(inner):
        yield


class Rig:
    def __init__(self, tmp: Path, drive_transport: httpx.AsyncBaseTransport, extra_env: dict[str, str]) -> None:
        mod = _load_upstream_mock()
        self.hindsight = mod.UpstreamMock(HINDSIGHT_KEY)
        env = {
            "PUBLIC_BASE_URL": BASE, "OWNER_PASSWORD_HASH": hash_password("pw-for-e2e-0123456789", n=2**4),
            "SESSION_SECRET": "s" * 40, "UPSTREAM_API_KEY": HINDSIGHT_KEY, "STATE_DIR": str(tmp / "gw-state"),
            "DRIVE_UPSTREAM_ENABLED": "true", "DRIVE_UPSTREAM_MCP_URL": "http://drive-mcp:8000/mcp",
            "DRIVE_UPSTREAM_TOKEN": DRIVE_TOKEN, "LMS_TOOL_ALLOWLIST": STAGE2,
            "WRITE_BANK_ALLOWLIST": "personal", **extra_env,
        }
        up = httpx.AsyncClient(transport=mod.StreamingASGITransport(self.hindsight), base_url="http://upstream")
        dr = httpx.AsyncClient(transport=drive_transport, base_url="http://drive-mcp:8000")
        self.app = create_gateway_app(GatewaySettings.from_env(env), upstream_client=up, drive_client=dr)
        self.client = httpx.AsyncClient(transport=mod.StreamingASGITransport(self.app), base_url=BASE)
        self.token = "e2e-oauth-token"
        self.app.state.db.execute(
            "INSERT INTO access_tokens(token_hash, client_id, resource, scope, family_id, expires_at, revoked)"
            " VALUES (?,?,?,?,?,?,0)",
            (hash_token(self.token), "client-1", f"{BASE}/mcp", "mcp", "fam", self.app.state.clock() + 3600))

    async def rpc(self, method: str, params: dict[str, Any] | None = None, mid: int = 1) -> dict[str, Any]:
        payload = {"jsonrpc": "2.0", "id": mid, "method": method, **({"params": params} if params else {})}
        r = await self.client.post("/mcp", json=payload, headers={**H, "Authorization": f"Bearer {self.token}"})
        text = r.text
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
        return json.loads(text)

    async def call(self, name: str, **args: Any) -> dict[str, Any]:
        return await self.rpc("tools/call", {"name": name, "arguments": args})

    async def tools(self) -> list[str]:
        return [t["name"] for t in (await self.rpc("tools/list"))["result"]["tools"]]


def text_of(reply: dict[str, Any]) -> str:
    return reply["result"]["content"][0]["text"]


async def scenario_main(tmp: Path) -> None:
    moodle = Moodle()
    app = drive_app(tmp, ("drive-mcp", "localhost"), moodle)
    async with running(app):
        rig = Rig(tmp, httpx.ASGITransport(app=app), {})
        names = await rig.tools()
        lms = [n for n in names if n.startswith("lms_")]
        assert names[:4] == HINDSIGHT_TOOLS, names
        assert lms == sorted(STAGE2.split(",")), lms
        assert not {"write_file", "lms_tugas_kumpul", "lms_nilai"} & set(names), names
        print("tools/list:", names)

        status = await rig.call("lms_status")
        assert status["result"]["isError"] is False, status
        tugas = await rig.call("lms_tugas")
        assert "Tugas E2E" in json.dumps(tugas), tugas
        print("lms_tugas: snapshot data returned through the gateway")

        quiz = await rig.call("lms_quiz")
        assert quiz["result"]["isError"] is False and "Kuis E2E" in text_of(quiz), quiz
        assert "mod_quiz_get_quizzes_by_courses" in moodle.functions
        print("lms_quiz: live call reached the mocked Moodle through gateway and Drive")

        for name in ("write_file", "lms_tugas_kumpul", "lms_nilai"):
            denied = await rig.call(name, path="x", content="y")
            assert denied["error"]["code"] == -32602 and "Unknown tool" in denied["error"]["message"], denied
        print("write_file, lms_tugas_kumpul, lms_nilai: Unknown tool (never forwarded)")

        before = len(rig.hindsight.tool_calls())
        ok = await rig.call("retain", content="c", bank_id="personal")
        assert "error" not in ok, ok
        bad = await rig.call("retain", content="c", bank_id="other")
        assert "error" in bad or bad["result"].get("isError"), bad
        assert rig.hindsight.tool_calls()[before:] == ["retain"], rig.hindsight.tool_calls()
        print("retain: allowed bank forwarded, other bank refused")
        await rig.client.aclose()


async def scenario_421(tmp: Path) -> None:
    app = drive_app(tmp, ("localhost",), Moodle())
    async with running(app):
        direct = await httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://drive-mcp:8000").post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**H, "Authorization": f"Bearer {DRIVE_TOKEN}"})
        assert direct.status_code == 421, direct.status_code
        rig = Rig(tmp, httpx.ASGITransport(app=app), {})
        assert await rig.tools() == HINDSIGHT_TOOLS
        print("Drive without drive-mcp in MCP_ALLOWED_HOSTS: HTTP 421; gateway still serves the Hindsight tools")
        await rig.client.aclose()


async def scenario_drive_down(tmp: Path) -> None:
    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("drive is down", request=request)

    rig = Rig(tmp, Down(), {})
    assert await rig.tools() == HINDSIGHT_TOOLS
    recalled = await rig.call("recall", query="q", bank_id="personal")
    assert "error" not in recalled, recalled
    down = await rig.call("lms_status")
    assert down["result"]["isError"] is True, down
    print("Drive unreachable: tools/list and Hindsight still work, LMS call returns a tool error")
    await rig.client.aclose()


async def main() -> None:
    for scenario in (scenario_main, scenario_421, scenario_drive_down):
        with tempfile.TemporaryDirectory() as tmp:
            await scenario(Path(tmp))
    print("E2E OK (real Drive app, mocked Hindsight and Moodle)")


if __name__ == "__main__":
    asyncio.run(main())
