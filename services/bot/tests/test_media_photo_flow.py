import logging
import re
import tracemalloc
from types import SimpleNamespace

from app.agent import handlers
from app.agent.runner import AgentResult
from app.media.config import MediaSettings
from tests.conftest import FakeMessage
from tests.media_helpers import READING, ScriptedProvider, fail, make_worker
from tests.test_upload_handlers import Env, photo
from tests.upload_helpers import JPEG, arun

CAPTION = "Masukin ini ke foto arsip jika gak ada buat folder baru"


def env_with(tmp_path, worker=None, **kw):
    env = Env(tmp_path, **kw)
    if worker is not None:
        env.bot_data["media"] = worker
    return env


class ModelRunner:
    """Plays the model: reads the fenced text and calls drive_upload with plausible args."""

    def __init__(self, env):
        self.env, self.requests, self.outputs = env, [], []

    async def run(self, req, ctx):
        self.requests.append(req)
        name = re.search(r"usulan-nama: (\S+)", req.text).group(1)
        args = {"title": name.replace("-", " "), "folder": "foto-arsip"}
        out = await self.env.registry.get("drive_upload").handler(ctx, args)
        self.outputs.append(out)
        return AgentResult(out)


@arun
async def test_acceptance_photo_caption_agent_gets_only_fenced_text(tmp_path):
    worker = make_worker()
    env = env_with(tmp_path, worker)
    model = ModelRunner(env)
    env.agent.runner = model
    msg = photo(CAPTION)
    await handlers.agent_photo(env.update(msg), env.context)
    req = model.requests[0]
    assert req.images == ()
    assert CAPTION in req.text
    assert '<hasil-baca-media jenis="foto">' in req.text and req.text.count("</hasil-baca-media>") == 1
    assert "deskripsi: Slide arsitektur Hadoop." in req.text
    path = env.drive.uploads[0]["params"]["path"]
    assert path == "foto-arsip/slide-arsitektur-hadoop.jpg"
    assert not re.search(r"\d{4}|\d{2}[.:]\d{2}", path)
    assert env.drive.uploads[0]["body"] == JPEG
    assert worker._vision["groq"].calls[0]["caption"] == CAPTION


@arun
async def test_groq_fails_openrouter_used(tmp_path):
    groq, orr = ScriptedProvider(fail(500)), ScriptedProvider(READING)
    env = env_with(tmp_path, make_worker(groq, orr))
    await handlers.agent_photo(env.update(photo("apa ini?")), env.context)
    assert len(groq.calls) == 1 and len(orr.calls) == 1
    assert env.runner.requests[0].images == ()


@arun
async def test_all_providers_fail_friendly_reply_and_attachment_remembered(tmp_path):
    worker = make_worker(ScriptedProvider(fail(500)), ScriptedProvider(fail(None)))
    env = env_with(tmp_path, worker)
    msg = photo("simpan")
    await handlers.agent_photo(env.update(msg), env.context)
    assert msg.replies[-1].text == "Aku belum bisa membaca gambar sekarang, coba lagi nanti ya."
    assert env.runner.requests == []
    item = env.recent.get(1)
    assert item is not None and item.file_id == "big-photo"
    follow = FakeMessage("simpan ke Drive")
    env.runner.args = {"title": "Foto", "folder": "foto-arsip"}
    await handlers.agent_message(env.update(follow), env.context)
    assert "simpan ke Drive" in env.runner.requests[0].text and "lampiran-terbaru" in env.runner.requests[0].text
    assert env.drive.uploads and env.drive.uploads[0]["body"] == JPEG


@arun
async def test_legacy_flag_sends_image_to_agent_when_all_fail(tmp_path):
    worker = make_worker(ScriptedProvider(fail(500)), ScriptedProvider(fail(500)), legacy_image_to_agent=True)
    env = env_with(tmp_path, worker)
    seen = []

    async def run(req, ctx):
        seen.append(req.images)
        return AgentResult("ok")

    env.runner.run = run
    await handlers.agent_photo(env.update(photo("lihat")), env.context)
    assert seen[0] == (JPEG,)


@arun
async def test_legacy_flag_off_never_sends_images(tmp_path):
    worker = make_worker(ScriptedProvider(fail(500)), ScriptedProvider(fail(500)))
    env = env_with(tmp_path, worker)
    await handlers.agent_photo(env.update(photo("lihat")), env.context)
    assert env.runner.requests == []


@arun
async def test_without_media_in_bot_data_old_behavior(tmp_path):
    env = env_with(tmp_path)
    seen = []

    async def run(req, ctx):
        seen.append(req.images)
        return AgentResult("ok")

    env.runner.run = run
    await handlers.agent_photo(env.update(photo("ini apa?")), env.context)
    assert seen[0] == (JPEG,)


@arun
async def test_no_caption_photo_still_replies(tmp_path):
    env = env_with(tmp_path, make_worker())
    msg = photo(None)
    await handlers.agent_photo(env.update(msg), env.context)
    assert env.runner.requests[0].text.startswith("Apa isi gambar ini?")
    assert msg.replies


@arun
async def test_photosize_for_worker_is_small_while_recent_keeps_largest(tmp_path):
    env = env_with(tmp_path, make_worker())
    env.drive.files["/file/bot/mid"] = JPEG + b"m"
    sizes = [
        SimpleNamespace(file_id="small", width=10, height=10, file_size=50),
        SimpleNamespace(file_id="mid", width=800, height=600, file_size=200_000),
        SimpleNamespace(file_id="huge", width=4000, height=3000, file_size=4_000_000),
    ]
    await handlers.agent_photo(env.update(FakeMessage(None, caption="x", photo=sizes)), env.context)
    assert env.bot_data["media"]._vision["groq"].calls[0]["size"] == len(JPEG) + 1
    assert env.recent.get(1).file_id == "huge"


@arun
async def test_image_document_over_limit_keeps_too_big_reply(tmp_path):
    env = env_with(tmp_path, make_worker())
    doc = SimpleNamespace(file_id="d1", file_name="a.png", file_size=2_000_000, mime_type="image/png")
    msg = FakeMessage(None, caption="x", document=doc)
    await handlers.agent_photo(env.update(msg), env.context)
    assert msg.replies[-1].text == "Gambarnya terlalu besar, kirim yang lebih kecil ya."
    assert env.runner.requests == []


@arun
async def test_image_document_within_limit_is_read(tmp_path):
    env = env_with(tmp_path, make_worker())
    env.drive.files["/file/bot/d2"] = JPEG
    doc = SimpleNamespace(file_id="d2", file_name="a.jpg", file_size=len(JPEG), mime_type="image/jpeg")
    await handlers.agent_photo(env.update(FakeMessage(None, caption="x", document=doc)), env.context)
    assert env.runner.requests[0].images == () and "hasil-baca-media" in env.runner.requests[0].text


@arun
async def test_album_of_three_is_processed_one_by_one(tmp_path):
    groq = ScriptedProvider()
    env = env_with(tmp_path, make_worker(groq))
    for i in range(3):
        await handlers.agent_photo(env.update(photo(f"foto {i}")), env.context)
    assert len(groq.calls) == 3 and len(env.runner.requests) == 3


@arun
async def test_recent_snippet_comes_from_reading_and_logs_are_clean(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    env = env_with(tmp_path, make_worker())
    await handlers.agent_photo(env.update(photo("rahasia-caption")), env.context)
    assert env.recent.get(1).snippet.startswith("Slide arsitektur Hadoop")
    text = caplog.text
    assert "rahasia-caption" not in text and "Hadoop" not in text and "base64" not in text


@arun
async def test_memory_peak_and_bytes_not_retained(tmp_path):
    big = b"\xff\xd8\xff\xe0" + b"x" * 1_400_000
    env = env_with(tmp_path, make_worker())
    env.drive.files["/file/bot/big-photo"] = big
    tracemalloc.start()
    try:
        await handlers.agent_photo(env.update(photo("x")), env.context)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 12 * 1024 * 1024
    item = env.recent.get(1)
    assert not any(isinstance(v, (bytes, bytearray)) and len(v) > 1000 for v in vars(item).values())
    assert env.runner.requests[0].images == ()


def test_worker_settings_default_limit_is_1_5_mb():
    assert MediaSettings().image_max_bytes == 1_572_864
