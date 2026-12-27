import asyncio
import json
import logging

import httpx
import pytest

from app.uploads.client import DriveUploader, UploadError
from app.uploads.telegram_stream import TelegramFileError, open_telegram_stream
from tests.upload_helpers import arun, TOKEN, FakeDrive


def factory(data: bytes):
    async def gen():
        for i in range(0, len(data), 7):
            yield data[i : i + 7]

    return gen


@arun
async def test_success_sends_raw_body_with_content_length_and_bearer():
    d = FakeDrive()
    up = d.uploader()
    res = await up.upload("courses/a-b-c.pdf", factory(b"hello world"), 11)
    assert res.path == "courses/a-b-c.pdf" and res.status == "created"
    sent = d.uploads[0]
    assert sent["method"] == "PUT" and sent["path"] == "/upload"
    assert sent["params"] == {"path": "courses/a-b-c.pdf", "on_conflict": "rename"}
    assert sent["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert sent["headers"]["content-length"] == "11"
    assert "transfer-encoding" not in sent["headers"]
    assert sent["body"] == b"hello world"


@arun
async def test_final_path_comes_from_response():
    d = FakeDrive()
    d.status_name = "renamed"
    d.upload_json = {"status": "renamed", "path": "dokumen/x-2.jpg", "requested_path": "dokumen/x.jpg", "name": "x-2.jpg", "size": 3}
    res = await d.uploader().upload("dokumen/x.jpg", factory(b"abc"), 3)
    assert res.path == "dokumen/x-2.jpg" and res.status == "renamed" and res.requested_path == "dokumen/x.jpg"


@pytest.mark.parametrize(
    "status,code",
    [(400, "bad_path"), (401, "unauthorized"), (403, "protected_path"), (403, "upload_disabled"),
     (405, "method_not_allowed"), (409, "conflict_exhausted"), (413, "too_large"),
     (415, "extension_not_allowed"), (415, "content_mismatch")],
)
@arun
async def test_error_mapping_no_retry_on_4xx(status, code):
    d = FakeDrive()
    d.upload_status = status
    d.upload_json = {"error": code, "message": "server detail"}
    with pytest.raises(UploadError) as ei:
        await d.uploader().upload("a/b.pdf", factory(b"x"), 1)
    assert ei.value.code == code and not ei.value.retryable
    assert "server detail" not in ei.value.message
    assert len(d.uploads) == 1


@arun
async def test_retry_once_on_503_then_success_reopens_source():
    d = FakeDrive()
    d.statuses = [503, 201]
    opened = []

    def src():
        opened.append(1)
        return factory(b"data")()

    res = await d.uploader().upload("a/b.pdf", src, 4)
    assert res.path == "a/b.pdf" and len(d.uploads) == 2 and len(opened) == 2
    assert d.uploads[1]["body"] == b"data"


@pytest.mark.parametrize("status", [500, 502, 504])
@arun
async def test_5xx_other_than_503_is_not_retried(status):
    d = FakeDrive()
    d.statuses = [status, 201]
    with pytest.raises(UploadError) as ei:
        await d.uploader().upload("a/b.pdf", factory(b"x"), 1)
    assert ei.value.code == "internal_error" and not ei.value.retryable and len(d.uploads) == 1


@pytest.mark.parametrize("exc", [httpx.ReadTimeout("slow"), httpx.ReadError("reset"), httpx.WriteTimeout("w")])
@arun
async def test_lost_response_is_not_retried(exc):
    calls = []

    def boom(request):
        calls.append(1)
        raise exc

    up = DriveUploader("http://x:1", TOKEN, http=httpx.AsyncClient(transport=httpx.MockTransport(boom)), backoff_seconds=0)
    with pytest.raises(UploadError) as ei:
        await up.upload("a/b.pdf", factory(b"x"), 1)
    assert ei.value.code == "network" and len(calls) == 1


@arun
async def test_asyncio_timeout_is_not_retried():
    d = FakeDrive()
    up = d.uploader()
    up._timeout = 0.05

    async def slow():
        await asyncio.sleep(1)
        yield b"x"

    with pytest.raises(UploadError) as ei:
        await up.upload("a/b.pdf", lambda: slow(), 1)
    assert ei.value.code == "timeout" and len(d.uploads) <= 1


@arun
async def test_network_error_retried_then_mapped():
    calls = []

    def boom(request):
        calls.append(1)
        raise httpx.ConnectError("nope")

    up = DriveUploader("http://x:1", TOKEN, http=httpx.AsyncClient(transport=httpx.MockTransport(boom)), backoff_seconds=0)
    with pytest.raises(UploadError) as ei:
        await up.upload("a/b.pdf", factory(b"x"), 1)
    assert ei.value.code == "network" and len(calls) == 2


@arun
async def test_token_path_and_body_not_logged(caplog):
    d = FakeDrive()
    d.upload_status = 403
    d.upload_json = {"error": "protected_path", "message": "m"}
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # as app.logging_setup does
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    with pytest.raises(UploadError):
        await d.uploader().upload("secret-folder/secret-name.pdf", factory(b"SECRETBODY"), 10)
    text = caplog.text
    assert TOKEN not in text and "secret-name" not in text and "SECRETBODY" not in text


@arun
async def test_telegram_stream_rejects_big_file_before_download():
    d = FakeDrive()
    d.files["/file/bot/big"] = b"x" * 50
    bot = d.bot()
    with pytest.raises(TelegramFileError) as ei:
        await open_telegram_stream(bot, "big", d.client(), max_bytes=10)
    assert "20 MB" in ei.value.message


@arun
async def test_telegram_stream_yields_chunks():
    d = FakeDrive()
    d.files["/file/bot/f"] = b"y" * 150_000
    fac, size = await open_telegram_stream(d.bot(), "f", d.client())
    chunks = [c async for c in fac()]
    assert size == 150_000 and b"".join(chunks) == d.files["/file/bot/f"]
    assert max(len(c) for c in chunks) <= 64 * 1024
