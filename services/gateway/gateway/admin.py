"""Admin CLI: python -m gateway.admin {revoke-all [--delete-clients] | purge}."""
from __future__ import annotations

import argparse
import os
import time
from collections.abc import Sequence
from pathlib import Path

from gateway.db import Database
from gateway.oauth.store import revoke_all


def db_path(state_dir: str | None = None) -> Path:
    return Path(state_dir or os.environ.get("STATE_DIR", "/state")) / "gateway.db"


def main(argv: Sequence[str] | None = None, state_dir: str | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gateway.admin")
    sub = parser.add_subparsers(dest="command", required=True)
    revoke = sub.add_parser("revoke-all", help="revoke every token and session")
    revoke.add_argument("--delete-clients", action="store_true", help="also delete registered clients")
    sub.add_parser("purge", help="delete expired rows")
    args = parser.parse_args(argv)
    db = Database(db_path(state_dir))
    try:
        if args.command == "revoke-all":
            result = revoke_all(db, args.delete_clients)
        else:
            result = db.purge(time.time(), int(os.environ.get("DCR_CLIENT_EXPIRY_DAYS", "30")))
    finally:
        db.close()
    for name, count in result.items():
        print(f"{name}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
