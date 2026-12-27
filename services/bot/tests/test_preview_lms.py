"""lms_materi_ambil with the preview destination and preview buttons after saving."""
from __future__ import annotations

import json

import pytest

from app.agent.mcp_client import McpError, McpResult
from app.agent.preview import PreviewService
from app.lms.client import LmsError
from tests.test_phase5_actions import FakeClient, _ctx, _material, _tools, run

URL = "https://drive-mcp.example.id/p/AbCdEf0123456789xyz"


class FakeMcp:
    def __init__(self, reply=None, exc=None):
        self.reply = reply or McpResult(
            json.dumps({"ok": True, "url": URL, "type": "pdf", "filename": "Modul.pdf"}), False
        )
        self.exc = exc
        self.calls: list[dict] = []

    async def call_tool(self, name, args, *, retry_on_network):
        self.calls.append(args)
        if self.exc:
            raise self.exc
        return self.reply


def setup(tmp_path, name="Modul.pdf", mcp=None, mode="chat", with_dir=True, enabled=True):
    ctx, materi = _ctx(tmp_path, [_material(1, name)], mode=mode, with_dir=with_dir)
    mcp = mcp or FakeMcp()
    ctx.bot_data["preview"] = PreviewService(mcp, enabled=enabled, timeout=0.5)
    return ctx, materi, mcp


def ambil(ctx, **args):
    args.setdefault("query", "modul")
    return run(_tools()["lms_materi_ambil"].handler(ctx, args))


def test_schema_has_preview_destination():
    schema = _tools()["lms_materi_ambil"].schema
    assert "preview" in schema["properties"]["destination"]["enum"]


def test_preview_saves_under_materi_attaches_button_and_sends_nothing(tmp_path):
    ctx, materi, mcp = setup(tmp_path)
    out = ambil(ctx, destination="preview")
    assert (materi / "pemrograman-web" / "Modul.pdf").exists()
    assert mcp.calls == [{"path": "courses/_materi/pemrograman-web/Modul.pdf"}]
    assert [b.url for b in ctx.preview_buttons] == [URL]
    assert ctx.bot.sent == [] and "AbCdEf" not in out and "Buka PDF" in out


def test_preview_reuses_existing_file(tmp_path):
    ctx, materi, mcp = setup(tmp_path)
    ambil(ctx, destination="preview")
    client = ctx.bot_data["lms_sync"].client
    first = client.calls
    out = ambil(ctx, destination="preview")
    assert client.calls == first  # no second download
    assert sorted(p.name for p in (materi / "pemrograman-web").iterdir()) == ["Modul.pdf"]
    assert "sudah ada" in out and len(mcp.calls) == 2


def test_preview_does_not_reuse_file_with_different_size(tmp_path):
    ctx, materi, mcp = setup(tmp_path)
    old = materi / "pemrograman-web"
    old.mkdir(parents=True)
    (old / "Modul.pdf").write_bytes(b"x")  # same name, different content
    out = ambil(ctx, destination="preview")
    assert (old / "Modul.pdf").read_bytes() == b"x"
    assert (old / "Modul-2.pdf").exists() and "sudah ada" not in out
    assert mcp.calls == [{"path": "courses/_materi/pemrograman-web/Modul-2.pdf"}]


@pytest.mark.parametrize("name", ["Slide.pptx", "Modul.doc", "Arsip.zip", "Data.xls"])
def test_preview_unsupported_extension_explains_and_does_not_download(tmp_path, name):
    ctx, materi, mcp = setup(tmp_path, name=name)
    out = ambil(ctx, query=name.split(".")[0], destination="preview")
    assert "telegram" in out and mcp.calls == [] and not ctx.preview_buttons
    assert ctx.bot_data["lms_sync"].client.calls == 0


def test_preview_when_materi_dir_missing(tmp_path):
    ctx, materi, mcp = setup(tmp_path, with_dir=False)
    out = ambil(ctx, destination="preview")
    assert "belum aktif" in out and mcp.calls == [] and not ctx.preview_buttons


def test_preview_when_service_missing_or_disabled(tmp_path):
    ctx, _, mcp = setup(tmp_path, enabled=False)
    assert "telegram" in ambil(ctx, destination="preview") and mcp.calls == []
    (tmp_path / "x").mkdir()
    ctx2, _ = _ctx(tmp_path / "x", [_material(1, "Modul.pdf")])
    assert "telegram" in ambil(ctx2, destination="preview")


def test_preview_in_routine_mode_refused(tmp_path):
    ctx, _, mcp = setup(tmp_path, mode="routine")
    out = ambil(ctx, destination="preview")
    assert "rutinitas" in out and mcp.calls == [] and not ctx.preview_buttons


def test_preview_server_failure_reports_and_keeps_file(tmp_path):
    ctx, materi, _ = setup(tmp_path, mcp=FakeMcp(exc=McpError("Unknown tool")))
    out = ambil(ctx, destination="preview")
    assert (materi / "pemrograman-web" / "Modul.pdf").exists()
    assert "Pratinjau belum bisa" in out and not ctx.preview_buttons


@pytest.mark.parametrize("dest", ["drive", "both"])
def test_drive_and_both_add_button(tmp_path, dest):
    ctx, materi, mcp = setup(tmp_path)
    out = ambil(ctx, destination=dest)
    assert [b.url for b in ctx.preview_buttons] == [URL] and "AbCdEf" not in out
    assert bool(ctx.bot.sent) == (dest == "both")


@pytest.mark.parametrize("dest", ["drive", "both"])
def test_preview_failure_does_not_fail_download(tmp_path, dest):
    ctx, materi, _ = setup(tmp_path, mcp=FakeMcp(exc=McpError("Unknown tool")))
    out = ambil(ctx, destination=dest)
    assert "disimpan di Drive" in out and not ctx.preview_buttons
    assert "Pratinjau" not in out
    assert (materi / "pemrograman-web" / "Modul.pdf").exists()


def test_drive_unsupported_ext_has_no_server_call(tmp_path):
    ctx, _, mcp = setup(tmp_path, name="Slide.pptx")
    out = ambil(ctx, query="slide", destination="drive")
    assert "disimpan di Drive" in out and mcp.calls == []


def test_telegram_destination_unchanged(tmp_path):
    ctx, materi, mcp = setup(tmp_path)
    out = ambil(ctx, destination="telegram")
    assert "dikirim ke Telegram" in out and mcp.calls == [] and not ctx.preview_buttons
    assert ctx.bot.sent[0]["name"] == "Modul.pdf"


@pytest.mark.parametrize("dest", ["drive", "both"])
def test_routine_never_attaches_button(tmp_path, dest):
    ctx, _, mcp = setup(tmp_path, mode="routine")
    ambil(ctx, destination=dest)
    assert mcp.calls == [] and not ctx.preview_buttons


def test_download_failure_attaches_nothing(tmp_path):
    ctx, _ = _ctx(tmp_path, [_material(1, "Modul.pdf")], client=FakeClient(fail=LmsError("x")))
    mcp = FakeMcp()
    ctx.bot_data["preview"] = PreviewService(mcp, True, timeout=0.5)
    assert "Gagal" in ambil(ctx, destination="preview")
    assert mcp.calls == [] and not ctx.preview_buttons
