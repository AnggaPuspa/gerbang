"""Phase 4: materials ledger, /materi search and the opt-in download safeguards."""
import asyncio
import os

import httpx
import pytest

from app.lms.client import LmsDownloadRefused, MoodleClient, same_origin
from app.lms.materials import (
    BASELINE_KEY,
    search_materials,
    slugify,
    sync_materials,
    target_rel_path,
    write_bytes_atomic,
)
from app.lms.models import Course
from app.lms.parse import parse_contents
from app.lms.store import LmsStore
from tests.lms_helpers import TOKEN, FakeMoodle, fixture, make_config, no_sleep

COURSE = Course(11, "PW", "Pemrograman Web")
PDF = b"%PDF-1.4 fake"


def run(c):
    return asyncio.run(c)


def test_parse_contents_tracks_files_and_links_only():
    items = parse_contents(COURSE, fixture("contents"))
    names = {m.module_name for m in items}
    assert names == {"Silabus", "Slide Pengenalan HTTP", "Referensi MDN", "Modul REST"}
    by = {m.module_name: m for m in items}
    assert by["Silabus"].file_name == "Silabus PW.pdf" and by["Silabus"].file_size == 1000
    assert by["Modul REST"].key == "11:512:/bab1/rest.pdf"
    assert by["Referensi MDN"].file_url == ""  # external link, never downloaded
    assert parse_contents(COURSE, [{"bad": 1}, "x"]) == []
    assert parse_contents(COURSE, []) == []


def test_slug_and_target_path():
    assert slugify("Pemrograman Web Lanjut!") == "pemrograman-web-lanjut"
    assert slugify("???", "x") == "x"
    assert target_rel_path("Pemrograman Web", "Silabus PW.pdf", "501") == "pemrograman-web/silabus-pw-501.pdf"
    assert target_rel_path("PW", "../../etc/passwd.PDF", "7") == "pw/passwd-7.pdf"
    assert target_rel_path("PW", "evil.exe", "7") is None
    assert target_rel_path("PW", "slide.pptx", "7") is None


def test_same_origin():
    base = "https://lms.example.ac.id"
    assert same_origin(base + "/webservice/pluginfile.php/1/a.pdf", base)
    assert not same_origin("http://lms.example.ac.id/a.pdf", base)
    assert not same_origin("https://evil.example/a.pdf", base)
    assert not same_origin("https://lms.example.ac.id.evil.example/a.pdf", base)
    assert not same_origin("https://user@lms.example.ac.id/a.pdf", base)
    assert not same_origin("https://lms.example.ac.id:8443/a.pdf", base)


def test_ledger_baseline_then_new_item():
    store = LmsStore(":memory:")
    items = parse_contents(COURSE, fixture("contents"))
    assert len(store.upsert_materials(items, 100, baseline=True)) == 4
    assert store.upsert_materials(items, 200, baseline=False) == []  # idempotent
    extra = parse_contents(COURSE, fixture("contents") + [
        {"id": 3, "name": "M2", "modules": [{"id": 600, "name": "Bab 2", "modname": "resource",
         "contents": [{"type": "file", "filename": "b2.pdf", "fileurl": "https://lms.example.ac.id/x", "filesize": 5}]}]}
    ])
    assert store.upsert_materials(extra, 300, baseline=False) == ["11:600:/b2.pdf"]
    rows = store.list_materials()
    assert rows[0]["key"] == "11:600:/b2.pdf"  # newest first
    assert {r["baseline"] for r in rows if r["key"] != "11:600:/b2.pdf"} == {1}
    pending = [r["key"] for r in store.pending_downloads(3, 10)]
    assert pending == ["11:600:/b2.pdf"]  # baseline items are never downloaded


def test_search_all_words_accent_case_insensitive():
    store = LmsStore(":memory:")
    store.upsert_materials(parse_contents(COURSE, fixture("contents")), 1, baseline=True)
    rows = store.list_materials()
    assert [r["module_name"] for r in search_materials(rows, "silabus")] == ["Silabus"]
    assert [r["module_name"] for r in search_materials(rows, "PEMROGRAMAN rest")] == ["Modul REST"]
    assert search_materials(rows, "silabus nonexistent") == []
    assert len(search_materials(rows, "")) == 4
    store.upsert_materials(parse_contents(Course(12, "X", "Kalkulus Térapan"), [
        {"id": 1, "name": "M", "modules": [{"id": 9, "name": "Turunan", "modname": "resource"}]}]), 2, baseline=True)
    assert len(search_materials(store.list_materials(), "kalkulus terapan")) == 1


def test_write_bytes_atomic_safe(tmp_path):
    root = tmp_path / "materi"
    root.mkdir()
    path = write_bytes_atomic(str(root), "pw/a-1.pdf", PDF)
    assert open(path, "rb").read() == PDF
    assert [p for p in os.listdir(root / "pw") if p.startswith(".")] == []  # no temp left
    with pytest.raises(Exception):
        write_bytes_atomic(str(root), "../escape.pdf", PDF)
    with pytest.raises(FileNotFoundError):
        write_bytes_atomic(str(tmp_path / "missing"), "pw/a.pdf", PDF)
    (root / "link").symlink_to(tmp_path)
    with pytest.raises(Exception):
        write_bytes_atomic(str(root), "link/a.pdf", PDF)


def make_client(moodle, **cfg):
    config = make_config(**cfg)
    return config, MoodleClient(config, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)


def file_handler(moodle, body=PDF, status=200, headers=None):
    """Serve pluginfile downloads; call again to change the answer (transport reads it live)."""
    moodle.dl = {"body": body, "status": status, "headers": headers or {}}
    if getattr(moodle, "_dl_installed", False):
        return
    moodle._dl_installed = True
    original = moodle._handle

    def handle(request):
        if "pluginfile" in request.url.path:
            moodle.requests.append({"wsfunction": "DOWNLOAD", **dict(httpx.QueryParams(request.content.decode()))})
            moodle.urls.append(str(request.url))
            return httpx.Response(moodle.dl["status"], content=moodle.dl["body"], headers=moodle.dl["headers"])
        return original(request)

    moodle._handle = handle


def test_download_token_in_body_only_and_host_guard():
    moodle = FakeMoodle()
    file_handler(moodle)
    config, client = make_client(moodle)
    data = run(client.download_file("https://lms.example.ac.id/webservice/pluginfile.php/1/a.pdf", 1000))
    assert data == PDF
    assert moodle.requests[-1]["token"] == TOKEN
    assert TOKEN not in moodle.urls[-1] and "token" not in moodle.urls[-1]
    with pytest.raises(LmsDownloadRefused):
        run(client.download_file("https://evil.example/webservice/pluginfile.php/1/a.pdf", 1000))
    assert len(moodle.requests) == 1  # nothing sent to the foreign host


def test_download_size_cap_and_status():
    moodle = FakeMoodle()
    file_handler(moodle, body=b"x" * 100)
    _, client = make_client(moodle)
    url = "https://lms.example.ac.id/webservice/pluginfile.php/1/a.pdf"
    with pytest.raises(LmsDownloadRefused):
        run(client.download_file(url, 50))
    file_handler(moodle, status=404)
    with pytest.raises(LmsDownloadRefused):
        run(client.download_file(url, 1000))


def test_download_cap_without_content_length_and_sink():
    moodle = FakeMoodle()
    file_handler(moodle, body=b"x" * 100)
    _, client = make_client(moodle)
    url = "https://lms.example.ac.id/webservice/pluginfile.php/1/a.pdf"
    got = []
    with pytest.raises(LmsDownloadRefused):
        run(client.download_file(url, 50, sink=got.append))
    got.clear()
    assert run(client.download_file(url, 1000, sink=got.append)) == b""
    assert b"".join(got) == b"x" * 100


def new_content(module_id, filename, size=10, url=None):
    return {"id": 9, "name": "S", "modules": [{"id": module_id, "name": f"Mod {module_id}", "modname": "resource",
            "contents": [{"type": "file", "filename": filename, "filepath": "/", "filesize": size,
                          "fileurl": url or f"https://lms.example.ac.id/webservice/pluginfile.php/{module_id}/{filename}"}]}]}


def sync_env(tmp_path, **cfg):
    root = tmp_path / "materi"
    root.mkdir(exist_ok=True)
    moodle = FakeMoodle({"core_course_get_contents": []})
    file_handler(moodle)
    config, client = make_client(moodle, materi_dir=str(root), **cfg)
    return moodle, config, client, LmsStore(":memory:"), root


def test_metadata_only_by_default(tmp_path):
    moodle, config, client, store, root = sync_env(tmp_path)
    moodle.responses["core_course_get_contents"] = [new_content(1, "a.pdf")]
    run(sync_materials(client, store, [COURSE], config, 10))
    moodle.responses["core_course_get_contents"] = [new_content(1, "a.pdf"), new_content(2, "b.pdf")]
    r = run(sync_materials(client, store, [COURSE], config, 20))
    assert (r.new, r.downloaded) == (1, 0)
    assert list(root.iterdir()) == []
    assert "DOWNLOAD" not in moodle.functions()


def test_download_enabled_baseline_skip_then_download_new(tmp_path):
    moodle, config, client, store, root = sync_env(tmp_path, materi_download_enabled=True)
    moodle.responses["core_course_get_contents"] = [new_content(1, "a.pdf")]
    r = run(sync_materials(client, store, [COURSE], config, 10))
    assert (r.tracked, r.new, r.downloaded) == (1, 0, 0)  # baseline: nothing downloaded
    assert store.get_state(BASELINE_KEY) == "1"
    moodle.responses["core_course_get_contents"] = [new_content(1, "a.pdf"), new_content(2, "b.pdf")]
    r = run(sync_materials(client, store, [COURSE], config, 20))
    assert (r.new, r.downloaded) == (1, 1)
    assert (root / "pemrograman-web" / "b-2.pdf").read_bytes() == PDF
    again = run(sync_materials(client, store, [COURSE], config, 30))
    assert (again.new, again.downloaded) == (0, 0)  # idempotent, no re-download
    row = [x for x in store.list_materials() if x["file_name"] == "b.pdf"][0]
    assert row["download_state"] == "done" and row["download_path"] == "pemrograman-web/b-2.pdf"


def test_download_safeguards(tmp_path):
    moodle, config, client, store, root = sync_env(
        tmp_path, materi_download_enabled=True, materi_max_mb=1, materi_max_per_run=2
    )
    moodle.responses["core_course_get_contents"] = []
    run(sync_materials(client, store, [COURSE], config, 10))  # baseline (empty)
    big = 2 * 1024 * 1024
    moodle.responses["core_course_get_contents"] = [
        {"id": 1, "name": "S", "modules": [
            *new_content(1, "ok1.pdf")["modules"],
            *new_content(2, "ok2.pdf")["modules"],
            *new_content(3, "ok3.pdf")["modules"],
            *new_content(4, "huge.pdf", size=big)["modules"],
            *new_content(5, "run.exe")["modules"],
            *new_content(6, "foreign.pdf", url="https://evil.example/f.pdf")["modules"],
        ]}
    ]
    r = run(sync_materials(client, store, [COURSE], config, 20))
    assert r.downloaded == 2  # per-run cap
    states = {x["file_name"]: x["download_state"] for x in store.list_materials()}
    assert sorted(v for v in states.values() if v == "done") == ["done", "done"]
    for t in (30, 40, 50):  # the cap also bounds how many rows one run inspects
        run(sync_materials(client, store, [COURSE], config, t))
    states = {x["file_name"]: x["download_state"] for x in store.list_materials()}
    assert states["huge.pdf"] == "skipped" and states["run.exe"] == "skipped"
    assert states["foreign.pdf"] == "skipped"
    assert sum(v == "done" for v in states.values()) == 3
    assert not any("evil" in u for u in moodle.urls)
    assert not any(p.name.endswith(".exe") for p in root.rglob("*"))


def test_download_failure_retries_then_gives_up(tmp_path):
    moodle, config, client, store, root = sync_env(tmp_path, materi_download_enabled=True)
    run(sync_materials(client, store, [COURSE], config, 10))
    moodle.responses["core_course_get_contents"] = [new_content(1, "a.pdf")]
    file_handler(moodle, status=404)
    for t in (20, 30, 40, 50):
        r = run(sync_materials(client, store, [COURSE], config, t))
    row = store.list_materials()[0]
    assert row["download_state"] == "failed" and row["attempts"] == 3
    assert r.failed == 0  # no more attempts after the cap


def test_missing_materi_dir_is_a_failure_not_a_crash(tmp_path):
    moodle, config, client, store, root = sync_env(tmp_path, materi_download_enabled=True)
    config = make_config(materi_download_enabled=True, materi_dir=str(tmp_path / "nope"))
    client = MoodleClient(config, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)
    run(sync_materials(client, store, [COURSE], config, 10))
    moodle.responses["core_course_get_contents"] = [new_content(1, "a.pdf")]
    r = run(sync_materials(client, store, [COURSE], config, 20))
    assert (r.downloaded, r.failed) == (0, 1)


def test_course_error_skips_course_and_defers_baseline(tmp_path):
    moodle, config, client, store, root = sync_env(tmp_path)
    moodle.responses["core_course_get_contents"] = {"exception": "x", "errorcode": "nopermission"}
    run(sync_materials(client, store, [COURSE], config, 10))
    assert store.get_state(BASELINE_KEY) is None  # incomplete baseline is retried
