"""One-time creation of the two migrated routines (Requirements 17.5, 19.17-19.22).

`STUDY_REFRESHER_*` and `MORNING_BRIEF_*` only matter at the first start. After the
`routine_seed_*_done` flag exists they are ignored, and a deleted seed is never recreated.
"""
from __future__ import annotations

import logging
import os
from datetime import time
from typing import Any, Mapping

from app.clock import Clock
from app.config import TIMEZONE
from app.routines.model import BankScope, ScheduleSpec
from app.routines.repo import RoutineRepo

logger = logging.getLogger(__name__)

SEED_REFRESHER_FLAG = "routine_seed_refresher_done"
SEED_BRIEF_FLAG = "routine_seed_brief_done"
SEED_LMS_FLAG = "routine_seed_lms_done"
LMS_DIGEST_TIME = "07:30"

_REFRESHER_ENV = ("STUDY_REFRESHER_ENABLED", "STUDY_REFRESHER_TIME")
_BRIEF_ENV = ("MORNING_BRIEF_ENABLED", "MORNING_BRIEF_TIME")
_WORKDAYS = frozenset({0, 1, 2, 3, 4})


def _spec(hhmm: str) -> ScheduleSpec:
    hour, minute = hhmm.split(":")
    return ScheduleSpec(
        kind="weekly",
        tz=TIMEZONE,
        time=time(int(hour), int(minute)),
        weekdays=_WORKDAYS,
    )


def seed_default_routines(
    repo: RoutineRepo,
    settings: Any,
    clock: Clock,
    env: Mapping[str, str] | None = None,
) -> None:
    """Create `Refresher pagi` and `Brief pagi` once, each with its done flag, atomically."""
    environ = os.environ if env is None else env
    seeds = (
        (
            SEED_REFRESHER_FLAG,
            "Refresher pagi",
            "study",
            settings.study_refresher_time,
            settings.study_refresher_enabled,
            _REFRESHER_ENV,
        ),
        (
            SEED_BRIEF_FLAG,
            "Brief pagi",
            "brief",
            settings.morning_brief_time,
            settings.morning_brief_enabled,
            _BRIEF_ENV,
        ),
    )
    lms = getattr(settings, "lms", None)
    if lms is not None and getattr(lms, "enabled", False):
        # Created paused: the user turns it on from /routine when they want it.
        seeds = (*seeds, (SEED_LMS_FLAG, "Digest LMS", "lms", LMS_DIGEST_TIME, False, ()))
    for flag, name, kind, hhmm, enabled, env_names in seeds:
        created = False
        with repo.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM bot_setting WHERE key = ?", (flag,)
            ).fetchone()
            if row is None:
                repo.create_routine(
                    name,
                    kind,
                    _spec(hhmm),
                    "",
                    BankScope("none"),
                    clock.now(),
                    status="active" if enabled else "paused",
                    conn=conn,
                )
                conn.execute(
                    "INSERT OR REPLACE INTO bot_setting (key, value) VALUES (?, ?)",
                    (flag, "1"),
                )
                created = True
        if not created:
            for var in env_names:
                if var in environ:
                    logger.info(
                        "%s is ignored; /routine manages the schedule of %s", var, name
                    )
