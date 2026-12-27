"""Read-only LMS probe. Run it once against the real LMS to check assumptions.

    LMS_WS_TOKEN=... python -m scripts.lms_probe [--redact] [--assign <id>]

Prints the web-service functions the token may call, token expiry (if the site
reports it), the keys of the course payload (to see whether a schedule is
exposed), and the structure of one course's contents. Never prints the token.
With ``--redact`` course and module names are replaced by placeholders.
With ``--assign <id>`` it also prints only the keys and value types (never values) of that
assignment from ``mod_assign_get_assignments`` and of its ``mod_assign_get_submission_status``,
to check which fields (intro, introattachments, activity, ...) this LMS really returns.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from typing import Any

from app.config import ConfigError
from app.lms.client import ALLOWED_FUNCTIONS, LmsError, MoodleClient
from app.lms.config import LmsConfig
from app.lms.parse import parse_courses, parse_site_info


def _name(value: object, label: str, index: int, redact: bool) -> str:
    return f"<{label}-{index}>" if redact else str(value)


def _shape(value: Any, depth: int = 0) -> str:
    """Keys and types only, never values."""
    if isinstance(value, dict):
        if depth >= 3:
            return "dict"
        inner = ", ".join(f"{k}: {_shape(v, depth + 1)}" for k, v in sorted(value.items()))
        return "{" + inner + "}"
    if isinstance(value, list):
        return f"list[{len(value)}]" + (f" of {_shape(value[0], depth + 1)}" if value else "")
    return type(value).__name__


async def probe(
    config: LmsConfig, redact: bool, out: Any = sys.stdout, assign_id: int | None = None
) -> int:
    def say(text: str = "") -> None:
        print(text, file=out)

    client = MoodleClient(config)
    try:
        info = parse_site_info(await client.site_info())
        say(f"Base URL: {config.base_url}")
        say(f"User id ada: {info.user_id > 0}")
        if info.token_expiry_ts:
            expiry = datetime.fromtimestamp(info.token_expiry_ts, tz=timezone.utc)
            say(f"Token expiry (UTC): {expiry:%Y-%m-%d %H:%M}")
        else:
            say("Token expiry: tidak dilaporkan oleh situs")
        say(f"site_info.functions ({len(info.functions)}):")
        for fn in info.functions:
            mark = "dipakai" if fn in ALLOWED_FUNCTIONS else ""
            say(f"  {fn} {mark}".rstrip())
        missing = sorted(ALLOWED_FUNCTIONS - set(info.functions))
        say(f"Fungsi dipakai yang TIDAK tersedia untuk token ini: {missing or 'tidak ada'}")

        raw_courses = await client.users_courses(info.user_id)
        say(f"Jumlah course: {len(raw_courses)}")
        keys = sorted({k for c in raw_courses for k in c})
        say(f"Kunci payload course: {keys}")
        say(f"Ada summary: {any(c.get('summary') for c in raw_courses)}")
        say(f"Ada customfields: {any(c.get('customfields') for c in raw_courses)}")
        courses = parse_courses(raw_courses, int(datetime.now(timezone.utc).timestamp()))
        if courses:
            first = courses[0]
            say(f"Contoh course: {_name(first.fullname, 'course', 1, redact)}")
            sections = await client.course_contents(first.id)
            say(f"Struktur contents ({len(sections)} section):")
            for i, section in enumerate(sections[:5], 1):
                modules = [m for m in section.get("modules") or [] if isinstance(m, dict)]
                say(f"  section {i}: kunci={sorted(section)} modul={len(modules)}")
                for j, mod in enumerate(modules[:3], 1):
                    say(
                        f"    modul {j}: {mod.get('modname')} "
                        f"{_name(mod.get('name'), 'modul', j, redact)} "
                        f"kunci={sorted(mod)} file={len(mod.get('contents') or [])}"
                    )
        if assign_id is not None:
            found = [
                a
                for a in await client.assignments([c.id for c in courses])
                if a.get("id") == assign_id
            ]
            if not found:
                say(f"Assignment {assign_id}: tidak ditemukan di course yang terdaftar")
            else:
                say(f"Bentuk assignment {assign_id} (hanya kunci dan tipe): {_shape(found[0])}")
                status = await client.submission_status(assign_id)
                say(f"Bentuk submission_status (hanya kunci dan tipe): {_shape(status)}")
        return 0
    except LmsError as exc:
        say(f"Gagal: {exc}")
        return 1
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--redact", action="store_true", help="sembunyikan nama course/modul")
    parser.add_argument("--assign", type=int, default=None, help="id assignment: cetak bentuk JSON tanpa nilai")
    args = parser.parse_args(argv)
    try:
        config = LmsConfig.from_env(os.environ)
    except ConfigError as exc:
        print(f"Konfigurasi salah: {exc.variable} {exc.problem}", file=sys.stderr)
        return 2
    if not config.enabled:
        print("LMS_WS_TOKEN belum diisi.", file=sys.stderr)
        return 2
    return asyncio.run(probe(config, args.redact, assign_id=args.assign))


if __name__ == "__main__":
    raise SystemExit(main())
