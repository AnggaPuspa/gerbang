"""Property tests for the capture service (media pre-checks)."""

from __future__ import annotations

import asyncio
import re
import tempfile
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
from hypothesis import HealthCheck, given, settings as hsettings
from hypothesis import strategies as st

from app.ai.openrouter import AIUnavailable
from app.capture.service import (
    ALLOWED_IMAGE_MIMES,
    CaptureQueue,
    CaptureService,
    MediaRef,
    check_audio,
    check_image_document,
    pick_photo_size,
)
from tests.conftest import FakeRouter, FakeTranscriber, FakeVision

# Feature: daily-capture-routines-natural-ask, Property 15: Media pre-checks
# accept exactly the allowed inputs and send audio unchanged


@given(
    duration=st.integers(min_value=0, max_value=10_000),
    size=st.integers(min_value=0, max_value=10**9),
    max_seconds=st.integers(min_value=1, max_value=10_000),
    max_bytes=st.integers(min_value=1, max_value=10**9),
)
def test_check_audio_accepts_iff_within_both_limits(duration, size, max_seconds, max_bytes):
    """**Validates: Requirements 3.6, 3.9**"""
    expected = duration <= max_seconds and size <= max_bytes
    assert (
        check_audio(duration, size, max_seconds=max_seconds, max_bytes=max_bytes)
        is expected
    )


@given(
    mime=st.one_of(
        st.sampled_from(sorted(ALLOWED_IMAGE_MIMES)),
        st.sampled_from(["image/gif", "image/svg+xml", "application/pdf", "text/plain", ""]),
        st.none(),
    ),
    size=st.integers(min_value=0, max_value=10**8),
    max_bytes=st.integers(min_value=1, max_value=10**8),
)
def test_check_image_document_accepts_iff_type_and_size_ok(mime, size, max_bytes):
    """**Validates: Requirements 5.2, 5.3**"""
    expected = mime in ALLOWED_IMAGE_MIMES and size <= max_bytes
    assert check_image_document(mime, size, max_bytes=max_bytes) is expected


@given(
    dims=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=4000),
            st.integers(min_value=1, max_value=4000),
            st.integers(min_value=0, max_value=10**7),
        ),
        max_size=6,
    ),
    max_bytes=st.integers(min_value=1, max_value=10**7),
)
def test_pick_photo_size_returns_largest_within_cap_or_none(dims, max_bytes):
    """**Validates: Requirements 5.2, 5.3**"""
    sizes = [SimpleNamespace(width=w, height=h, file_size=b) for w, h, b in dims]
    chosen = pick_photo_size(sizes, max_bytes)
    allowed = [s for s in sizes if s.file_size <= max_bytes]
    if not allowed:
        assert chosen is None
    else:
        assert chosen in allowed
        assert chosen.width * chosen.height == max(s.width * s.height for s in allowed)


class _RecordingTranscriber(FakeTranscriber):
    def __init__(self) -> None:
        super().__init__("halo")
        self.received: list[bytes] = []

    async def transcribe(self, audio, *, filename, content_type):
        self.received.append(bytes(audio))
        return await super().transcribe(audio, filename=filename, content_type=content_type)


class _Store:
    def get_capture(self, message_id):
        return None

    def insert_capture(self, *args):
        return True


@given(audio=st.binary(min_size=1, max_size=2048))
def test_audio_bytes_reach_transcriber_unchanged_with_ogg_name(audio):
    """**Validates: Requirements 3.6, 5.8**"""
    transcriber = _RecordingTranscriber()
    settings = SimpleNamespace(
        capture_audio_max_seconds=600, capture_audio_max_bytes=10**6
    )

    async def download(file_id):
        return bytearray(audio), "voice/file_1.oga"

    with tempfile.TemporaryDirectory() as notes_dir:
        service = CaptureService(
            _Store(), notes_dir, settings, transcriber, None, None,
            FakeRouter(["halo"]), None, downloader=download,
        )
        ref = MediaRef(kind="voice", file_id="f", duration_s=5, size_bytes=len(audio))
        when = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)
        asyncio.run(service.capture_voice(1, ref, when))

    assert transcriber.received == [audio]
    assert transcriber.calls[0]["filename"].endswith(".ogg")

# Feature: daily-capture-routines-natural-ask, Property 16: Capture concurrency
# is bounded and FIFO


@given(
    concurrency=st.integers(min_value=1, max_value=5),
    durations=st.lists(st.integers(min_value=0, max_value=5), min_size=1, max_size=25),
    dup_every=st.integers(min_value=2, max_value=6),
)
@hsettings(deadline=None)
def test_capture_queue_bounded_fifo_and_deduplicated(concurrency, durations, dup_every):
    """**Validates: Requirements 8.1, 5.9**"""
    started: list[int] = []
    running = 0
    peak = 0

    def make_job(key, steps):
        async def job():
            nonlocal running, peak
            started.append(key)
            running += 1
            peak = max(peak, running)
            try:
                for _ in range(steps):
                    await asyncio.sleep(0)
            finally:
                running -= 1

        return job

    async def scenario():
        queue = CaptureQueue(concurrency)
        accepted: list[int] = []
        for key, steps in enumerate(durations):
            assert queue.submit(key, make_job(key, steps)) is True
            accepted.append(key)
            if key % dup_every == 0:  # same key still in flight: refused
                assert queue.submit(key, make_job(key, 0)) is False
        while queue._tasks:
            await asyncio.gather(*list(queue._tasks))
        assert not any(queue.in_flight(k) for k in accepted)
        return accepted

    accepted = asyncio.run(scenario())
    assert peak <= concurrency
    assert started == accepted  # each key once, in submission order

# Feature: daily-capture-routines-natural-ask, Property 13: Capturing the same
# message twice changes nothing


@given(
    kind=st.sampled_from(["text", "forward", "voice", "photo"]),
    message_id=st.integers(min_value=1, max_value=2**31),
    text=st.text(
        alphabet=st.characters(
            whitelist_categories=("Lu", "Ll", "Nd"), max_codepoint=0x24F
        ),
        min_size=1,
        max_size=200,
    ),
)
@hsettings(deadline=None, max_examples=100)
def test_capturing_same_message_twice_changes_nothing(kind, message_id, text):
    """**Validates: Requirements 1.4, 24.4, 26.5**"""
    import os
    import sqlite3

    from app.store import Store

    transcriber = FakeTranscriber(text)
    vision = FakeVision(description=text)
    router = FakeRouter([text])
    settings = SimpleNamespace(
        capture_audio_max_seconds=600,
        capture_audio_max_bytes=10**6,
        capture_image_max_bytes=10**6,
    )

    async def download(file_id):
        if kind == "photo":
            return bytearray(b"\xff\xd8\xff\xe0" + b"0" * 64), "photos/file_1.jpg"
        return bytearray(b"audio-bytes"), "voice/file_1.oga"

    when = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bot.db"))
        notes_dir = os.path.join(tmp, "notes")
        os.makedirs(notes_dir)
        service = CaptureService(
            store, notes_dir, settings, transcriber, vision, None, router, None,
            downloader=download,
        )

        async def capture():
            if kind in ("text", "forward"):
                return await service.save_text(
                    message_id, text, when, is_forward=(kind == "forward")
                )
            if kind == "voice":
                ref = MediaRef(kind="voice", file_id="f", duration_s=5, size_bytes=100)
                return await service.capture_voice(message_id, ref, when)
            ref = MediaRef(kind="photo", file_id="f", size_bytes=100, mime="image/jpeg")
            return await service.capture_photo(message_id, ref, when)

        def snapshot():
            files = sorted(
                os.path.join(r, f) for r, _, fs in os.walk(notes_dir) for f in fs
            )
            contents = [open(p, "rb").read() for p in files]
            conn = sqlite3.connect(os.path.join(tmp, "bot.db"))
            try:
                rows = conn.execute("SELECT * FROM captured_messages").fetchall()
            finally:
                conn.close()
            return files, contents, rows

        try:
            first = asyncio.run(capture())
            assert first.saved
            calls = (
                len(transcriber.calls), len(vision.calls), len(router.calls)
            )
            before = snapshot()

            second = asyncio.run(capture())
            after = snapshot()
        finally:
            store.close()

    assert second.status == "already"
    assert second.path == first.path
    assert len(before[0]) == 1 and len(before[2]) == 1
    assert after == before
    assert (len(transcriber.calls), len(vision.calls), len(router.calls)) == calls

# Feature: daily-capture-routines-natural-ask, Property 14: Empty derived text
# saves nothing


@given(
    kind=st.sampled_from(["text", "forward", "voice"]),
    message_id=st.integers(min_value=1, max_value=2**31),
    blank=st.text(alphabet=" \t\n", max_size=30),
)
@hsettings(deadline=None, max_examples=100)
def test_empty_derived_text_saves_nothing(kind, message_id, blank):
    """**Validates: Requirements 1.7, 3.7, 26.3**"""
    import os
    import sqlite3

    from app.capture.service import ST_NOTHING
    from app.store import Store

    transcriber = FakeTranscriber(blank)
    router = FakeRouter(["ok"])
    settings = SimpleNamespace(
        capture_audio_max_seconds=600,
        capture_audio_max_bytes=10**6,
        capture_image_max_bytes=10**6,
    )

    async def download(file_id):
        return bytearray(b"audio-bytes"), "voice/file_1.oga"

    when = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bot.db"))
        notes_dir = os.path.join(tmp, "notes")
        os.makedirs(notes_dir)
        service = CaptureService(
            store, notes_dir, settings, transcriber, None, None, router, None,
            downloader=download,
        )
        try:
            if kind == "voice":
                ref = MediaRef(kind="voice", file_id="f", duration_s=5, size_bytes=100)
                outcome = asyncio.run(service.capture_voice(message_id, ref, when))
            else:
                outcome = asyncio.run(
                    service.save_text(
                        message_id, blank, when, is_forward=(kind == "forward")
                    )
                )
            files = [f for _, _, fs in os.walk(notes_dir) for f in fs]
            conn = sqlite3.connect(os.path.join(tmp, "bot.db"))
            try:
                rows = conn.execute("SELECT * FROM captured_messages").fetchall()
            finally:
                conn.close()
        finally:
            store.close()

    assert outcome.status == ST_NOTHING
    assert not outcome.saved
    assert outcome.message
    assert files == []
    assert rows == []
    assert router.calls == []

# Feature: daily-capture-routines-natural-ask, Property 39: /catat keeps
# the user's text

_CATAT_WORD = st.text(alphabet="abcdefghijklmnopqrstuvxyz", min_size=1, max_size=12)
_CATAT_LINE = st.lists(_CATAT_WORD, min_size=1, max_size=5).map(" ".join)


@given(
    lines=st.lists(_CATAT_LINE, min_size=0, max_size=4),
    suffix=st.sampled_from(["", "@gerbang_bot"]),
    sep=st.sampled_from(["", " ", "  ", "\t", "\n", " \r\n"]),
    pad=st.sampled_from(["", " ", "\n"]),
    message_id=st.integers(min_value=1, max_value=2**31),
)
@hsettings(deadline=None, max_examples=100)
def test_catat_keeps_text_keys_by_command_id_and_skips_session(
    lines, suffix, sep, pad, message_id
):
    """**Validates: Requirements 26.1, 26.2, 26.3, 26.4**"""
    import os
    import sqlite3

    from app import texts
    from app.capture.handlers import catat_command
    from app.store import Store
    from tests.conftest import FakeBot, FakeMessage

    body = "\n".join(lines)
    if (suffix or body) and not sep:
        sep = " "  # "/catatfoo" is another command; "@bot" needs a separator
    raw = f"/catat{suffix}{sep}{body}{pad}"
    message = FakeMessage(raw, message_id=message_id)
    message.date = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)
    bot = FakeBot()
    settings = SimpleNamespace(
        capture_audio_max_seconds=600,
        capture_audio_max_bytes=10**6,
        capture_image_max_bytes=10**6,
    )
    session_tables = ("ask_session", "ask_turn", "ask_answer_message")

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bot.db"))
        notes_dir = os.path.join(tmp, "notes")
        os.makedirs(notes_dir)
        service = CaptureService(
            store, notes_dir, settings, None, None, None, FakeRouter(["x"]), None,
        )
        context = SimpleNamespace(
            bot=bot,
            application=SimpleNamespace(
                bot=bot, bot_data={"capture_service": service}
            ),
        )
        update = SimpleNamespace(effective_message=message)

        def session_rows():
            conn = sqlite3.connect(os.path.join(tmp, "bot.db"))
            try:
                return [
                    conn.execute(f"SELECT * FROM {t}").fetchall() for t in session_tables
                ]
            finally:
                conn.close()

        try:
            before = session_rows()
            asyncio.run(catat_command(update, context))
            files = [
                os.path.join(r, f) for r, _, fs in os.walk(notes_dir) for f in fs
            ]
            contents = [open(p, "rb").read().decode("utf-8") for p in files]
            conn = sqlite3.connect(os.path.join(tmp, "bot.db"))
            try:
                rows = conn.execute(
                    "SELECT tg_message_id FROM captured_messages"
                ).fetchall()
            finally:
                conn.close()
            after = session_rows()
        finally:
            store.close()

    assert after == before
    if not body:
        assert [r.text for r in message.replies] == [texts.CATAT_USAGE]
        assert files == [] and rows == []
        assert bot.calls == []
    else:
        assert message.replies == []
        assert len(files) == 1 and rows == [(message_id,)]
        assert not re.search(r"tg\d", os.path.basename(files[0]))
        assert body in contents[0].replace("\r\n", "\n")
        assert bot.calls and bot.calls[0][0] == "send_message"

# Feature: daily-capture-routines-natural-ask, Property 18: Failures show fixed
# texts and leak nothing

_FAILURE_EXCEPTIONS = [
    lambda m: AIUnavailable(m),
    lambda m: TimeoutError(m),
    lambda m: OSError(m),
    lambda m: RuntimeError(m),
    lambda m: httpx.ConnectError(m),
]


@given(
    kind=st.sampled_from(["voice", "photo"]),
    make_exc=st.sampled_from(_FAILURE_EXCEPTIONS),
    token=st.text(alphabet="0123456789abcdef", min_size=12, max_size=32),
    content=st.text(alphabet="ghjkmnpqrstvwxyz", min_size=10, max_size=40),
    message_id=st.integers(min_value=1, max_value=2**31),
)
@hsettings(
    deadline=None,
    max_examples=100,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
def test_failures_show_fixed_texts_and_leak_nothing(
    caplog, kind, make_exc, token, content, message_id
):
    """**Validates: Requirements 7.1, 30.2, 30.3**"""
    import logging
    import os

    from app import texts
    from app.store import Store

    api_key = f"sk-or-v1-{token}"
    provider_url = f"https://openrouter.ai/api/v1/audio/{token}?key={api_key}"
    file_url = f"https://api.telegram.org/file/bot123:{token}/voice/file_{token}.oga"
    secrets = [api_key, provider_url, file_url, token]
    error_text = f"boom {api_key} {provider_url} {file_url} {content}"

    constants = {v for k, v in vars(texts).items() if k.isupper() and isinstance(v, str)}
    exc = make_exc(error_text)
    transcriber = FakeTranscriber(content, error=exc)
    vision = FakeVision(description=content, error=exc)
    settings = SimpleNamespace(
        capture_audio_max_seconds=600,
        capture_audio_max_bytes=10**6,
        capture_image_max_bytes=10**6,
    )

    async def download(file_id):
        if kind == "photo":
            return bytearray(b"\xff\xd8\xff\xe0" + b"0" * 64), f"photos/{file_url}"
        return bytearray(b"audio-bytes"), f"voice/{file_url}"

    when = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)
    caplog.clear()
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bot.db"))
        notes_dir = os.path.join(tmp, "notes")
        os.makedirs(notes_dir)
        service = CaptureService(
            store, notes_dir, settings, transcriber, vision, None,
            FakeRouter([content]), None, downloader=download,
        )
        try:
            with caplog.at_level(logging.DEBUG):
                if kind == "voice":
                    ref = MediaRef(
                        kind="voice", file_id=token, duration_s=5, size_bytes=100
                    )
                    outcome = asyncio.run(service.capture_voice(message_id, ref, when))
                else:
                    ref = MediaRef(
                        kind="photo", file_id=token, size_bytes=100,
                        mime="image/jpeg",
                    )
                    outcome = asyncio.run(service.capture_photo(message_id, ref, when))
        finally:
            store.close()

    assert not outcome.saved
    assert outcome.message in constants
    logged = caplog.text + " ".join(
        str(r.getMessage()) + str(r.exc_info) + str(r.exc_text) for r in caplog.records
    )
    for secret in [*secrets, content, error_text]:
        assert secret not in outcome.message
        assert secret not in logged

