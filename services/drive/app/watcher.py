"""watchdog integration: turns filesystem events into queue updates.

The watcher only speeds things up. The periodic scan in the worker catches
anything it misses (inotify limits, events lost during a restart, and so on).
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler

from app.paths import is_visible_rel

if TYPE_CHECKING:
    from app.ingest import IngestService

log = logging.getLogger("bridge.watcher")

IGNORED_EVENTS = frozenset({"opened", "closed_no_write"})


class DriveEventHandler(FileSystemEventHandler):
    def __init__(self, service: IngestService) -> None:
        super().__init__()
        self.service = service
        self.root = str(service.drive.root)

    def _rel(self, raw: Any) -> str | None:
        if not raw:
            return None
        path = os.fsdecode(raw)
        rel = os.path.relpath(path, self.root)
        if rel == "." or rel.startswith(".." + os.sep) or rel == ".." or os.path.isabs(rel):
            return None
        rel = rel.replace(os.sep, "/")
        return rel if is_visible_rel(rel) else None

    def dispatch(self, event: FileSystemEvent) -> None:
        try:
            self._handle(event)
        except Exception:  # noqa: BLE001 - never kill the observer thread
            log.exception("Failed to handle filesystem event %r", event)

    def _handle(self, event: FileSystemEvent) -> None:
        kind = event.event_type
        if kind in IGNORED_EVENTS:
            return
        src = self._rel(event.src_path)
        if kind == "deleted":
            if src is not None:
                self.service.handle_removed(src)
            return
        if kind == "moved":
            if src is not None:
                self.service.handle_removed(src)
            dest = self._rel(getattr(event, "dest_path", ""))
            if dest is not None:
                self.service.handle_changed(dest, event.is_directory)
            return
        if src is None or (event.is_directory and kind == "modified"):
            return
        self.service.handle_changed(src, event.is_directory)


def start_watcher(service: IngestService) -> Any:
    """Start a recursive observer on the drive root. Returns None if it cannot start."""
    from watchdog.observers import Observer

    try:
        observer = Observer()
        observer.daemon = True
        observer.schedule(DriveEventHandler(service), str(service.drive.root), recursive=True)
        observer.start()
    except Exception as exc:  # noqa: BLE001 - e.g. inotify watch limit reached
        log.warning("File watcher unavailable (%s); relying on the periodic scan", exc)
        return None
    return observer
