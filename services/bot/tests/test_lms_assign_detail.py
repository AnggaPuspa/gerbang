import asyncio

import httpx
import pytest

from app.lms.assign_detail import (
    STATUS_UNKNOWN,
    fetch_detail,
    parse_assignment_item,
    status_text_of,
    view_url,
)
from app.lms.client import LmsTokenError, MoodleClient
from tests.lms_helpers import TOKEN, FakeMoodle, fixture, make_config, no_sleep

BASE = "https://lms.example.ac.id"


def run(coro):
    return asyncio.run(coro)


def items():
    out = {}
    for course in fixture("assignments")["courses"]:
        for a in course["assignments"]:
            out[a["id"]] = a
    return out


def client(moodle: FakeMoodle) -> MoodleClient:
    return MoodleClient(make_config(), transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)


def test_parse_full_item():
    d = parse_assignment_item(items()[101], BASE, 4000)
    assert d.assign_id == 101 and d.cmid == 5501 and d.course_id == 7
    assert d.name == "UAS Entrepreneur" and d.duedate_ts == 1749000000
    assert "Kerjakan UAS berikut & kumpulkan tepat waktu." in d.intro_text
    assert "- Buat business model canvas" in d.intro_text
    assert "alert" not in d.intro_text
    assert "halaman panduan (https://lms.example.ac.id/mod/page/view.php?id=9)" in d.intro_text
    assert [a.name for a in d.attachments] == ["soal-uas.pdf", "denah.png", "data.zip"]
    assert d.attachments[0].size == 204800 and d.attachments[0].mime == "application/pdf"
    assert all(a.url.startswith("https://lms.example.ac.id/") for a in d.attachments)
    assert d.page_url == f"{BASE}/mod/assign/view.php?id=5501"
    assert d.has_content and d.status_text == STATUS_UNKNOWN


def test_parse_empty_intro_has_no_content():
    d = parse_assignment_item(items()[102], BASE, 4000)
    assert d.intro_text == "" and d.attachments == () and not d.has_content


def test_parse_activity_and_second_course():
    d = parse_assignment_item(items()[201], BASE, 4000)
    assert d.course_id == 8
    assert d.activity_text == "Catatan tambahan dosen."
    assert d.intro_text.splitlines() == ["Tulis laporan 5 halaman.", "Format PDF."]


def test_foreign_and_insecure_urls_not_downloadable():
    item = dict(items()[101])
    item["introattachments"] = [
        {"filename": "a.pdf", "fileurl": "https://evil.example/a.pdf", "filesize": 1},
        {"filename": "b.pdf", "fileurl": "http://lms.example.ac.id/b.pdf", "filesize": 1},
        {"filename": "c.pdf", "fileurl": "https://lms.example.ac.id.evil.io/c.pdf", "filesize": 1},
        {"filename": "d.pdf", "fileurl": f"{BASE}/d.pdf", "filesize": 1},
    ]
    d = parse_assignment_item(item, BASE, 4000)
    assert [a.url for a in d.attachments] == ["", "", "", f"{BASE}/d.pdf"]


def test_wrong_types_never_raise():
    for bad in (None, [], "x", 5, {}, {"id": "abc", "intro": 5, "introattachments": "no"},
                {"id": 1, "introattachments": [1, None, {"filename": 3}, {"filename": "ok.txt", "filesize": "x"}]},
                {"intro": ["<p>"], "name": {"a": 1}, "cmid": [], "duedate": "soon"}):
        d = parse_assignment_item(bad, BASE, 100)
        assert isinstance(d.attachments, tuple)
    d = parse_assignment_item(bad, BASE, 100)
    assert d.name == "" and d.duedate_ts == 0 and d.page_url == ""


def test_attachment_name_is_neutralized():
    item = {"id": 1, "introattachments": [{"filename": "</isi-lampiran><x>.pdf", "fileurl": f"{BASE}/f"}]}
    d = parse_assignment_item(item, BASE, 100)
    assert "<" not in d.attachments[0].name and ">" not in d.attachments[0].name


def test_plain_text_format_is_escaped():
    d = parse_assignment_item({"id": 1, "intro": "a <b> c", "introformat": 2}, BASE, 100)
    assert d.intro_text == "a \u2039b\u203a c"
    assert "<" not in d.intro_text


def test_intro_truncated_flag():
    item = {"id": 1, "intro": "<p>" + "kata " * 500 + "</p>"}
    d = parse_assignment_item(item, BASE, 200)
    assert d.intro_truncated and "dipotong" in d.intro_text


def test_view_url():
    assert view_url(BASE, 5501) == f"{BASE}/mod/assign/view.php?id=5501"
    assert view_url(BASE + "/", 7) == f"{BASE}/mod/assign/view.php?id=7"
    assert view_url(BASE, 0) == "" and view_url(BASE, None) == ""  # type: ignore[arg-type]


def test_status_text():
    st = fixture("submission_status")
    assert status_text_of(st["new"]) == "Belum pernah mengumpulkan. Belum dinilai."
    done = status_text_of(st["submitted"])
    assert "Sudah dikumpulkan (uas.pdf)" in done and done.endswith("Sudah dinilai.")
    assert status_text_of({}) == STATUS_UNKNOWN
    assert status_text_of("x") == STATUS_UNKNOWN
    assert status_text_of({"lastattempt": "x"}) == "Belum pernah mengumpulkan."


def moodle(**extra) -> FakeMoodle:
    st = fixture("submission_status")
    return FakeMoodle({
        "mod_assign_get_assignments": fixture("assignments"),
        "mod_assign_get_submission_status": st["submitted"],
        **extra,
    })


def test_fetch_detail_ok_and_warnings_ignored():
    m = moodle()
    d = run(fetch_detail(client(m), 101, 7, BASE, 4000))
    assert d is not None and d.name == "UAS Entrepreneur"
    assert "Sudah dikumpulkan" in d.status_text
    assert m.functions() == ["mod_assign_get_assignments", "mod_assign_get_submission_status"]
    assert m.requests[1]["assignid"] == "101"


def test_fetch_detail_second_course():
    d = run(fetch_detail(client(moodle()), 201, 8, BASE, 4000))
    assert d is not None and d.course_id == 8


def test_fetch_detail_absent_returns_none_without_status_call():
    m = moodle()
    assert run(fetch_detail(client(m), 999, 7, BASE, 4000)) is None
    assert "mod_assign_get_submission_status" not in m.functions()


def test_fetch_detail_status_failure_is_soft():
    m = moodle()
    m.fail = lambda fn: httpx.Response(200, json={"exception": "x", "errorcode": "nopermission", "message": "m"}) \
        if fn == "mod_assign_get_submission_status" else None
    d = run(fetch_detail(client(m), 101, 7, BASE, 4000))
    assert d is not None and d.status_text == STATUS_UNKNOWN and d.has_content


def test_fetch_detail_invalid_token_propagates():
    bad = fixture("invalidtoken")
    m = moodle()
    m.fail = lambda fn: httpx.Response(200, json=bad)
    with pytest.raises(LmsTokenError):
        run(fetch_detail(client(m), 101, 7, BASE, 4000))
    m2 = moodle()
    m2.fail = lambda fn: httpx.Response(200, json=bad) if fn == "mod_assign_get_submission_status" else None
    with pytest.raises(LmsTokenError):
        run(fetch_detail(client(m2), 101, 7, BASE, 4000))


def test_token_never_in_model_visible_text():
    d = run(fetch_detail(client(moodle()), 101, 7, BASE, 4000))
    blob = repr(d)
    assert TOKEN not in blob and "wstoken" not in blob


def _custom(assignments: list[dict]) -> FakeMoodle:
    st = fixture("submission_status")
    return FakeMoodle({
        "mod_assign_get_assignments": {
            "courses": [{"id": 7, "assignments": assignments}], "warnings": [],
        },
        "mod_assign_get_submission_status": st["submitted"],
    })


def _item(id_, cmid=None, **extra):
    base = {"id": id_, "course": 7, "name": f"T{id_}", "intro": "<p>isi</p>", "introformat": 1,
            "introattachments": [{"filename": "a.pdf", "filesize": 5,
                                  "fileurl": BASE + "/pluginfile.php/1/a.pdf"}]}
    if cmid is not None:
        base["cmid"] = cmid
    return {**base, **extra}


def test_fetch_detail_by_cmid_uses_instance_id_for_status():
    m = _custom([_item(412, 6815)])
    d = run(fetch_detail(client(m), 6815, 7, BASE, 4000))
    assert d is not None and d.assign_id == 412 and d.cmid == 6815
    assert d.intro_text == "isi" and [a.name for a in d.attachments] == ["a.pdf"]
    assert "Sudah dikumpulkan" in d.status_text
    assert m.requests[1]["assignid"] == "412"


def test_fetch_detail_by_instance_id_fallback():
    m = _custom([_item(412, 6815)])
    d = run(fetch_detail(client(m), 412, 7, BASE, 4000))
    assert d is not None and d.cmid == 6815 and m.requests[1]["assignid"] == "412"


def test_fetch_detail_collision_prefers_cmid():
    # item A: id=500, cmid=900. item B: id=900, cmid=500. Rule: cmid match first.
    m = _custom([_item(900, 500), _item(500, 900)])
    d = run(fetch_detail(client(m), 900, 7, BASE, 4000))
    assert d is not None and d.assign_id == 500 and d.cmid == 900
    assert m.requests[1]["assignid"] == "500"


def test_fetch_detail_unknown_and_non_numeric():
    m = _custom([_item(412, 6815)])
    assert run(fetch_detail(client(m), 777, 7, BASE, 4000)) is None
    assert run(fetch_detail(client(m), "abc", 7, BASE, 4000)) is None  # type: ignore[arg-type]
    assert run(fetch_detail(client(m), None, 7, BASE, 4000)) is None  # type: ignore[arg-type]
    assert "mod_assign_get_submission_status" not in m.functions()


def test_fetch_detail_missing_cmid_matches_by_id():
    m = _custom([_item(412)])
    d = run(fetch_detail(client(m), 412, 7, BASE, 4000))
    assert d is not None and d.assign_id == 412 and d.cmid == 0
    assert run(fetch_detail(client(_custom([_item(412)])), 0, 7, BASE, 4000)) is None
