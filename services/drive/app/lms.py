"""Read-only view of the LMS snapshot written by gerbang-bot.

The bot writes ``courses/_lms/snapshot.json`` (schema_version 1) after each
successful LMS sync. The file has no timestamp: freshness is judged by its mtime,
which the bot refreshes on every sync. This module only reads the file, through
the same safe :class:`app.paths.Drive` layer as every other tool, and turns every
problem (missing, stale, corrupt, unsupported version) into a plain message
instead of an exception.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.config import COURSES_BANK
from app.paths import Drive, DrivePathError, iso_time
from app.tz import LOCAL_TZ

SNAPSHOT_PATH = f"{COURSES_BANK}/_lms/snapshot.json"
SUPPORTED_SCHEMA_VERSION = 1
STALE_AFTER_SECONDS = 3 * 3600  # bot syncs every 60 minutes by default
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
DAY_NAMES = ("senin", "selasa", "rabu", "kamis", "jumat", "sabtu", "minggu")

MSG_MISSING = (
    "Data LMS belum tersedia: snapshot.json belum ada. Pastikan bot sudah menyalakan "
    "integrasi LMS dan sudah sync minimal sekali."
)
MSG_CORRUPT = "Data LMS tidak bisa dibaca: snapshot.json rusak atau bukan JSON yang valid."
MSG_UNREADABLE = "Data LMS tidak bisa dibaca: snapshot.json tidak bisa diakses."


def _msg_version(version: Any) -> str:
    return (
        f"Versi snapshot LMS tidak didukung (schema_version={version!r}, "
        f"server ini mendukung {SUPPORTED_SCHEMA_VERSION}). Perbarui gerbang-drive."
    )


def _msg_stale(age_seconds: float) -> str:
    return (
        f"Peringatan: snapshot LMS sudah {int(age_seconds // 3600)} jam tidak diperbarui, "
        "data mungkin sudah usang. Cek status sync bot dengan /lms."
    )


@dataclass(slots=True)
class SnapshotResult:
    """Outcome of reading the snapshot. ``data`` is set only when it is usable."""

    state: str  # ok | stale | missing | corrupt | unsupported | unreadable
    data: dict[str, Any] | None = None
    message: str = ""
    mtime: float | None = None
    age_seconds: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.data is not None

    def envelope(self) -> dict[str, Any]:
        """Common keys for every tool answer."""
        out: dict[str, Any] = {"status": self.state, "stale": self.state == "stale"}
        if self.message:
            out["message"] = self.message
        if self.mtime is not None:
            out["snapshot_updated"] = iso_time(self.mtime)
        return out


def _list_of_dicts(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def load_snapshot(drive: Drive, now: float, stale_after: float = STALE_AFTER_SECONDS) -> SnapshotResult:
    try:
        _, real = drive.resolve(SNAPSHOT_PATH)
        if not real.is_file():
            return SnapshotResult("missing", message=MSG_MISSING)
        st = real.stat()
        if st.st_size > MAX_SNAPSHOT_BYTES:
            return SnapshotResult("corrupt", message=MSG_CORRUPT)
        raw = real.read_bytes()
    except (DrivePathError, FileNotFoundError):
        return SnapshotResult("missing", message=MSG_MISSING)
    except OSError:
        return SnapshotResult("unreadable", message=MSG_UNREADABLE)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return SnapshotResult("corrupt", message=MSG_CORRUPT, mtime=st.st_mtime)
    if not isinstance(data, dict):
        return SnapshotResult("corrupt", message=MSG_CORRUPT, mtime=st.st_mtime)
    version = data.get("schema_version")
    if isinstance(version, bool) or version != SUPPORTED_SCHEMA_VERSION:
        return SnapshotResult("unsupported", message=_msg_version(version), mtime=st.st_mtime)
    age = max(0.0, now - st.st_mtime)
    if age > stale_after:
        return SnapshotResult("stale", data, _msg_stale(age), st.st_mtime, age)
    return SnapshotResult("ok", data, "", st.st_mtime, age)


# -- helpers --------------------------------------------------------------------------


def fold(text: str) -> str:
    """Case- and accent-insensitive form for matching."""
    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def parse_day(hari: str, now: float) -> tuple[list[int], str]:
    """Days (0=Monday) selected by ``hari`` and a label. Raises ValueError on bad input."""
    key = fold(hari).strip().replace("'", "")
    today = datetime.fromtimestamp(now, LOCAL_TZ).weekday()
    if key in ("", "minggu", "minggu ini", "pekan", "pekan ini", "seminggu", "week"):
        return list(range(7)), "minggu ini"
    if key in ("hari ini", "today", "sekarang"):
        return [today], "hari ini"
    if key in ("besok", "tomorrow"):
        return [(today + 1) % 7], "besok"
    if key in ("hari minggu", "ahad"):
        return [6], "minggu (hari)"
    if key in DAY_NAMES:
        return [DAY_NAMES.index(key)], key
    raise ValueError(
        "hari tidak dikenali. Gunakan: hari ini, besok, minggu ini, atau nama hari (senin..minggu)."
    )


def schedule_for(data: dict[str, Any], days: list[int]) -> list[dict[str, Any]]:
    rows = []
    for e in _list_of_dicts(data.get("schedule")):
        day = e.get("day")
        if isinstance(day, int) and not isinstance(day, bool) and day in days:
            rows.append(
                {
                    "day": day,
                    "day_name": DAY_NAMES[day],
                    "start": str(e.get("start", "")),
                    "end": str(e.get("end", "")),
                    "course": str(e.get("course", "")),
                    "room": str(e.get("room", "")),
                }
            )
    rows.sort(key=lambda r: (r["day"], r["start"], r["course"].casefold()))
    return rows


def assignments_for(data: dict[str, Any], now: float, only_pending: bool) -> list[dict[str, Any]]:
    rows = []
    for a in _list_of_dicts(data.get("assignments")):
        ts = a.get("deadline_ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        overdue = ts < now
        if only_pending and overdue:
            continue
        rows.append(
            {
                "name": str(a.get("name", "")),
                "course": str(a.get("course", "")),
                "deadline": str(a.get("deadline", "")),
                "deadline_ts": int(ts),
                "overdue": overdue,
                "hours_left": None if overdue else round((ts - now) / 3600, 1),
                "url": str(a.get("url", "")),
            }
        )
    rows.sort(key=lambda r: (r["deadline_ts"], r["course"].casefold(), r["name"].casefold()))
    return rows


def search_materials(data: dict[str, Any], query: str, limit: int) -> tuple[list[dict[str, Any]], bool]:
    """Materials where every query word appears in name, file, course or section."""
    words = fold(query).split()
    hits: list[dict[str, Any]] = []
    truncated = False
    for m in _list_of_dicts(data.get("materials")):
        hay = fold(" ".join(str(m.get(k, "")) for k in ("name", "file_name", "course", "section")))
        if all(w in hay for w in words):
            if len(hits) >= limit:
                truncated = True
                break
            hits.append(
                {
                    "course": str(m.get("course", "")),
                    "section": str(m.get("section", "")),
                    "name": str(m.get("name", "")),
                    "type": str(m.get("type", "")),
                    "file_name": str(m.get("file_name", "")),
                    "mimetype": str(m.get("mimetype", "")),
                    "size": m.get("size", 0) if isinstance(m.get("size"), int) else 0,
                }
            )
    return hits, truncated


def counts(data: dict[str, Any]) -> dict[str, int]:
    return {
        key: len(_list_of_dicts(data.get(key)))
        for key in ("courses", "schedule", "assignments", "materials")
    }


def now_ts() -> float:
    return datetime.now(LOCAL_TZ).timestamp()


__all__ = [
    "SNAPSHOT_PATH",
    "SnapshotResult",
    "load_snapshot",
    "parse_day",
    "schedule_for",
    "assignments_for",
    "search_materials",
    "counts",
    "now_ts",
]
