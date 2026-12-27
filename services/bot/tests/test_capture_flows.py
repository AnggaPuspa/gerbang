"""Example tests for the capture flows (voice, link, photo) end to end with fakes.

Covers the progress-then-edit sequence, each Requirement 7 failure path, the
retry button (incl. a double tap), single-call accounting and a memory proxy.
"""

from __future__ import annotations

import asyncio
import os
import tracemalloc
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import texts
from app.ai.openrouter import AIUnavailable
from app.capture import links as links_mod
from app.capture import service as service_mod
from app.capture.handlers import start_capture
from app.capture.retry import retry_callback
from app.capture.service import (
    ST_ERROR,
    ST_FAILED,
    ST_NOTHING,
    ST_REJECTED,
    ST_SAVED,
    ST_WRITE_FAILED,
    CaptureQueue,
    CaptureService,
    MediaRef,
)
from app.routines.repo import RoutineRepo
from app.store import Store
from tests.conftest import (
    FakeBot,
    FakeMessage,
    FakeQuery,
    FakeRouter,
    FakeTranscriber,
    FakeVision,
)

MIB = 1_048_576
WHEN = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)
JPEG = bytearray(b"\xff\xd8\xff\xe0" + b"0" * 64)
CHAT = 7


class FakeLinks:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error
        self.calls: list[str] = []

    async def fetch(self, url):
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        return self.result


def html_result(body_html: str):
    return links_mod.FetchResult(
        "https://example.com/a", "text/html; charset=utf-8", body_html.encode(), False
    )


class EditFailsBot(FakeBot):
    async def edit_message_text(self, *args, **kw):
        self._record("edit_message_text", **kw)
        raise RuntimeError("message to edit not found")


class GateTranscriber(FakeTranscriber):
    """Blocks inside transcribe until ``gate`` is set."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.gate = asyncio.Event()

    async def transcribe(self, audio, *, filename, content_type):
        await self.gate.wait()
        return await super().transcribe(audio, filename=filename, content_type=content_type)


@contextmanager
def env(
    *,
    transcriber=None,
    vision=None,
    links=None,
    router=None,
    bot=None,
    audio=b"audio-bytes",
    image=JPEG,
    notes_as_file=False,
):
    settings = SimpleNamespace(
        capture_audio_max_seconds=600,
        capture_audio_max_bytes=20 * MIB,
        capture_image_max_bytes=20 * MIB,
        capture_link_max_chars=4000,
    )

    async def download(file_id):
        if file_id.startswith("photo"):
            return image if isinstance(image, bytearray) else bytearray(image), "photos/f.jpg"
        return audio if isinstance(audio, bytearray) else bytearray(audio), "voice/f.oga"

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bot.db"))
        try:
            notes_dir = os.path.join(tmp, "notes")
            if notes_as_file:
                open(notes_dir, "w").close()
            else:
                os.makedirs(notes_dir)
            router = router or FakeRouter(["Halo dunia."])
            service = CaptureService(
                store, notes_dir, settings, transcriber, vision, links, router, None,
                downloader=download,
            )
            bot = bot or FakeBot()
            repo = RoutineRepo(store)
            queue = CaptureQueue(2)
            app = SimpleNamespace(
                bot=bot,
                bot_data={
                    "capture_service": service,
                    "capture_queue": queue,
                    "routine_repo": repo,
                    "settings": settings,
                },
            )
            yield SimpleNamespace(
                store=store, service=service, bot=bot, repo=repo, queue=queue,
                app=app, notes_dir=notes_dir, router=router,
                transcriber=transcriber, vision=vision, links=links,
            )
        finally:
            store.close()


def voice_ref(**kw):
    return MediaRef(kind="voice", file_id="voice1", duration_s=5, size_bytes=100, **kw)


def photo_ref(caption=None):
    return MediaRef(kind="photo", file_id="photo1", size_bytes=100, mime="image/jpeg",
                    caption=caption)


def note_text(e) -> str:
    files = [os.path.join(r, f) for r, _, fs in os.walk(e.notes_dir) for f in fs]
    assert len(files) == 1
    with open(files[0], encoding="utf-8") as fh:
        return fh.read()


def fs(text, value):
    import re

    return re.search(rf'fetch_status: "?{value}"?', text) is not None


def note_count(e) -> int:
    return sum(len(fs) for _, _, fs in os.walk(e.notes_dir))


async def drain(queue):
    while queue._tasks:
        await asyncio.gather(*list(queue._tasks))


def button_data(call_kwargs) -> str | None:
    markup = call_kwargs.get("reply_markup")
    if markup is None:
        return None
    return markup.inline_keyboard[0][0].callback_data


def button_row(call_kwargs) -> list[str | None]:
    """callback_data of the first keyboard row (Undo, 5 Terakhir, Hapus)."""
    markup = call_kwargs.get("reply_markup")
    if markup is None:
        return []
    return [b.callback_data for b in markup.inline_keyboard[0]]


# ------------------------------------------------------------------- voice


def test_voice_saved_end_to_end_with_single_calls():
    """**Validates: Requirements 3.1, 3.2, 8.3**"""
    with env(transcriber=FakeTranscriber("eh halo dunia"), router=FakeRouter(["Halo dunia."])) as e:
        out = asyncio.run(e.service.capture_voice(10, voice_ref(), WHEN))
        assert out.saved and out.label.startswith(texts.CAPTURE_CONFIRM_VOICE)
        assert e.store.get_capture(10) is not None
        assert "eh halo dunia" in note_text(e)
    assert len(e.transcriber.calls) == 1
    assert e.transcriber.calls[0]["filename"].endswith(".ogg")
    assert len(e.router.calls) == 1


def test_voice_keeps_raw_when_cleanup_fails():
    """**Validates: Requirements 3.2**"""
    with env(transcriber=FakeTranscriber("halo dunia"), router=FakeRouter([RuntimeError("x")])) as e:
        out = asyncio.run(e.service.capture_voice(11, voice_ref(), WHEN))
        assert out.saved
        assert texts.CAPTURE_NOT_CLEANED in out.label
        assert "halo dunia" in note_text(e)


def test_voice_without_speech_saves_nothing():
    """**Validates: Requirements 3.7**"""
    with env(transcriber=FakeTranscriber("   "), router=FakeRouter(["x"])) as e:
        out = asyncio.run(e.service.capture_voice(12, voice_ref(), WHEN))
        assert out.status == ST_NOTHING and out.message == texts.CAPTURE_NO_SPEECH
        assert note_count(e) == 0 and e.store.get_capture(12) is None
    assert e.router.calls == []


# -------------------------------------------------------------------- link

LONG_PAGE = "<html><head><title>Judul Halaman</title></head><body><p>" + (
    "Kalimat isi halaman yang cukup panjang. " * 12
) + "</p></body></html>"
JS_PAGE = (
    '<html><head><title>Aplikasi</title><meta name="description" content="Deskripsi singkat">'
    "</head><body><div id='root'></div></body></html>"
)


def test_link_ok_summarized_with_one_fetch_and_one_router_call():
    """**Validates: Requirements 4.9**"""
    fake = FakeLinks(html_result(LONG_PAGE))
    with env(links=fake, router=FakeRouter(["Ringkasan halaman."])) as e:
        out = asyncio.run(e.service.capture_link(20, "lihat https://example.com/a", WHEN))
        assert out.saved and out.notice is None
        text = note_text(e)
        assert fs(text, "ok") and "Ringkasan halaman." in text
    assert fake.calls == ["https://example.com/a"]
    assert len(e.router.calls) == 1


def test_link_partial_saves_title_and_tells_js_needed():
    """**Validates: Requirements 4.12**"""
    fake = FakeLinks(html_result(JS_PAGE))
    with env(links=fake, router=FakeRouter(["x"])) as e:
        out = asyncio.run(e.service.capture_link(21, "https://example.com/a", WHEN))
        assert out.saved and out.notice == texts.CAPTURE_LINK_JS_ONLY
        text = note_text(e)
        assert fs(text, "partial") and "Aplikasi" in text
    assert e.router.calls == []


def test_link_failed_still_saves_note_with_reason():
    """**Validates: Requirements 4.9**"""
    fake = FakeLinks(error=links_mod.LinkError(links_mod.REASON_TIMEOUT))
    with env(links=fake, router=FakeRouter(["x"])) as e:
        out = asyncio.run(e.service.capture_link(22, "catat https://example.com/a", WHEN))
        assert out.saved and out.notice == texts.CAPTURE_LINK_TIMEOUT
        assert fs(note_text(e), "failed")
        assert e.store.get_capture(22) is not None
    assert e.router.calls == []


# ------------------------------------------------------------------- photo


def test_photo_ok_one_vision_call_no_router():
    """**Validates: Requirements 5.6, 8.3**"""
    with env(vision=FakeVision("Sebuah kucing di sofa.", "MENU")) as e:
        out = asyncio.run(e.service.capture_photo(30, photo_ref("kucing"), WHEN))
        assert out.saved and out.label == texts.CAPTURE_CONFIRM_PHOTO
        text = note_text(e)
        assert "kucing" in text and "MENU" in text
    assert len(e.vision.calls) == 1 and e.vision.calls[0]["mime"] == "image/jpeg"
    assert e.router.calls == []


def test_photo_failed_with_caption_saves_caption_only():
    """**Validates: Requirements 5.6**"""
    with env(vision=FakeVision(error=AIUnavailable("down"))) as e:
        out = asyncio.run(e.service.capture_photo(31, photo_ref("caption saya"), WHEN))
        assert out.saved and out.notice == texts.CAPTURE_PHOTO_UNREADABLE
        assert "caption saya" in note_text(e)
        assert e.store.get_capture(31) is not None
    assert len(e.vision.calls) == 1


def test_photo_failed_without_caption_saves_nothing_and_offers_retry():
    """**Validates: Requirements 5.7, 7.2**"""
    with env(vision=FakeVision(error=AIUnavailable("down"))) as e:
        out = asyncio.run(e.service.capture_photo(32, photo_ref(), WHEN))
        assert out.status == ST_FAILED and out.retryable
        assert out.message == texts.CAPTURE_VISION_FAILED
        assert note_count(e) == 0 and e.store.get_capture(32) is None


# ---------------------------------------------------- progress then edit


def test_progress_message_is_edited_into_the_result():
    """**Validates: Requirements 3.1, 6.2**"""

    async def scenario(e):
        job = lambda: e.service.capture_voice(40, voice_ref(), WHEN)  # noqa: E731
        started = await start_capture(
            e.app, chat_id=CHAT, message_id=40, when=WHEN,
            progress_text=texts.CAPTURE_PROGRESS_VOICE, job=job, reply_to_message_id=40,
        )
        await drain(e.queue)
        return started

    with env(transcriber=FakeTranscriber("halo dunia"), router=FakeRouter(["Halo dunia."])) as e:
        assert asyncio.run(scenario(e)) is True
        assert e.bot.names() == ["send_message", "edit_message_text"]
        progress = e.bot.calls[0][1]
        edit = e.bot.calls[1][1]
        assert progress["text"] == texts.CAPTURE_PROGRESS_VOICE
        assert edit["message_id"] == e.bot.sent[0].message_id
        assert edit["text"] != texts.CAPTURE_PROGRESS_VOICE
        assert button_row(edit) == ["un:40", "ls:", "del:40"]


def test_failed_edit_falls_back_to_new_message():
    """**Validates: Requirements 6.2**"""

    async def scenario(e):
        await start_capture(
            e.app, chat_id=CHAT, message_id=41, when=WHEN,
            progress_text=texts.CAPTURE_PROGRESS_VOICE,
            job=lambda: e.service.capture_voice(41, voice_ref(), WHEN),
            reply_to_message_id=41,
        )
        await drain(e.queue)

    with env(transcriber=FakeTranscriber("halo dunia"), bot=EditFailsBot()) as e:
        asyncio.run(scenario(e))
        assert e.bot.names() == ["send_message", "edit_message_text", "send_message"]
        assert button_row(e.bot.calls[2][1]) == ["un:41", "ls:", "del:41"]
        assert e.store.get_capture(41) is not None


# ------------------------------------------------- Requirement 7 failures


def test_unconfigured_provider_rejects_media_but_text_and_links_still_work():
    """**Validates: Requirements 7.1, 7.8**"""
    fake = FakeLinks(error=links_mod.LinkError(links_mod.REASON_NETWORK))
    with env(
        transcriber=FakeTranscriber(configured=False),
        vision=FakeVision(configured=False),
        links=fake,
    ) as e:
        v = asyncio.run(e.service.capture_voice(50, voice_ref(), WHEN))
        p = asyncio.run(e.service.capture_photo(51, photo_ref(), WHEN))
        for out in (v, p):
            assert out.status == ST_REJECTED and not out.retryable
            assert out.message == texts.CAPTURE_AI_NOT_CONFIGURED
        t = asyncio.run(e.service.save_text(52, "catatan biasa", WHEN))
        link = asyncio.run(e.service.capture_link(53, "https://example.com/a", WHEN))
        assert t.saved and link.saved
    assert e.transcriber.calls == [] and e.vision.calls == []


@pytest.mark.parametrize(
    "exc", [AIUnavailable("429 rate limited"), TimeoutError("slow"), OSError("reset")]
)
def test_provider_failure_shows_fixed_text_leaks_nothing_and_continues(exc, caplog):
    """**Validates: Requirements 7.1, 7.2**"""
    secret = "test-secret-key-aaaa"
    with env(transcriber=FakeTranscriber(error=type(exc)(f"{exc} {secret}"))) as e:
        out = asyncio.run(e.service.capture_voice(60, voice_ref(), WHEN))
        assert out.status == ST_FAILED and out.retryable
        assert out.message == texts.CAPTURE_TRANSCRIBE_FAILED
        assert note_count(e) == 0 and e.store.get_capture(60) is None
        e.transcriber.error = None
        again = asyncio.run(e.service.save_text(61, "pesan berikutnya", WHEN))
        assert again.saved
    assert secret not in caplog.text and secret not in out.message


def test_pipeline_overrun_counts_as_unavailable(monkeypatch):
    """**Validates: Requirements 7.5**"""

    class Hanging(FakeTranscriber):
        async def transcribe(self, audio, *, filename, content_type):
            await asyncio.sleep(30)

    monkeypatch.setattr(service_mod, "PIPELINE_TIMEOUT_SECONDS", 0.05)
    with env(transcriber=Hanging()) as e:
        out = asyncio.run(e.service.capture_voice(62, voice_ref(), WHEN))
        assert out.status == ST_FAILED and out.retryable
        assert e.store.get_capture(62) is None


def test_write_failure_keeps_no_row():
    """**Validates: Requirements 7.6**"""
    with env(transcriber=FakeTranscriber("halo dunia"), notes_as_file=True) as e:
        out = asyncio.run(e.service.capture_voice(63, voice_ref(), WHEN))
        assert out.status == ST_WRITE_FAILED
        assert out.message == texts.CAPTURE_WRITE_FAILED
        assert e.store.get_capture(63) is None


def test_unexpected_error_shows_internal_error_and_logs_type_only(caplog):
    """**Validates: Requirements 7.7**"""
    secret = "sensitive-detail-000"
    with env(transcriber=FakeTranscriber(error=ValueError(secret))) as e:
        out = asyncio.run(e.service.capture_voice(64, voice_ref(), WHEN))
        assert out.status == ST_ERROR and out.message == texts.INTERNAL_ERROR
        assert e.store.get_capture(64) is None
    assert "ValueError" in caplog.text and secret not in caplog.text


# ------------------------------------------------------------- retry flow


def _failed_capture(e, message_id=70):
    """Run a failing voice capture through the queue so the retry record exists."""

    async def scenario():
        await start_capture(
            e.app, chat_id=CHAT, message_id=message_id, when=NOW,
            progress_text=texts.CAPTURE_PROGRESS_VOICE,
            job=lambda: e.service.capture_voice(message_id, voice_ref(), NOW),
            reply_to_message_id=message_id,
            retry=("voice", "voice1", None),
        )
        await drain(e.queue)

    asyncio.run(scenario())


NOW = datetime.now(timezone.utc).replace(microsecond=0)


def test_failure_stores_retry_record_and_shows_button():
    """**Validates: Requirements 7.2**"""
    with env(transcriber=FakeTranscriber(error=AIUnavailable("down"))) as e:
        _failed_capture(e)
        edit = e.bot.calls[1][1]
        assert e.bot.names() == ["send_message", "edit_message_text"]
        assert edit["text"] == texts.CAPTURE_TRANSCRIBE_FAILED
        assert button_data(edit) == "cr:70"
        record = e.repo.get_capture_retry(70)
        assert (record.media_kind, record.file_id, record.caption) == ("voice", "voice1", None)
        assert record.progress_message_id == e.bot.sent[0].message_id


def test_retry_tap_runs_pipeline_deletes_record_and_answers():
    """**Validates: Requirements 7.3**"""
    with env(transcriber=FakeTranscriber(error=AIUnavailable("down"))) as e:
        _failed_capture(e)
        e.transcriber.error = None
        e.transcriber.text = "halo dunia"
        progress_id = e.bot.sent[0].message_id
        query = FakeQuery("cr:70", FakeMessage(message_id=progress_id, chat_id=CHAT))

        async def tap():
            await retry_callback(
                SimpleNamespace(callback_query=query), SimpleNamespace(application=e.app)
            )
            await drain(e.queue)

        asyncio.run(tap())
        assert e.store.get_capture(70) is not None
        assert e.repo.get_capture_retry(70) is None
        assert len(query.answers) == 1
        assert e.bot.names()[-1] == "edit_message_text"
        assert e.bot.calls[-1][1]["message_id"] == progress_id


def test_retry_double_tap_runs_once_and_answers_in_progress():
    """**Validates: Requirements 7.4**"""
    with env(transcriber=GateTranscriber(error=AIUnavailable("down"))) as e:
        e.transcriber.gate.set()
        _failed_capture(e)
        e.transcriber.error = None
        e.transcriber.gate.clear()
        calls_before = len(e.transcriber.calls)
        progress_id = e.bot.sent[0].message_id
        first = FakeQuery("cr:70", FakeMessage(message_id=progress_id, chat_id=CHAT))
        second = FakeQuery("cr:70", FakeMessage(message_id=progress_id, chat_id=CHAT), query_id="q2")
        ctx = SimpleNamespace(application=e.app)

        async def taps():
            await retry_callback(SimpleNamespace(callback_query=first), ctx)
            await asyncio.sleep(0)
            await retry_callback(SimpleNamespace(callback_query=second), ctx)
            e.transcriber.gate.set()
            await drain(e.queue)

        asyncio.run(taps())
        assert second.answers == [(texts.CAPTURE_IN_PROGRESS, {})]
        assert len(e.transcriber.calls) == calls_before + 1
        assert note_count(e) == 1


def test_expired_retry_record_is_refused_and_removed():
    """**Validates: Requirements 7.2**"""
    old = NOW - timedelta(hours=25)
    with env(transcriber=FakeTranscriber("halo")) as e:
        e.repo.put_capture_retry(71, "voice", "voice1", None, 9, old)
        query = FakeQuery("cr:71", FakeMessage(message_id=9, chat_id=CHAT))
        asyncio.run(
            retry_callback(
                SimpleNamespace(callback_query=query), SimpleNamespace(application=e.app)
            )
        )
        assert query.answers[0][0] == texts.CAPTURE_RETRY_EXPIRED
        assert e.repo.get_capture_retry(71) is None
        assert e.transcriber.calls == []


# ------------------------------------------------------- memory proxy


def test_peak_allocations_stay_under_40_mib_for_max_audio_and_photo():
    """**Validates: Requirements 8.3, 33.10**"""
    audio = bytearray(10 * MIB)
    image = bytearray(b"\xff\xd8\xff\xe0") + bytearray(5 * MIB)
    with env(
        transcriber=FakeTranscriber("halo dunia"),
        vision=FakeVision("Sebuah gambar."),
        audio=audio,
        image=image,
    ) as e:

        async def both():
            v = await e.service.capture_voice(80, voice_ref(), WHEN)
            p = await e.service.capture_photo(81, photo_ref(), WHEN)
            return v, p

        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            v, p = asyncio.run(both())
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert v.saved and p.saved
    assert peak < 40 * MIB
