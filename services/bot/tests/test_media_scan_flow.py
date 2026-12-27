import json
import logging
import zlib
from types import SimpleNamespace

import httpx

from app.agent import handlers
from app.media.config import MediaSettings
from app.media.providers_mistral import MistralOcr
from app.media.service import MediaWorker
from tests.conftest import FakeMessage
from tests.media_helpers import (
    READING, ScriptedProvider, fail, flate_entry, jpeg_entry, make_image_pdf, make_worker,
)
from tests.test_upload_handlers import Env, pdf_doc
from tests.upload_helpers import arun

TRANSPORT_HOSTS: list = []


def scan_doc(env, data, name="scan.pdf", caption="simpan ke drive"):
    env.drive.files["/file/bot/scan1"] = data
    doc = SimpleNamespace(file_id="scan1", file_name=name, file_size=len(data), mime_type="application/pdf")
    return FakeMessage(None, caption=caption, document=doc, message_id=21)


def setup(tmp_path, worker):
    env = Env(tmp_path)
    if worker is not None:
        env.bot_data["media"] = worker
    return env


@arun
async def test_text_pdf_makes_zero_provider_calls(tmp_path):
    groq, orr = ScriptedProvider(), ScriptedProvider()
    env = setup(tmp_path, make_worker(groq, orr))
    await handlers.agent_document(env.update(pdf_doc(env, caption="simpan ke drive")), env.context)
    assert groq.calls == [] and orr.calls == []
    assert "<cuplikan>" in env.runner.requests[0].text


@arun
async def test_scanned_pdf_is_read_via_page_image(tmp_path):
    groq = ScriptedProvider()
    env = setup(tmp_path, make_worker(groq))
    msg = scan_doc(env, make_image_pdf([jpeg_entry()]))
    await handlers.agent_document(env.update(msg), env.context)
    assert len(groq.calls) == 1 and groq.calls[0]["mime"] == "image/jpeg"
    assert "halaman 1 dari 1" in groq.calls[0]["system"]
    text = env.runner.requests[0].text
    assert '<hasil-baca-media jenis="dokumen-scan">' in text and "<cuplikan>" not in text
    assert "usulan-nama: slide-arsitektur-hadoop" in text
    assert env.runner.requests[0].images == ()
    assert env.recent.get(1).snippet.startswith("Slide arsitektur Hadoop")


@arun
async def test_two_pages_are_read_sequentially_and_merged(tmp_path):
    groq = ScriptedProvider(
        "DESKRIPSI: Halaman satu.\nTEKS: A\nNAMA: Laporan Praktikum",
        "DESKRIPSI: Halaman dua.\nTEKS: B\nNAMA: Lain",
    )
    env = setup(tmp_path, make_worker(groq))
    msg = scan_doc(env, make_image_pdf([jpeg_entry(), flate_entry(8, 8)]))
    await handlers.agent_document(env.update(msg), env.context)
    text = env.runner.requests[0].text
    assert len(groq.calls) == 2 and groq.calls[1]["mime"] == "image/png"
    assert "[hal 1] Halaman satu." in text and "[hal 2] Halaman dua." in text
    assert "usulan-nama: laporan-praktikum" in text and "lain" not in text.split("usulan-nama:")[1]


@arun
async def test_scan_pages_respect_max_pages_setting(tmp_path):
    groq = ScriptedProvider()
    env = setup(tmp_path, make_worker(groq, scan_max_pages=1))
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([jpeg_entry()] * 3))), env.context)
    assert len(groq.calls) == 1


@arun
async def test_unreadable_images_leave_old_behavior(tmp_path):
    jpx = ("/Width 20 /Height 20 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /JPXDecode", b"x" * 50)
    groq = ScriptedProvider()
    env = setup(tmp_path, make_worker(groq))
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([jpx]))), env.context)
    assert groq.calls == []
    assert "hasil-baca-media" not in env.runner.requests[0].text


@arun
async def test_provider_failure_leaves_old_behavior(tmp_path):
    env = setup(tmp_path, make_worker(ScriptedProvider(fail(500)), ScriptedProvider(fail(500))))
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([jpeg_entry()]))), env.context)
    assert "hasil-baca-media" not in env.runner.requests[0].text


@arun
async def test_corrupt_pdf_is_skipped_silently(tmp_path):
    groq = ScriptedProvider()
    env = setup(tmp_path, make_worker(groq))
    await handlers.agent_document(env.update(scan_doc(env, b"%PDF-1.4 broken")), env.context)
    assert groq.calls == [] and env.runner.requests


@arun
async def test_pdf_over_media_limit_is_not_scanned(tmp_path):
    groq = ScriptedProvider()
    env = setup(tmp_path, make_worker(groq, pdf_max_mb=1))
    data = make_image_pdf([jpeg_entry()]) + b"\n%" + b"x" * (1024 * 1024 + 10)
    await handlers.agent_document(env.update(scan_doc(env, data)), env.context)
    assert groq.calls == []


@arun
async def test_no_media_in_bot_data_scan_is_not_attempted(tmp_path):
    env = setup(tmp_path, None)
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([jpeg_entry()]))), env.context)
    assert "hasil-baca-media" not in env.runner.requests[0].text


@arun
async def test_lms_submit_caption_makes_no_extra_download(tmp_path):
    groq = ScriptedProvider()
    env = setup(tmp_path, make_worker(groq))
    fetched = []
    original = env.bot.get_file

    async def counting(file_id):
        fetched.append(file_id)
        return await original(file_id)

    env.bot.get_file = counting
    msg = scan_doc(env, make_image_pdf([jpeg_entry()]), caption="kumpulkan tugas ini")
    await handlers.agent_document(env.update(msg), env.context)
    assert fetched == [] and groq.calls == []


def ocr_worker(transport, *, paid=True, key="mk-secret"):
    settings = SimpleNamespace(media=MediaSettings(paid_ocr=paid, mistral_api_key=key))
    http = httpx.AsyncClient(transport=transport)
    ocr = MistralOcr(key, "https://m.test/v1", "mistral-ocr-latest", http=http) if paid and key else None
    vision = {"groq": ScriptedProvider(), "openrouter": ScriptedProvider()}
    return MediaWorker(settings, vision, ocr=ocr), vision


JPX = ("/Width 20 /Height 20 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /JPXDecode", b"x" * 50)


@arun
async def test_paid_ocr_used_only_when_no_page_image_readable(tmp_path):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"pages": [{"markdown": "# Surat Tugas"}]})

    worker, vision = ocr_worker(httpx.MockTransport(handle))
    env = setup(tmp_path, worker)
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([JPX]))), env.context)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://m.test/v1/ocr"
    assert body["model"] == "mistral-ocr-latest" and body["document"]["type"] == "document_url"
    assert body["document"]["document_url"].startswith("data:application/pdf;base64,")
    assert seen[0].headers["authorization"] == "Bearer mk-secret"
    assert "Surat Tugas" in env.runner.requests[0].text
    assert vision["groq"].calls == []


@arun
async def test_paid_ocr_not_called_when_page_read_or_text_layer(tmp_path):
    seen = []
    worker, vision = ocr_worker(httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json={})))
    env = setup(tmp_path, worker)
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([jpeg_entry()]))), env.context)
    await handlers.agent_document(env.update(pdf_doc(env, caption="simpan", text="Pedoman Tugas Akhir Example 2026 Teknik Informatika")), env.context)
    assert seen == []


@arun
async def test_ocr_off_without_flag_or_key(tmp_path):
    worker, _ = ocr_worker(httpx.MockTransport(lambda r: httpx.Response(500)), paid=False)
    assert await worker.ocr_unlocked(b"%PDF") == ""
    worker, _ = ocr_worker(httpx.MockTransport(lambda r: httpx.Response(500)), key="")
    assert await worker.ocr_unlocked(b"%PDF") == ""


@arun
async def test_ocr_never_gets_encrypted_or_corrupt_pdf(tmp_path):
    seen = []
    worker, _ = ocr_worker(httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json={})))
    env = setup(tmp_path, worker)
    await handlers.agent_document(env.update(scan_doc(env, b"%PDF-1.4 broken")), env.context)
    assert seen == []


@arun
async def test_scan_logs_have_no_content(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    env = setup(tmp_path, make_worker(ScriptedProvider()))
    await handlers.agent_document(env.update(scan_doc(env, make_image_pdf([jpeg_entry()]))), env.context)
    assert "Hadoop" not in caplog.text and "base64" not in caplog.text


@arun
async def test_all_providers_failing_on_page_one_skips_later_pages(tmp_path):
    groq, orx = ScriptedProvider(fail(500), fail(500)), ScriptedProvider(fail(500), fail(500))
    env = setup(tmp_path, make_worker(groq, orx))
    pdf = make_image_pdf([jpeg_entry(), jpeg_entry()])
    await handlers.agent_document(env.update(scan_doc(env, pdf)), env.context)
    assert len(groq.calls) == 1 and len(orx.calls) == 1
