"""Acceptance map for multi-attachment routing, plus guard, router and log-privacy checks.

Scenario -> test
 1 two PDFs, then 'yang ppt nya juga masukin'  tests/test_multi_attachment.py::test_two_captionless_pdfs_then_text_lists_both_without_asking
                                              eval: lampiran_ppt_menyusul_tanpa_tanya
 2 three files, 'simpan semua ke Drive'        tests/test_multi_attachment.py::test_save_all_stores_three_files_with_three_paths
                                              eval: simpan_semua_lampiran_ke_drive
 3 cover Entrepreneur, datamining exists      tests/test_folder_choice.py::test_cover_entrepreneur_with_datamining_folder_goes_to_entrepreneur
                                              eval: sampul_entrepr_bukan_folder_datamining
 4 no course clue                              tests/test_folder_choice.py::test_only_existing_folder_is_not_chosen_without_clue
                                              eval: tanpa_petunjuk_matkul_folder_umum
 5 reply after saving an upload                tests/test_multi_attachment.py::test_success_has_followup_hint_and_no_send_back_offer
                                              eval: setelah_simpan_tanpa_tawaran_kirim_balik
 6 'kumpulkan kedua tugas ini ke uas entre'    tests/test_multi_submit.py::test_two_saved_files_build_one_plan_without_questions
                                              eval: kumpul_kedua_tugas_uas_entre
 7 assignment accepts one file                 tests/test_multi_submit.py::test_single_file_assignment_explains_limit_and_makes_no_plan
                                              eval: tugas_satu_file_jelaskan_batas
 8 no submit without confirmation              tests/test_multi_submit.py::test_registry_shows_card_with_both_files_and_submits_nothing
 9 'Obrolan Baru' clears the list              tests/test_multi_attachment.py::test_new_chat_clears_the_whole_list
"""
import asyncio
import logging

from app.agent import handlers
from app.agent.guards import _succeeded
from app.agent.router import select_groups
from tests.test_multi_attachment import _say, _send
from tests.test_multi_submit import _plan_id, _tools, _two_saved, run
from tests.test_upload_handlers import Env
from tests.upload_helpers import arun

SECRETS = ("laporan.pdf", "slide.pptx", "berkas-rahasia", "entrepreneur/", "dokumen/", "%PDF", "isi berkas")


def _clean(caplog):
    # httpx logs request URLs (also for a single upload, before this feature); only app loggers are checked
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app"))
    for s in SECRETS:
        assert s not in text, s


@arun
async def test_batch_upload_logs_no_names_or_paths(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    env = Env(tmp_path, args={"files": ["semua"], "folder": "dokumen"})
    await _send(env, "berkas-rahasia-1.pdf", "p1")
    await _send(env, "berkas-rahasia-2.pdf", "p2")
    await _say(env, "simpan semua")
    assert env.runner.outputs[-1].startswith("Tersimpan 2 dari 2 file:")
    _clean(caplog)


def test_multi_file_submit_logs_no_names_or_paths(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    client, ctx, reader, _ = _two_saved(tmp_path)
    t = _tools(reader)
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entre"})))
    assert run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid})).startswith("Berhasil")
    _clean(caplog)


class Rec:
    kind, writes = "result", True

    def __init__(self, name, text):
        self.name, self.text = name, text


def test_guard_accepts_every_successful_drive_upload_shape():
    ok = [
        "Tersimpan di Drive: dokumen/a.pdf\nNama file: a.pdf",
        "Folder: courses/entrepreneur (sampul)\nTersimpan di Drive: courses/entrepreneur/a.pdf",
        "Tersimpan 2 dari 3 file:\n1. a.pdf: Tersimpan di Drive: dokumen/a.pdf",
        "Sudah tersimpan sebelumnya di dokumen/a.pdf",
    ]
    bad = ["Tersimpan 0 dari 2 file:\n1. a.pdf: Belum disimpan: folder tujuan belum jelas.", "Folder belum jelas, tanyakan."]
    assert all(_succeeded(Rec("drive_upload", t)) for t in ok)
    assert not any(_succeeded(Rec("drive_upload", t)) for t in bad)


def test_router_offers_drive_and_lms_for_submit_of_saved_files():
    for text in ("kumpulkan kedua tugas ini ke uas entre", "kumpul semua file tadi ke uas"):
        groups = select_groups(text)
        assert groups is not None and {"lms", "drive"} <= groups
    assert select_groups("tugas apa yang belum dikumpulkan?") == frozenset({"lms"})
