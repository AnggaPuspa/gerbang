"""Phase 5: risk escalation, Drive send, on-demand LMS materials."""
from __future__ import annotations

import asyncio
import os
import tracemalloc
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agent.mcp_client import McpTool
from app.agent.tools import Risk, Tool, ToolContext, ToolRegistry
from app.agent.tools_drive import build_drive_tools
from app.agent.tools_lms_files import build_lms_file_tools, clean_filename
from app.agent.tools_mcp import args_risk, classify_risk
from app.drive.reader import DriveError, DriveReader
from app.lms.models import Material
from app.lms.store import LmsStore

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)
MB = 1024 * 1024


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ risk

@pytest.mark.parametrize(
    "name,ro,dh,expected",
    [
        ("search_files", True, None, Risk.READ),
        ("create_file", None, False, Risk.WRITE),
        ("append_file", False, False, Risk.WRITE),
        ("create_file", None, None, Risk.DESTRUCTIVE),
        ("create_file", None, True, Risk.DESTRUCTIVE),
        ("delete_file", None, False, Risk.DESTRUCTIVE),
        ("move_file", False, False, Risk.DESTRUCTIVE),
        ("replace_content", None, False, Risk.DESTRUCTIVE),
        ("rm", None, False, Risk.DESTRUCTIVE),
    ],
)
def test_classify_risk(name, ro, dh, expected):
    assert classify_risk(name, ro, dh) is expected


@pytest.mark.parametrize(
    "args,expected",
    [
        ({"path": "a.md", "content": "x"}, Risk.WRITE),
        ({"path": "a.md", "overwrite": True}, Risk.DESTRUCTIVE),
        ({"path": "a.md", "overwrite": "true"}, Risk.DESTRUCTIVE),
        ({"path": "a.md", "overwrite": False}, Risk.WRITE),
        ({"path": "a.md", "mode": "replace"}, Risk.DESTRUCTIVE),
        ({"path": "a.md", "mode": "append"}, Risk.WRITE),
        ({"path": "a", "recursive": 1}, Risk.DESTRUCTIVE),
    ],
)
def test_args_risk(args, expected):
    assert args_risk(args) is expected


def _tool(name, risk, risk_fn=None, calls=None):
    async def handler(ctx, args):
        calls.append(args)
        return "ok"

    return Tool(
        name=name, description="d", schema={"type": "object", "properties": {"path": {"type": "string"}, "overwrite": {"type": "boolean"}}},
        risk=risk, handler=handler, status="s", risk_fn=risk_fn,
    )


def test_registry_confirms_only_escalated_calls():
    calls: list = []
    reg = ToolRegistry()
    reg.register(_tool("mcp_create", Risk.WRITE, args_risk, calls))
    ctx = ToolContext({}, None, 1, NOW)

    async def go(raw, mode="chat"):
        ctx.mode = mode
        return await reg.execute(ctx, "mcp_create", raw, deadline=1e12 + 1, tool_timeout=5, output_chars=100)

    import time
    deadline = time.monotonic() + 30

    async def go2(raw, mode="chat"):
        ctx.mode = mode
        return await reg.execute(ctx, "mcp_create", raw, deadline=deadline, tool_timeout=5, output_chars=100)

    assert run(go2('{"path": "a.md"}')).kind == "result"
    out = run(go2('{"path": "a.md", "overwrite": true}'))
    assert out.kind == "confirm" and out.pending is not None
    assert len(calls) == 1
    routine = run(go2('{"path": "a.md", "overwrite": true}', "routine"))
    assert routine.kind == "error" and len(calls) == 1


def test_risk_fn_never_lowers_and_fails_closed():
    t = _tool("x", Risk.DESTRUCTIVE, lambda a: Risk.READ)
    assert t.effective_risk({}) is Risk.DESTRUCTIVE

    def boom(a):
        raise RuntimeError

    assert _tool("y", Risk.WRITE, boom).effective_risk({}) is Risk.DESTRUCTIVE


def test_mcp_describe_shows_paths_but_not_content():
    from app.agent.tools_mcp import _make_describe

    text = _make_describe("move_file")({"from": "a/b.md", "to": "c/d.md", "content": "secret body"})
    assert "from=a/b.md" in text and "to=c/d.md" in text
    assert "secret body" not in text and "11 karakter" in text


# ------------------------------------------------------------- Drive send

class FakeBot:
    def __init__(self, fail=False):
        self.sent: list[dict] = []
        self.fail = fail

    async def send_document(self, **kw):
        if self.fail:
            raise RuntimeError("boom")
        doc = kw["document"]
        content = doc.input_file_content
        data = content.read() if hasattr(content, "read") else content
        self.sent.append({"name": doc.filename, "size": len(data), "caption": kw.get("caption")})


@pytest.fixture
def drive(tmp_path):
    root = tmp_path / "drive"
    (root / "courses").mkdir(parents=True)
    (root / "courses" / "Laporan UAS.pdf").write_bytes(b"%PDF" + b"0" * 2000)
    (root / "state").mkdir()
    (root / "state" / "bridge.db").write_bytes(b"x")
    (root / ".env").write_text("SECRET=1")
    return root


def _send(drive_root, path, bot=None, limit=45 * MB):
    reader = DriveReader(str(drive_root), send_max_bytes=limit)
    tool = build_drive_tools(reader)[0]
    bot = bot or FakeBot()
    ctx = ToolContext({}, bot, 7, NOW)
    return run(tool.handler(ctx, {"path": path})), bot


def test_drive_send_ok_and_strips_prefix(drive):
    for p in ("courses/Laporan UAS.pdf", "/drive/courses/Laporan UAS.pdf"):
        text, bot = _send(drive, p)
        assert text.startswith("Terkirim: Laporan UAS.pdf")
        assert bot.sent[0]["size"] == 2004


@pytest.mark.parametrize(
    "path", ["../x", "courses/../../x", "C:/x", "a\\b", "state/bridge.db", ".env", ""]
)
def test_drive_send_refuses_unsafe_paths(drive, path):
    text, bot = _send(drive, path)
    assert not bot.sent and "Terkirim" not in text


def test_drive_send_not_found_suggests_close_match(drive):
    text, bot = _send(drive, "courses/laporan uas")
    assert not bot.sent and "courses/Laporan UAS.pdf" in text


def test_drive_send_too_large_and_telegram_failure(drive):
    text, bot = _send(drive, "courses/Laporan UAS.pdf", limit=100)
    assert "melebihi batas" in text and not bot.sent
    text, bot = _send(drive, "courses/Laporan UAS.pdf", bot=FakeBot(fail=True))
    assert "Gagal mengirim" in text


def test_drive_send_symlink_escape_refused(drive, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("nope")
    try:
        os.symlink(outside, drive / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    text, bot = _send(drive, "link.txt")
    assert not bot.sent


def test_reader_disabled_when_root_missing(tmp_path):
    r = DriveReader(str(tmp_path / "nope"), send_max_bytes=10)
    with pytest.raises(DriveError):
        r.resolve("a.md")


# ---------------------------------------------------------------- LMS files

class FakeClient:
    def __init__(self, payload=b"data" * 1000, fail=None):
        self.payload = payload
        self.fail = fail
        self.calls = 0

    async def download_file(self, url, max_bytes, sink=None):
        self.calls += 1
        if self.fail:
            raise self.fail
        if len(self.payload) > max_bytes:
            from app.lms.client import LmsDownloadRefused

            raise LmsDownloadRefused("too large")
        for i in range(0, len(self.payload), 64 * 1024):
            sink(self.payload[i : i + 64 * 1024])
        return b""


def _material(i, name, course="Pemrograman Web", size=4000):
    return Material(
        key=f"1:{i}:{name}", course_id=1, course_name=course, section="s",
        module_name=name.rsplit(".", 1)[0], modname="resource", file_name=name,
        file_url=f"https://lms.example.ac.id/pluginfile.php/{i}/{name}", file_size=size,
    )


def _ctx(tmp_path, materials, client=None, mode="chat", bot=None, with_dir=True):
    store = LmsStore(":memory:")
    store.upsert_materials(materials, int(NOW.timestamp()) - 3600, baseline=False)
    store.set_state("last_ok_ts", "1")
    materi = tmp_path / "materi"
    if with_dir:
        materi.mkdir(exist_ok=True)
    cfg = SimpleNamespace(base_url="https://lms.example.ac.id", materi_dir=str(materi))
    sync = SimpleNamespace(store=store, config=cfg, client=client or FakeClient())
    settings = SimpleNamespace(agent_routine_max_downloads=2, lms_ondemand_max_mb=45)
    bot_data = {"lms_sync": sync, "settings": settings}
    return ToolContext(bot_data, bot or FakeBot(), 7, NOW, mode), materi


def _tools():
    return {t.name: t for t in build_lms_file_tools()}


def test_materi_ambil_single_match_saves_and_sends(tmp_path):
    ctx, materi = _ctx(tmp_path, [_material(1, "Modul Laravel.pdf"), _material(2, "Slide Basis Data.pdf")])
    out = run(_tools()["lms_materi_ambil"].handler(ctx, {"query": "modul laravel"}))
    assert "disimpan di Drive" in out and "dikirim ke Telegram" in out
    saved = materi / "pemrograman-web" / "Modul Laravel.pdf"
    assert saved.read_bytes() == b"data" * 1000
    assert ctx.bot.sent[0]["name"] == "Modul Laravel.pdf"


def test_materi_ambil_never_overwrites(tmp_path):
    ctx, materi = _ctx(tmp_path, [_material(1, "Modul.pdf")])
    t = _tools()["lms_materi_ambil"]
    run(t.handler(ctx, {"query": "modul", "destination": "drive"}))
    run(t.handler(ctx, {"query": "modul", "destination": "drive"}))
    files = sorted(p.name for p in (materi / "pemrograman-web").iterdir())
    assert files == ["Modul-2.pdf", "Modul.pdf"]


def test_materi_ambil_ambiguous_lists_then_choice(tmp_path):
    ctx, materi = _ctx(tmp_path, [_material(1, "Modul Laravel 1.pdf"), _material(2, "Modul Laravel 2.pdf")])
    t = _tools()["lms_materi_ambil"]
    client = ctx.bot_data["lms_sync"].client
    out = run(t.handler(ctx, {"query": "modul laravel"}))
    assert "1. " in out and "2. " in out and client.calls == 0
    out = run(t.handler(ctx, {"choice": 2, "destination": "telegram"}))
    assert client.calls == 1 and "dikirim ke Telegram" in out
    assert run(t.handler(ctx, {"choice": 9})).startswith("Pilihan tidak valid")


def test_materi_ambil_refusals(tmp_path):
    ctx, _ = _ctx(tmp_path, [_material(1, "tool.exe"), _material(2, "Besar.pdf", size=60 * MB)])
    t = _tools()["lms_materi_ambil"]
    assert "tidak diizinkan" in run(t.handler(ctx, {"query": "tool"}))
    assert "melebihi batas" in run(t.handler(ctx, {"query": "besar"}))
    assert "Tidak ada materi" in run(t.handler(ctx, {"query": "zzz"}))
    assert ctx.bot_data["lms_sync"].client.calls == 0


def test_materi_ambil_big_telegram_needs_drive(tmp_path):
    big = _material(1, "Video.zip", size=20 * MB)
    ctx, materi = _ctx(tmp_path, [big], with_dir=False)
    out = run(_tools()["lms_materi_ambil"].handler(ctx, {"query": "video", "destination": "telegram"}))
    assert "terlalu besar" in out and not ctx.bot.sent


def test_materi_ambil_failure_leaves_no_partial_file(tmp_path):
    from app.lms.client import LmsNetworkError

    ctx, materi = _ctx(tmp_path, [_material(1, "Modul.pdf")], client=FakeClient(fail=LmsNetworkError("x")))
    out = run(_tools()["lms_materi_ambil"].handler(ctx, {"query": "modul", "destination": "drive"}))
    assert out.startswith("Gagal mengunduh")
    assert not any(materi.rglob("*.pdf")) and not any(materi.rglob("*.tmp"))


def test_routine_download_cap(tmp_path):
    mats = [_material(i, f"Bab {i}.pdf") for i in range(1, 5)]
    ctx, _ = _ctx(tmp_path, mats, mode="routine")
    t = _tools()["lms_materi_ambil"]
    results = [run(t.handler(ctx, {"query": f"bab {i}", "destination": "drive"})) for i in range(1, 4)]
    assert "disimpan" in results[0] and "disimpan" in results[1]
    assert "Batas unduhan" in results[2]


def test_materi_baru_lists_only_post_baseline(tmp_path):
    ctx, _ = _ctx(tmp_path, [_material(1, "Modul Laravel.pdf")])
    out = run(_tools()["lms_materi_baru"].handler(ctx, {}))
    assert "Modul Laravel" in out
    assert "Tidak ada materi baru" in run(_tools()["lms_materi_baru"].handler(ctx, {"course": "kimia"}))


def test_clean_filename():
    assert clean_filename("../../etc/pass wd.PDF") == "pass wd.pdf"
    assert clean_filename("a/b\\c<>.docx") == "c.docx"
    assert clean_filename("") == "materi"


def test_large_download_streams_with_low_peak_memory(tmp_path):
    payload = b"z" * (30 * MB)
    ctx, materi = _ctx(
        tmp_path, [_material(1, "Besar.pdf", size=len(payload))], client=FakeClient(payload=payload)
    )
    # Keep the payload out of the measurement: only allocations made during the call count.
    tracemalloc.start()
    tracemalloc.reset_peak()
    base = tracemalloc.get_traced_memory()[0]
    run(_tools()["lms_materi_ambil"].handler(ctx, {"query": "besar", "destination": "drive"}))
    peak = tracemalloc.get_traced_memory()[1] - base
    tracemalloc.stop()
    assert (materi / "pemrograman-web" / "Besar.pdf").stat().st_size == len(payload)
    assert peak < 8 * MB

def test_memory_overview_reports_down_when_discovery_degraded():
    from app.agent.tools_memory import ERR_DOWN, build_memory_tools

    class Reader:
        discovery_degraded = True

        def assert_bank_allowed(self, bank):
            return None

        async def discover_banks(self, force=False):
            return ("personal",)

    tools = {t.name: t for t in build_memory_tools(Reader(), object())}
    ctx = ToolContext({}, None, 1, NOW)
    out = run(tools["memory_overview"].handler(ctx, {"bank": "app-alpha"}))
    assert out == ERR_DOWN
