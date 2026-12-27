"""Run tools/e2e_local.py (real gerbang-drive app behind the gateway) with the Drive repo's interpreter.

Skipped when the Drive repo or its interpreter is not available. Set DRIVE_MCP_SERVER_PATH to point at it
and DRIVE_MCP_PYTHON to use another interpreter that can import the Drive app.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

GATEWAY = Path(__file__).resolve().parent.parent
DRIVE = Path(os.environ.get("DRIVE_MCP_SERVER_PATH") or GATEWAY.parent / "gerbang-drive")
PYTHON = Path(os.environ.get("DRIVE_MCP_PYTHON") or DRIVE / ".venv" / "bin" / "python")


def test_gateway_in_front_of_the_real_drive_app() -> None:
    if not (DRIVE / "app" / "main.py").is_file():
        pytest.skip("gerbang-drive not found (set DRIVE_MCP_SERVER_PATH)")
    if not PYTHON.is_file():
        pytest.skip("no Drive interpreter with the mcp SDK (set DRIVE_MCP_PYTHON)")
    env = {**os.environ, "DRIVE_MCP_SERVER_PATH": str(DRIVE)}
    done = subprocess.run([str(PYTHON), str(GATEWAY / "tools" / "e2e_local.py")], cwd=DRIVE, env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    assert "E2E OK" in done.stdout
