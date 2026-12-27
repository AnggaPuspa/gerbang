from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_image_carries_static_assets_and_runs_as_1000() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    ignored = {line.strip().rstrip("/") for line in (ROOT / ".dockerignore").read_text().splitlines()}
    assert "COPY gateway ./gateway" in dockerfile
    assert (ROOT / "gateway" / "static" / "css" / "app.css").is_file()
    assert not {"gateway", "gateway/static", "static", "*.woff2", "*.css", "*.svg", "*.png"} & ignored
    assert "USER 1000:1000" in dockerfile
    assert dockerfile.index("COPY gateway") < dockerfile.index("USER 1000:1000")
