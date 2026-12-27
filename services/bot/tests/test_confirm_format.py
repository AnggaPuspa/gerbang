"""Formatter for confirmed tool results: friendly Indonesian text, never raw JSON."""
from __future__ import annotations

import json

import pytest

from app.agent.confirm_format import format_confirmed_result as fmt
from app.agent.confirm_format import human_size


def j(**kw) -> str:
    return json.dumps(kw)


def test_human_size():
    assert human_size(80841) == "79 KB"
    assert human_size(900) == "900 B"
    assert human_size(1572864) == "1,5 MB"
    assert human_size(2 * 1024 * 1024) == "2 MB"
    assert human_size(None) is None and human_size(True) is None and human_size(-1) is None


def test_delete_file_with_size_kb():
    r = fmt("mcp_delete_path", {}, j(status="deleted", path="bukti transfer/bukti.jpg", type="file", size=80841))
    assert r.ok and r.kind == "delete" and r.path == "bukti transfer/bukti.jpg"
    assert r.plain == "Selesai, file `bukti transfer/bukti.jpg` (79 KB) sudah dihapus dari Drive."
    assert r.text == "Selesai, file <code>bukti transfer/bukti.jpg</code> (79 KB) sudah dihapus dari Drive."


def test_delete_file_size_mb_and_no_size():
    big = fmt("mcp_delete_path", {}, j(status="deleted", path="a.pdf", type="file", size=3 * 1024 * 1024))
    assert "(3 MB)" in big.plain
    none = fmt("mcp_delete_path", {}, j(status="deleted", path="a.pdf", type="file"))
    assert none.plain == "Selesai, file `a.pdf` sudah dihapus dari Drive."


@pytest.mark.parametrize("kind", ["directory", "folder"])
def test_delete_folder(kind):
    r = fmt("mcp_delete_path", {}, j(status="deleted", path="bukti transfer", type=kind))
    assert r.plain == "Selesai, folder `bukti transfer` sudah dihapus dari Drive."


def test_move_and_rename():
    moved = fmt("mcp_move_path", {}, j(status="moved", path="arsip/a.pdf", **{"from": "tugas/a.pdf"}, type="file", size=5))
    assert moved.plain == "Selesai, `tugas/a.pdf` sudah dipindahkan ke `arsip/a.pdf`."
    assert moved.path == "arsip/a.pdf" and moved.extra["type"] == "file"
    ren = fmt("mcp_move_path", {}, j(status="moved", path="tugas/b.pdf", **{"from": "tugas/a.pdf"}, type="file"))
    assert ren.plain == "Selesai, `tugas/a.pdf` sudah diganti namanya menjadi `b.pdf`."


def test_move_tolerates_other_key_names_and_args():
    r = fmt("mcp_move_path", {"source": "x/a.md", "destination": "y/a.md"}, j(status="moved"))
    assert r.plain == "Selesai, `x/a.md` sudah dipindahkan ke `y/a.md`."
    r = fmt("mcp_move_path", {}, j(status="moved", old_path="a.md", new_path="b.md"))
    assert "diganti namanya menjadi `b.md`" in r.plain


def test_write_created_and_overwritten():
    c = fmt("mcp_write_file", {}, j(status="created", path="n/a.md", size=4))
    assert c.plain == "Selesai, file `n/a.md` sudah dibuat di Drive." and c.kind == "write"
    o = fmt("mcp_write_file", {}, j(status="overwritten", path="n/a.md", size=4))
    assert o.plain == "Selesai, file `n/a.md` sudah diperbarui di Drive."


def test_append_and_create_folder():
    a = fmt("mcp_append_file", {}, j(status="appended", path="n/a.md", size=9, appended_bytes=3))
    assert a.plain == "Selesai, teks sudah ditambahkan ke `n/a.md`." and a.kind == "append"
    f = fmt("mcp_create_folder", {}, j(status="created", path="baru", type="directory"))
    assert f.plain == "Selesai, folder `baru` sudah dibuat." and f.kind == "create_folder"
    e = fmt("mcp_create_folder", {}, j(status="exists", path="baru", type="directory"))
    assert e.ok and "sudah ada" in e.plain


@pytest.mark.parametrize(
    "server, reason",
    [
        ("protected path: x", "dilindungi"),
        ("folder is not empty: x. Only empty", "tidak kosong"),
        ("destination already exists: b.md. Set overwrite=true", "sudah ada"),
        ("path not found: x", "tidak ditemukan"),
        ("the drive is mounted read-only; mount /drive as rw", "read-only"),
        ("write mode is disabled", "mode tulis"),
        ("content is too large: 9 bytes", "terlalu besar"),
    ],
)
def test_error_mappings(server, reason):
    r = fmt("mcp_delete_path", {"path": "a/b.txt"}, "Error: " + server)
    assert not r.ok and r.kind == "error"
    assert r.plain.startswith("Gagal menghapus `a/b.txt`: ") and reason in r.plain
    assert "{" not in r.text and "Error" not in r.text


def test_error_unknown_json_and_flags():
    r = fmt("mcp_move_path", {"from": "a", "to": "b"}, j(error="weird {thing} happened"))
    assert not r.ok and r.plain.startswith("Gagal memindahkan `a`: weird thing happened")
    assert not fmt("mcp_x", {}, j(isError=True, message="boom")).ok
    assert not fmt("mcp_x", {}, j(status="failed")).ok
    u = fmt("mcp_other", {}, "Error: aneh sekali")
    assert u.plain == "Gagal menjalankan aksi: aneh sekali."


def test_error_has_no_traceback_or_long_text():
    r = fmt("mcp_other", {}, "Error: " + "x" * 1000)
    assert len(r.plain) < 260


def test_generic_dict_bullets_and_status_only():
    r = fmt("mcp_copy_path", {}, j(status="copied", count=3, flag=True, nested={"a": 1}, long="y" * 500))
    assert r.ok and r.kind == "generic"
    lines = r.plain.splitlines()
    assert lines[0] == "Selesai." and "\u2022 status: copied" in lines and "\u2022 count: 3" in lines
    assert not any("nested" in x for x in lines) and max(len(x) for x in lines) < 160
    s = fmt("mcp_copy_path", {}, j(status="ok"))
    assert s.plain == "Selesai.\n\u2022 status: ok"


def test_generic_field_cap_and_message():
    many = {f"k{i}": i for i in range(20)}
    assert len(fmt("t", {}, json.dumps(many)).plain.splitlines()) == 1 + 8
    assert fmt("t", {}, j(message="Sudah beres", x=1)).plain == "Sudah beres"


def test_json_with_prefix_text():
    r = fmt("mcp_delete_path", {}, 'Hasil: {"status":"deleted","path":"a.txt","type":"file"} ok')
    assert r.plain == "Selesai, file `a.txt` sudah dihapus dari Drive."


@pytest.mark.parametrize("raw", ['{"status":"deleted","path":"a.txt"', '{"a": [1,', "[1, 2", "[]", "{}"])
def test_malformed_json_never_shown(raw):
    r = fmt("mcp_x", {}, raw)
    assert "{" not in r.text and "[" not in r.text and r.ok


def test_partial_json_salvages_known_fields():
    r = fmt("mcp_delete_path", {}, '{"status":"deleted","path":"a.txt","type":"file"')
    assert r.plain == "Selesai, file `a.txt` sudah dihapus dari Drive."


def test_plain_sentence_unchanged_and_escaped():
    s = "Berhasil dikumpulkan: tugas <1> & `lainnya`\nSkor 90"
    r = fmt("lms_tugas_kumpul", {}, s)
    assert r.kind == "text" and r.plain == s
    assert r.text == "Berhasil dikumpulkan: tugas &lt;1&gt; &amp; `lainnya`\nSkor 90"
    assert fmt("lms_x", {}, "Gagal: kelas penuh").ok is False
    assert fmt("x", {}, "   ").plain == "Selesai."


def test_long_values_truncated():
    r = fmt("mcp_delete_path", {}, j(status="deleted", path="d/" * 200 + "f.txt", type="file"))
    inner = r.plain.split("`")[1]
    assert len(inner) <= 120 and inner.startswith("\u2026") and inner.endswith("f.txt")
    assert len(fmt("x", {}, "z" * 9000).plain) <= 2000


def test_html_special_chars_in_paths_escaped_and_backticks_neutralized():
    r = fmt("mcp_delete_path", {}, j(status="deleted", path="a<b>&c`d\n.txt", type="file"))
    assert "<b>" not in r.text and "&lt;b&gt;&amp;c'd .txt" in r.text
    assert r.text.count("<code>") == 1 and r.text.count("</code>") == 1


def test_no_raw_json_in_any_output():
    raws = [
        j(status="deleted", path="a", type="file", size=1),
        j(status="moved", path="b", **{"from": "a"}),
        j(status="created", path="a"),
        j(status="appended", path="a"),
        j(foo={"bar": 1}),
        j(error="x"),
        '{"broken": ',
    ]
    for raw in raws:
        out = fmt("mcp_x", {}, raw)
        assert "{" not in out.text and "}" not in out.text and '":' not in out.text
