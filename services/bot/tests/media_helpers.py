"""Builders for media tests: PDFs with embedded images and scripted vision providers."""
from __future__ import annotations

import io
import zlib
from types import SimpleNamespace
from typing import Any

from app.media.chain import ProviderFailed
from app.media.config import MediaSettings
from app.media.service import MediaWorker

READING = "DESKRIPSI: Slide arsitektur Hadoop.\nTEKS: HDFS NameNode\nNAMA: Slide Arsitektur Hadoop 2025-03-04 10.15"


def make_image_pdf(images: list[tuple[str, bytes]], *, pages: int | None = None) -> bytes:
    """One page per image. Each item is (extra dict entries, raw stream bytes)."""
    n = pages or len(images)
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{3 + 3 * i} 0 R" for i in range(n))
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    for i in range(n):
        base = 3 + 3 * i
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents {base + 1} 0 R "
            f"/Resources << /XObject << /Im0 {base + 2} 0 R >> >> >>".encode()
        )
        draw = b"q 100 0 0 100 0 0 cm /Im0 Do Q"
        objs.append(b"<< /Length %d >>\nstream\n" % len(draw) + draw + b"\nendstream")
        extra, body = images[i] if i < len(images) else images[-1]
        objs.append(
            f"<< /Type /XObject /Subtype /Image {extra} /Length {len(body)} >>\nstream\n".encode()
            + body + b"\nendstream"
        )
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % num + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


def jpeg_entry(width: int = 20, height: int = 20, size: int = 300) -> tuple[str, bytes]:
    body = b"\xff\xd8\xff\xe0" + b"j" * size
    return (f"/Width {width} /Height {height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode", body)


def flate_entry(width: int, height: int, *, channels: int = 3, png: bool = False) -> tuple[str, bytes]:
    row = width * channels
    raw = b"".join((b"\x00" if png else b"") + bytes([(i * 7) % 256]) * row for i in range(height))
    space = "/DeviceRGB" if channels == 3 else "/DeviceGray"
    parms = (
        f" /DecodeParms << /Predictor 15 /Colors {channels} /Columns {width} /BitsPerComponent 8 >>"
        if png else ""
    )
    head = f"/Width {width} /Height {height} /ColorSpace {space} /BitsPerComponent 8 /Filter /FlateDecode{parms}"
    return head, zlib.compress(raw)


class ScriptedProvider:
    """Fake vision provider: pops scripted replies (str) or raises ProviderFailed."""

    def __init__(self, *replies: Any, configured: bool = True) -> None:
        self.replies = list(replies)
        self.configured = configured
        self.calls: list[dict[str, Any]] = []

    async def read(self, image: bytes, *, mime: str, caption: str | None, system: str) -> str:
        self.calls.append({"size": len(image), "mime": mime, "caption": caption, "system": system})
        reply = self.replies.pop(0) if self.replies else READING
        if isinstance(reply, Exception):
            raise reply
        return reply


def fail(status: int | None = 500) -> ProviderFailed:
    return ProviderFailed(status)


def make_worker(groq: Any = None, openrouter: Any = None, **media: Any) -> MediaWorker:
    settings = SimpleNamespace(media=MediaSettings(**media))
    vision = {"groq": groq or ScriptedProvider(), "openrouter": openrouter or ScriptedProvider()}
    return MediaWorker(settings, vision)
