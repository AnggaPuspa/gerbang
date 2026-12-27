"""drive_upload backs save/submit claims only when it really saved the file."""
from __future__ import annotations

import pytest

from app.agent.guards import ToolRecord, detect_unbacked_claims
from tests.test_guard_retry import FALSE_CLAIM, Llm, call, registry, run, say, SCHEMA
from app.agent.tools import Risk, Tool

OK = "Tersimpan di Drive: courses/laporan.pdf\nNama file: laporan.pdf"
SAVED = "Sudah tersimpan di courses/laporan.pdf."


def rec(text=OK, kind="result"):
    return ToolRecord("drive_upload", kind, text, True)


def test_save_request_backed():
    assert detect_unbacked_claims(SAVED, "simpan ke drive folder tugas", [rec()]) == []


@pytest.mark.parametrize("answer", [
    "Sudah terupload ke Drive dan terkumpul.",
    "File sudah dikumpulkan di Drive.",
    "Berhasil aku setor ke Drive. Sudah tersimpan juga.",
])
def test_upload_request_backed(answer):
    assert detect_unbacked_claims(answer, "upload ke drive folder tugas", [rec()]) == []


def test_earlier_upload_counts():
    r = rec("Sudah tersimpan sebelumnya di Drive: a/b.pdf")
    assert detect_unbacked_claims(SAVED, "simpan ke drive", [r]) == []


@pytest.mark.parametrize("failed", [
    rec("Gagal mengunggah ke Drive: koneksi putus"),
    rec("Error: boom", kind="error"),
    rec("Tidak ada lampiran untuk disimpan."),
    rec("Folder tujuan tidak valid atau dilindungi."),
    rec("Folder tujuan belum jelas. Tanyakan satu pertanyaan singkat ke pengguna"),
    rec("File lebih dari 20 MB, tidak bisa diunggah ke Drive."),
    ToolRecord("drive_upload", "result", OK, False),
])
def test_failed_upload_does_not_back_claim(failed):
    assert detect_unbacked_claims(SAVED, "simpan ke drive", [failed]) == ["save"]
    got = detect_unbacked_claims("Sudah terkumpul di Drive.", "upload ke drive", [failed])
    assert got == ["submit"]


def test_deletion_claim_not_backed_by_upload():
    assert detect_unbacked_claims(FALSE_CLAIM, "hapus folder bukti transfer", [rec()]) == ["delete"]


def test_runner_upload_then_claim_no_retry():
    async def up(ctx, args):
        return OK

    reg = registry()
    reg.register(Tool("drive_upload", "u", SCHEMA, Risk.WRITE, up, "s", group="drive"))
    import app.agent.guards  # noqa: F401
    llm = Llm([call("drive_upload", title="x"), say(SAVED), say("lain")])
    from tests import test_guard_retry as g
    orig = g.registry
    g.registry = lambda: reg
    try:
        res = run(llm, text="simpan ke drive folder tugas")
    finally:
        g.registry = orig
    assert res.text == SAVED and not res.guard_fallback
    assert len(llm.calls) == 2 and "belum benar-benar" not in res.text
