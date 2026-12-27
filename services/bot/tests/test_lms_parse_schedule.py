import json

from app.lms.models import Course
from app.lms.parse import normalize, parse_action_events, parse_courses, parse_site_info, strip_html
from app.lms.schedule_source import (
    ChainScheduleSource,
    FileScheduleSource,
    PayloadScheduleSource,
    parse_schedule_text,
)
from tests.lms_helpers import fixture

NOW = 1_740_000_000


def test_site_info():
    info = parse_site_info(fixture("site_info"))
    assert info.user_id == 77 and info.token_expiry_ts == 1900000000
    assert "core_course_get_contents" in info.functions


def test_courses_filter_hidden_and_ended():
    courses = parse_courses(fixture("courses"), NOW)
    assert [c.id for c in courses] == [11, 12]
    assert courses[1].customfields == (("Jadwal", "Rabu 10.00-11.40 Online"),)


def test_events_filter_and_names():
    items = parse_action_events(fixture("action_events")["events"])
    assert [a.id for a in items] == ["assign:5", "assign:6"]
    assert items[0].name == "Tugas 1 API"
    assert items[0].course_name == "Pemrograman Web"
    assert items[0].deadline_ts == 1750000000


def test_events_empty_and_garbage():
    assert parse_action_events([]) == []
    assert parse_action_events([{"id": 1, "timesort": 0}, {"name": "x", "timesort": 5}]) == []


def test_strip_html_and_normalize():
    assert strip_html("<p>A&nbsp;b</p><p>C</p>") == "A b\nC"
    assert normalize("  Pémrograman  WEB ") == "pemrograman web"


def test_payload_schedule_summary_and_customfield():
    courses = parse_courses(fixture("courses"), NOW)
    entries = PayloadScheduleSource().entries(courses)
    got = [(e.course_id, e.day, e.start, e.end, e.room) for e in entries]
    assert got == [
        (11, 0, "08:00", "09:40", "Ruang A2.1"),
        (12, 2, "10:00", "11:40", "Online"),
        (11, 3, "13:00", "14:40", "Laboratorium Komputer 2"),
    ]


def test_schedule_text_ignores_lines_without_day_or_time():
    c = Course(1, "X", "X")
    assert parse_schedule_text("Selasa saja\n08.00 saja\nDosen: Budi", c) == []
    assert parse_schedule_text("Jumat 7.30", c)[0].start == "07:30"


def test_file_source_yaml_and_json(tmp_path):
    courses = parse_courses(fixture("courses"), NOW)
    y = tmp_path / "jadwal.yml"
    y.write_text(
        "- matkul: basis data\n  hari: Selasa\n  mulai: '09:00'\n  selesai: '10:40'\n  ruang: Lab 1\n"
        "- matkul: tidak ada\n  hari: senin\n  mulai: '08:00'\n"
        "- matkul: basis data\n  hari: bukanhari\n  mulai: '08:00'\n"
    )
    e = FileScheduleSource(str(y)).entries(courses)
    assert [(x.course_id, x.day, x.start, x.end, x.room) for x in e] == [(12, 1, "09:00", "10:40", "Lab 1")]
    j = tmp_path / "jadwal.json"
    j.write_text(json.dumps({"jadwal": [{"matkul": "Pemrograman", "hari": "kamis", "mulai": "13.00"}]}))
    assert FileScheduleSource(str(j)).entries(courses)[0].course_id == 11


def test_file_source_missing_corrupt_oversize(tmp_path):
    courses = parse_courses(fixture("courses"), NOW)
    assert FileScheduleSource("").entries(courses) == []
    assert FileScheduleSource(str(tmp_path / "nope.yml")).entries(courses) == []
    bad = tmp_path / "bad.yml"
    bad.write_text("a: [unclosed")
    assert FileScheduleSource(str(bad)).entries(courses) == []
    big = tmp_path / "big.yml"
    big.write_text("#" * 300_000)
    assert FileScheduleSource(str(big)).entries(courses) == []


def test_chain_prefers_payload_then_file(tmp_path):
    courses = parse_courses(fixture("courses"), NOW)
    f = tmp_path / "j.yml"
    f.write_text("- matkul: basis\n  hari: senin\n  mulai: '07:00'\n")
    chain = ChainScheduleSource(PayloadScheduleSource(), FileScheduleSource(str(f)))
    assert len(chain.entries(courses)) == 3
    only_empty = [Course(12, "BD", "Basis Data")]
    assert chain.entries(only_empty)[0].start == "07:00"
