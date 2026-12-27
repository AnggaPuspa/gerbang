from types import SimpleNamespace

from app.main import _setup_media
from app.media.config import MediaSettings


def settings(**media):
    return SimpleNamespace(media=MediaSettings(**media), groq_api_key="", groq_base_url="https://g.test/v1")


def test_disabled_worker_is_not_wired():
    data = {}
    _setup_media(data, settings(enabled=False), SimpleNamespace(configured=True))
    assert "media" not in data


def test_no_usable_provider_is_not_wired():
    data = {}
    _setup_media(data, settings(), SimpleNamespace(configured=False))
    assert "media" not in data


def test_wired_when_a_provider_is_usable():
    data = {}
    _setup_media(data, settings(), SimpleNamespace(configured=True))
    assert data["media"].configured


def test_audio_only_key_wires_worker_for_voice_to_agent():
    from app.media.service import MediaWorker
    off = SimpleNamespace(configured=False)
    on = SimpleNamespace(configured=True)
    for flag, expected in ((True, True), (False, False)):
        st = SimpleNamespace(media=MediaSettings(voice_to_agent=flag))
        worker = MediaWorker(st, {"groq": off, "openrouter": off}, audio={"groq": on})
        assert worker.configured is expected
