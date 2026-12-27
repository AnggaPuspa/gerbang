"""Binary upload endpoint: PUT|POST /upload (streaming, no-clobber, validation, audit)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.config import ConfigError, Settings
from app.main import create_app
from app.upload import sniff
from app.writer import TMP_PREFIX, DriveWriter, _numbered, write_supported
from tests.conftest import TOKEN
from tests.test_write_tools import PREVIEW_TOOLS, READ_TOOLS, WRITE_TOOLS, payload, rpc

pytestmark = pytest.mark.skipif(not write_supported(), reason="needs POSIX dir_fd support")

AUTH = {"Authorization": f"Bearer {TOKEN}"}
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 12 + bytes(range(256)) * 1200  # ~300 KB
PNG = b"\x89PNG\r\n\x1a\n" + b"data" * 100
PDF = b"%PDF-1.7\n" + os.urandom(150_000) + b"\n%%EOF\n"


@pytest.fixture
def wsettings(settings: Settings) -> Settings:
    return replace(settings, write_enabled=True)


@pytest.fixture
def client(wsettings: Settings):
    with TestClient(create_app(wsettings)) as c:
        yield c


def up(client, path, data=b"", method="PUT", headers=None, **params):
    return client.request(
        method, "/upload", params={"path": path, **params}, content=data,
        headers={**AUTH, **(headers or {})},
    )


def tmp_files(root: Path) -> list[Path]:
    return [p for p in root.rglob(f"{TMP_PREFIX}*")]


def test_valid_jpg_and_pdf_byte_for_byte(client, drive_root: Path) -> None:
    r = up(client, "inbox/telegram/foto.jpg", JPG)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "created"
    assert body["path"] == body["requested_path"] == "inbox/telegram/foto.jpg"
    assert body["name"] == body["requested_name"] == "foto.jpg"
    assert body["size"] == len(JPG)
    assert body["sha256"] == hashlib.sha256(JPG).hexdigest()
    assert body["content_type_detected"] == "image/jpeg"
    f = drive_root / "inbox/telegram/foto.jpg"
    assert f.read_bytes() == JPG
    assert (f.stat().st_mode & 0o777) == 0o664
    assert ((drive_root / "inbox").stat().st_mode & 0o777) == 0o775

    r = up(client, "dokumen/laporan.pdf", PDF, method="POST")
    assert r.status_code == 201
    assert (drive_root / "dokumen/laporan.pdf").read_bytes() == PDF
    assert r.json()["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert not tmp_files(drive_root)


def test_chunked_body_without_content_length(client, drive_root: Path) -> None:
    def gen():
        for i in range(0, len(PDF), 10_000):
            yield PDF[i : i + 10_000]

    r = client.put("/upload", params={"path": "a/b.pdf"}, content=gen(), headers=AUTH)
    assert r.status_code == 201
    assert (drive_root / "a/b.pdf").read_bytes() == PDF


def test_collision_renames_and_keeps_old(client, drive_root: Path) -> None:
    first, second, third = PDF, PDF + b"2", PDF + b"33"
    assert up(client, "d/x.pdf", first).json()["status"] == "created"
    r2 = up(client, "d/x.pdf", second)
    assert r2.status_code == 201
    assert r2.json()["status"] == "renamed"
    assert r2.json()["path"] == "d/x-2.pdf"
    assert r2.json()["requested_name"] == "x.pdf"
    r3 = up(client, "d/x.pdf", third, on_conflict="rename")
    assert r3.json()["path"] == "d/x-3.pdf"
    assert (drive_root / "d/x.pdf").read_bytes() == first
    assert (drive_root / "d/x-2.pdf").read_bytes() == second
    assert (drive_root / "d/x-3.pdf").read_bytes() == third


def test_rename_skips_folder_and_symlink_names(client, drive_root: Path, tmp_path: Path) -> None:
    (drive_root / "d").mkdir()
    (drive_root / "d/x.pdf").mkdir()
    (drive_root / "d/x-2.pdf").symlink_to(tmp_path / "nowhere")
    r = up(client, "d/x.pdf", PDF)
    assert r.json()["path"] == "d/x-3.pdf"
    assert not (tmp_path / "nowhere").exists()


def test_concurrent_same_name_all_kept(wsettings: Settings, drive_root: Path) -> None:
    with TestClient(create_app(wsettings)) as client:
        n = 12
        payloads = [PDF + str(i).encode() for i in range(n)]

        def go(i: int) -> dict:
            return up(client, "race/f.pdf", payloads[i]).json()

        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(go, range(n)))
    paths = {r["path"] for r in results}
    assert len(paths) == n
    stored = sorted((drive_root / "race").iterdir())
    assert len(stored) == n
    assert {p.read_bytes() for p in stored} == set(payloads)


def test_overwrite_explicit(client, drive_root: Path) -> None:
    (drive_root / "d").mkdir()
    old = drive_root / "d/x.pdf"
    old.write_bytes(b"old")
    os.chmod(old, 0o600)
    r = up(client, "d/x.pdf", PDF, on_conflict="overwrite")
    assert r.status_code == 201 and r.json()["status"] == "overwritten"
    assert old.read_bytes() == PDF
    assert (old.stat().st_mode & 0o777) == 0o600
    r = up(client, "d/x.pdf", PDF + b"z", overwrite="true")
    assert r.json()["status"] == "overwritten" and r.json()["path"] == "d/x.pdf"
    assert up(client, "d/new.pdf", PDF, overwrite="true").json()["status"] == "created"
    assert not tmp_files(drive_root)


def test_overwrite_refuses_folder_and_symlink(client, drive_root: Path, tmp_path: Path) -> None:
    (drive_root / "d").mkdir()
    (drive_root / "d/dir.pdf").mkdir()
    victim = tmp_path / "victim.pdf"
    victim.write_bytes(b"keep")
    (drive_root / "d/link.pdf").symlink_to(victim)
    assert up(client, "d/dir.pdf", PDF, overwrite="true").status_code == 400
    r = up(client, "d/link.pdf", PDF, overwrite="true")
    assert r.status_code == 403 and r.json()["error"] == "symlink_not_allowed"
    assert victim.read_bytes() == b"keep"
    assert not tmp_files(drive_root)


def test_reject_conflict(client, drive_root: Path) -> None:
    assert up(client, "d/x.pdf", PDF).status_code == 201
    r = up(client, "d/x.pdf", PDF + b"2", on_conflict="reject")
    assert r.status_code == 409 and r.json()["error"] == "conflict"
    assert sorted(p.name for p in (drive_root / "d").iterdir()) == ["x.pdf"]


@pytest.mark.parametrize(
    "params",
    [
        {"on_conflict": "rename", "overwrite": "true"},
        {"on_conflict": "reject", "overwrite": "true"},
        {"on_conflict": "overwrite", "overwrite": "false"},
        {"on_conflict": "bogus"},
        {"overwrite": "maybe"},
    ],
)
def test_bad_params(client, drive_root: Path, params) -> None:
    r = up(client, "d/x.pdf", PDF, **params)
    assert r.status_code == 400 and r.json()["error"] == "bad_request"
    assert not (drive_root / "d").exists()


def test_missing_path_and_empty_body(client, drive_root: Path) -> None:
    r = client.put("/upload", content=PDF, headers=AUTH)
    assert r.status_code == 400 and r.json()["error"] == "bad_request"
    r = up(client, "d/x.pdf", b"")
    assert r.status_code == 400 and r.json()["error"] == "empty_body"
    assert not (drive_root / "d").exists()


def test_invalid_content_length(wsettings: Settings) -> None:
    with TestClient(create_app(wsettings)) as client:
        r = up(client, "d/x.pdf", PDF, headers={"Content-Length": "12abc"})
        assert r.status_code in (400, 413)  # h11 may reject first; the app returns 400


def test_too_large_by_content_length_not_consumed(wsettings: Settings, drive_root: Path) -> None:
    s = replace(wsettings, upload_max_mb=0.001)  # 1048 bytes
    app = create_app(s)
    consumed: list[int] = []

    async def run() -> int:
        sent = {"n": 0}

        async def receive():
            sent["n"] += 1
            consumed.append(sent["n"])
            return {"type": "http.request", "body": b"%PDF-" + b"x" * 5000, "more_body": False}

        out: list[dict] = []

        async def send(m):
            out.append(m)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT",
            "path": "/upload", "raw_path": b"/upload", "root_path": "", "scheme": "http",
            "query_string": b"path=d/x.pdf", "server": ("drive-mcp", 8000),
            "client": ("192.0.2.4", 1),
            "headers": [(b"host", b"drive-mcp:8000"), (b"authorization", AUTH["Authorization"].encode()),
                        (b"content-length", b"5005")],
        }
        await app(scope, receive, send)
        return next(m["status"] for m in out if m["type"] == "http.response.start")

    async def lifespan_run() -> int:
        return await run()

    assert asyncio.run(lifespan_run()) == 413
    assert consumed == []
    assert not (drive_root / "d").exists()


def test_too_large_streamed_without_content_length(wsettings: Settings, drive_root: Path) -> None:
    s = replace(wsettings, upload_max_mb=0.1)
    limit = s.upload_max_bytes

    def gen():
        yield b"%PDF-"
        for _ in range(10):
            yield b"x" * (limit // 4)

    with TestClient(create_app(s)) as client:
        r = client.put("/upload", params={"path": "d/big.pdf"}, content=gen(), headers=AUTH)
        assert r.status_code == 413 and r.json()["error"] == "too_large"
        # exactly at the limit is accepted
        r = up(client, "d/ok.pdf", b"%PDF-" + b"y" * (limit - 5))
        assert r.status_code == 201
    assert sorted(p.name for p in (drive_root / "d").iterdir()) == ["ok.pdf"]


@pytest.mark.parametrize(
    "name",
    ["a.exe", "a.py", "a.db", "noext", "a.pdf.exe", "a.sh", ".pdf", "a.pdf.", "a.PDF.exe", "a.sqlite"],
)
def test_denied_names(client, drive_root: Path, name: str) -> None:
    r = up(client, f"d/{name}", PDF)
    assert r.status_code in (400, 403, 415), r.text
    assert not (drive_root / "d").exists()


def test_extension_error_code(client) -> None:
    r = up(client, "d/a.exe", b"MZ" + b"0" * 30)
    assert r.status_code == 415 and r.json()["error"] == "extension_not_allowed"
    r = up(client, "d/a.db", PDF)
    assert r.status_code == 403 and r.json()["error"] == "protected_path"


def test_extension_case_insensitive(client, drive_root: Path) -> None:
    assert up(client, "d/A.PDF", PDF).status_code == 201
    assert up(client, "d/B.JPG", JPG).status_code == 201


@pytest.mark.parametrize(
    "name,data",
    [
        ("x.pdf", PNG),
        ("x.png", PDF),
        ("x.jpg", PNG),
        ("x.gif", JPG),
        ("x.webp", PNG),
        ("x.heic", JPG),
        ("x.docx", PDF),
        ("x.doc", b"PK\x03\x04" + b"0" * 30),
        ("x.txt", b"hello\x00world" + b"a" * 30),
        ("x.csv", b"a" * 100_000 + b"\x00" + b"b"),
        ("x.md", b"\x00"),
        ("x.pdf", b"%PD"),
    ],
)
def test_content_mismatch(client, drive_root: Path, name: str, data: bytes) -> None:
    r = up(client, f"d/{name}", data)
    assert r.status_code == 415 and r.json()["error"] == "content_mismatch", r.text
    # a late NUL may leave the (empty) folder behind, but never a file or temp file
    assert not [p for p in drive_root.rglob("*") if p.is_file() and p.parent.name == "d"]
    assert not tmp_files(drive_root)


def test_valid_other_types(client, drive_root: Path) -> None:
    cases = {
        "a.png": PNG,
        "a.gif": b"GIF89a" + b"0" * 20,
        "a.webp": b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"0" * 8,
        "a.heic": b"\x00\x00\x00\x18ftypheic" + b"0" * 20,
        "a.docx": b"PK\x03\x04" + b"0" * 40,
        "a.xls": bytes.fromhex("D0CF11E0A1B11AE1") + b"0" * 40,
        "a.txt": "halo dunia\n".encode(),
        "a.md": b"# x",
        "a.csv": b"a,b\n1,2\n",
    }
    for name, data in cases.items():
        r = up(client, f"mix/{name}", data)
        assert r.status_code == 201, (name, r.text)
        assert (drive_root / "mix" / name).read_bytes() == data


def test_sniff_unit() -> None:
    assert sniff(".pdf", b"%PDF-1")[0]
    assert not sniff(".pdf", b"")[0]
    assert sniff(".zzz", b"anything") == (True, None)
    assert sniff(".jpeg", b"\xff\xd8\xff")[0]


def test_custom_extension_without_rule_is_accepted(wsettings: Settings, drive_root: Path) -> None:
    s = replace(wsettings, upload_extensions=(".pdf", ".zip"))
    with TestClient(create_app(s)) as client:
        assert up(client, "z/a.zip", b"anything").status_code == 201
        assert up(client, "z/a.jpg", JPG).status_code == 415


@pytest.mark.parametrize("path", ["../x.pdf", "a/../../x.pdf", "a/..", "d/..\\x.pdf", "a\x00b.pdf"])
def test_traversal_rejected(client, drive_root: Path, path: str) -> None:
    r = up(client, path, PDF)
    assert r.status_code == 400 and r.json()["error"] == "bad_path"
    assert not (drive_root.parent / "x.pdf").exists()
    assert not tmp_files(drive_root.parent)


def test_absolute_path_maps_to_drive_root(client, drive_root: Path) -> None:
    r = up(client, "/etc/x.pdf", PDF)
    assert r.status_code == 201
    assert r.json()["path"] == "etc/x.pdf"
    assert (drive_root / "etc/x.pdf").read_bytes() == PDF
    assert not Path("/etc/x.pdf").exists()


def test_backslash_is_a_separator_inside_drive(client, drive_root: Path) -> None:
    r = up(client, "a\\b.pdf", PDF)
    assert r.status_code == 201 and r.json()["path"] == "a/b.pdf"


def test_symlink_dir_escape(client, drive_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (drive_root / "evil").symlink_to(outside)
    r = up(client, "evil/x.pdf", PDF)
    assert r.status_code == 403 and r.json()["error"] == "symlink_not_allowed"
    r = up(client, "evil/new/x.pdf", PDF)
    assert r.status_code == 403
    assert list(outside.iterdir()) == []


def test_file_used_as_folder(client, drive_root: Path) -> None:
    (drive_root / "afile").write_text("x")
    r = up(client, "afile/x.pdf", PDF)
    assert r.status_code == 400 and r.json()["error"] == "bad_path"
    assert not tmp_files(drive_root)


@pytest.mark.parametrize(
    "path",
    [
        "courses/_lms/x.pdf",
        "Courses/_LMS/x.pdf",
        "courses/_lms/sub/deep/x.pdf",
        "/courses/./_lms/x.pdf",
        "x.db",
        "d/y.sqlite",
        "d/y.db-wal",
        "d/Y.DB",
    ],
)
def test_protected_paths(client, drive_root: Path, path: str) -> None:
    r = up(client, path, PDF)
    assert r.status_code == 403 and r.json()["error"] == "protected_path", r.text
    assert not (drive_root / "courses/_lms").exists() or not list(
        (drive_root / "courses/_lms").rglob("*")
    )


def test_configured_protected_path(wsettings: Settings, drive_root: Path) -> None:
    s = replace(wsettings, protected_paths=("dokumen",))
    with TestClient(create_app(s)) as client:
        assert up(client, "dokumen/x.pdf", PDF).status_code == 403


def test_hidden_name_denied(client, drive_root: Path) -> None:
    for p in (".secret.pdf", "d/.hidden/x.pdf", "lost+found/x.pdf"):
        assert up(client, p, PDF).status_code == 400
    assert not (drive_root / "d").exists()


def test_parent_folders_auto_created(client, drive_root: Path) -> None:
    r = up(client, "n1/n2/n3/f.txt", b"hi there")
    assert r.status_code == 201
    assert (drive_root / "n1/n2/n3/f.txt").read_bytes() == b"hi there"


def test_disabled_mode(settings: Settings, drive_root: Path) -> None:
    before = sorted(p.name for p in drive_root.iterdir())
    with TestClient(create_app(settings)) as client:
        r = up(client, "d/x.pdf", PDF)
        assert r.status_code == 403
        assert r.json() == {
            "error": "upload_disabled",
            "message": "Upload is disabled. Set DRIVE_WRITE_ENABLED=true.",
        }
        assert client.put("/upload?path=x.pdf", content=PDF).status_code == 401
    assert sorted(p.name for p in drive_root.iterdir()) == before


def test_auth_required(client, drive_root: Path) -> None:
    for headers in ({}, {"Authorization": "Bearer wrong-token-wrong-token-wrong"}):
        r = client.put("/upload?path=d/x.pdf", content=PDF, headers=headers)
        assert r.status_code == 401
    assert not (drive_root / "d").exists()


def test_other_methods_not_allowed(client) -> None:
    assert client.get("/upload?path=x.pdf", headers=AUTH).status_code == 405
    assert client.delete("/upload?path=x.pdf", headers=AUTH).status_code == 405


def test_internal_host_header_accepted(wsettings: Settings, drive_root: Path) -> None:
    with TestClient(create_app(wsettings)) as client:
        r = up(client, "h/x.pdf", PDF, headers={"Host": "drive-mcp:8000"})
        assert r.status_code == 201


def test_mcp_host_allowlist_not_weakened(wsettings: Settings) -> None:
    with TestClient(create_app(wsettings)) as client:
        r = client.post(
            "/mcp", headers={**AUTH, "Host": "drive-mcp:8000", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert r.status_code == 421


def test_mcp_tools_unchanged(settings: Settings, wsettings: Settings) -> None:
    with TestClient(create_app(settings)) as c:
        names = {t["name"] for t in payload(rpc(c, "tools/list", {}))["result"]["tools"]}
        assert names == READ_TOOLS | PREVIEW_TOOLS
    with TestClient(create_app(wsettings)) as c:
        names = {t["name"] for t in payload(rpc(c, "tools/list", {}))["result"]["tools"]}
        assert names == READ_TOOLS | PREVIEW_TOOLS | WRITE_TOOLS


def test_audit_log_success_and_rejection(client, caplog) -> None:
    caplog.set_level(logging.INFO, logger="bridge.audit")
    secret = b"%PDF-SECRET-CONTENT-12345"
    r = up(client, "d/x.pdf", secret)
    sha = hashlib.sha256(secret).hexdigest()
    up(client, "d/x.exe", b"zzz")
    up(client, "d/y.pdf\nupload status=created fake", b"zzz")
    up(client, "../etc/x.pdf", b"zzz")
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "bridge.audit"]
    assert any(
        l.startswith("upload status=created path='d/x.pdf' requested='d/x.pdf'")
        and f"size={len(secret)}" in l and f"sha256={sha}" in l
        for l in lines
    ), lines
    rejected = [l for l in lines if "status=rejected" in l]
    assert len(rejected) == 3
    assert all("\n" not in l for l in lines)
    assert any("code=extension_not_allowed" in l for l in rejected)
    assert any("code=bad_path" in l for l in rejected)
    text = "\n".join(lines)
    assert "SECRET-CONTENT" not in text and TOKEN not in text
    assert r.status_code == 201


def _scope(path: str, headers: list[tuple[bytes, bytes]]) -> dict:
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT",
        "path": "/upload", "raw_path": b"/upload", "root_path": "", "scheme": "http",
        "query_string": f"path={path}".encode(), "server": ("drive-mcp", 8000),
        "client": ("192.0.2.4", 1),
        "headers": [(b"host", b"drive-mcp:8000"), (b"authorization", AUTH["Authorization"].encode()), *headers],
    }


def test_disconnect_midway_leaves_no_temp(wsettings: Settings, drive_root: Path) -> None:
    app = create_app(wsettings)
    messages = [
        {"type": "http.request", "body": b"%PDF-" + b"x" * 200_000, "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def run() -> list[dict]:
        out: list[dict] = []
        it = iter(messages)

        async def receive():
            return next(it)

        async def send(m):
            out.append(m)

        await app(_scope("d/x.pdf", []), receive, send)
        return out

    out = asyncio.run(run())
    assert out[0]["status"] >= 400
    assert not tmp_files(drive_root)
    assert not (drive_root / "d/x.pdf").exists()


def test_body_generator_error_leaves_no_temp(wsettings: Settings, drive_root: Path) -> None:
    def gen():
        yield b"%PDF-" + b"x" * 100_000
        raise RuntimeError("boom")

    with TestClient(create_app(wsettings)) as client:
        try:
            r = client.put("/upload", params={"path": "d/x.pdf"}, content=gen(), headers=AUTH)
            assert r.status_code >= 400
        except RuntimeError:
            pass
    assert not tmp_files(drive_root)
    assert not (drive_root / "d/x.pdf").exists()


def test_cancellation_cleans_up(wsettings: Settings, drive_root: Path) -> None:
    app = create_app(wsettings)

    async def run() -> None:
        first = True

        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": b"%PDF-" + b"x" * 100_000, "more_body": True}
            await asyncio.sleep(60)

        async def send(m):
            pass

        task = asyncio.create_task(app(_scope("d/x.pdf", []), receive, send))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert not tmp_files(drive_root)


def test_long_name_rename_stays_within_limit(client, drive_root: Path) -> None:
    name = "é" * 100 + ".pdf"  # 200 + 4 bytes
    assert len(_numbered("a" * 251 + ".pdf", 2).encode()) <= 255
    assert up(client, f"d/{name}", PDF).status_code == 201
    r = up(client, f"d/{name}", PDF)
    assert r.status_code == 201 and len(r.json()["name"].encode()) <= 255


def test_numbered_helper() -> None:
    assert _numbered("foto.jpg", 2) == "foto-2.jpg"
    assert _numbered("noext", 3) == "noext-3"
    assert _numbered("a.b.pdf", 2) == "a.b-2.pdf"


def test_conflict_exhausted(wsettings: Settings, drive_root: Path, monkeypatch) -> None:
    import app.writer as w

    monkeypatch.setattr(w, "MAX_RENAME_ATTEMPTS", 3)
    with TestClient(create_app(wsettings)) as client:
        for _ in range(3):
            assert up(client, "d/x.pdf", PDF).status_code == 201
        r = up(client, "d/x.pdf", PDF)
        assert r.status_code == 409 and r.json()["error"] == "conflict_exhausted"
    assert not tmp_files(drive_root)


def test_uploaded_file_mode_and_no_tmp(client, drive_root: Path) -> None:
    up(client, "m/x.txt", b"abc")
    assert not tmp_files(drive_root)


def test_session_direct(drive_root: Path) -> None:
    from app.paths import Drive

    w = DriveWriter(Drive(drive_root))
    s = w.begin_upload(["s", "f.pdf"])
    s.write(b"%PDF-abc")
    assert tmp_files(drive_root)
    s.abort()
    s.abort()
    assert not tmp_files(drive_root)
    s = w.begin_upload(["s", "f.pdf"])
    s.write(b"%PDF-abc")
    assert s.commit("rename") == ("f.pdf", "created")
    s = w.begin_upload(["s", "f.pdf"])
    s.write(b"%PDF-def")
    assert s.commit("rename") == ("f-2.pdf", "renamed")


class TestSettings:
    def env(self, **extra: str) -> dict[str, str]:
        return {"DRIVE_MCP_TOKEN": TOKEN, **extra}

    def test_defaults(self) -> None:
        s = Settings.from_env(self.env())
        assert s.upload_max_mb == 20.0
        assert s.upload_max_bytes == 20 * 1024 * 1024
        assert s.upload_extensions == (
            ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".pdf", ".docx", ".xlsx",
            ".pptx", ".doc", ".xls", ".ppt", ".txt", ".md", ".csv",
        )

    def test_custom(self) -> None:
        s = Settings.from_env(self.env(DRIVE_UPLOAD_MAX_MB="2.5", DRIVE_UPLOAD_EXTENSIONS="PDF, .Zip"))
        assert s.upload_max_bytes == int(2.5 * 1024 * 1024)
        assert s.upload_extensions == (".pdf", ".zip")

    @pytest.mark.parametrize(
        "extra",
        [
            {"DRIVE_UPLOAD_MAX_MB": "0"},
            {"DRIVE_UPLOAD_MAX_MB": "abc"},
            {"DRIVE_UPLOAD_EXTENSIONS": ""},
            {"DRIVE_UPLOAD_EXTENSIONS": ",,"},
            {"DRIVE_UPLOAD_EXTENSIONS": ".a/b"},
        ],
    )
    def test_invalid(self, extra) -> None:
        with pytest.raises(ConfigError):
            Settings.from_env(self.env(**extra))

    def test_upload_independent_of_write_extensions(self) -> None:
        s = Settings.from_env(self.env(DRIVE_WRITE_EXTENSIONS=".md"))
        assert ".pdf" in s.upload_extensions
