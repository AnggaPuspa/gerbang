"""Drive configuration built from ``Settings``."""
from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings

_MB = 1024 * 1024


@dataclass(frozen=True)
class DriveConfig:
    root: str = ""
    send_max_bytes: int = 45 * _MB
    scan_max: int = 20_000
    ondemand_max_bytes: int = 45 * _MB
    routine_max_downloads: int = 3

    @property
    def enabled(self) -> bool:
        """True when ``DRIVE_ROOT_DIR`` is set."""
        return bool(self.root)

    @classmethod
    def from_settings(cls, settings: Settings) -> "DriveConfig":
        return cls(
            root=settings.drive_root_dir,
            send_max_bytes=settings.drive_send_max_mb * _MB,
            scan_max=settings.drive_scan_max_entries,
            ondemand_max_bytes=settings.lms_ondemand_max_mb * _MB,
            routine_max_downloads=settings.agent_routine_max_downloads,
        )
