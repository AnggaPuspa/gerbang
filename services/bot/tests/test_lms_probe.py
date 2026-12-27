import asyncio
import io

import app.lms.client as client_mod
from scripts import lms_probe
from tests.lms_helpers import TOKEN, FakeMoodle, fixture, make_config, no_sleep


def test_probe_prints_structure_and_never_token(monkeypatch):
    moodle = FakeMoodle({"core_course_get_contents": [
        {"id": 1, "name": "Minggu 1", "modules": [
            {"id": 3, "name": "Slide Rahasia", "modname": "resource", "contents": [{"filename": "a.pdf"}]}]}]})
    real = client_mod.MoodleClient

    def factory(config):
        return real(config, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)

    monkeypatch.setattr(lms_probe, "MoodleClient", factory)
    out = io.StringIO()
    assert asyncio.run(lms_probe.probe(make_config(), True, out)) == 0
    text = out.getvalue()
    assert TOKEN not in text
    assert "core_course_get_contents dipakai" in text
    assert "Kunci payload course" in text and "summary" in text
    assert "Pemrograman Web" not in text and "Slide Rahasia" not in text
    assert "<modul-1>" in text


def test_probe_reports_token_error(monkeypatch):
    moodle = FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")})
    real = client_mod.MoodleClient
    monkeypatch.setattr(lms_probe, "MoodleClient", lambda c: real(c, transport=moodle.transport(), sleep=no_sleep))
    out = io.StringIO()
    assert asyncio.run(lms_probe.probe(make_config(), False, out)) == 1
    assert TOKEN not in out.getvalue()


def test_probe_assign_prints_keys_and_types_only(monkeypatch):
    moodle = FakeMoodle({"mod_assign_get_assignments": fixture("assignments"),
                         "mod_assign_get_submission_status": fixture("submission_status")})
    real = client_mod.MoodleClient
    monkeypatch.setattr(lms_probe, "MoodleClient", lambda c: real(c, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0))
    out = io.StringIO()
    assert asyncio.run(lms_probe.probe(make_config(), True, out, assign_id=101)) == 0
    text = out.getvalue()
    assert "Bentuk assignment 101" in text and "intro: str" in text and "Bentuk submission_status" in text
    assert TOKEN not in text and "UAS Entrepreneur" not in text


def test_probe_assign_not_found(monkeypatch):
    moodle = FakeMoodle({"mod_assign_get_assignments": fixture("assignments")})
    real = client_mod.MoodleClient
    monkeypatch.setattr(lms_probe, "MoodleClient", lambda c: real(c, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0))
    out = io.StringIO()
    assert asyncio.run(lms_probe.probe(make_config(), True, out, assign_id=99999)) == 0
    assert "tidak ditemukan" in out.getvalue()
