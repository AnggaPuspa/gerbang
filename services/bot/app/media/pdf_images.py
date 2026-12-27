"""Embedded page images of a scanned PDF, without Pillow.

Only two cheap cases are supported: raw JPEG (DCTDecode) and 8-bit gray/RGB
FlateDecode wrapped into a PNG with zlib and struct. Every size limit is checked
BEFORE decoding or decompressing. Nothing here logs content; failures return [].
"""
from __future__ import annotations

import io
import logging
import struct
import zlib
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

MAX_DECODED_BYTES = 16 * 1024 * 1024
MAX_JPEG_PIXELS = 50_000_000
MAX_TRIES_PER_PAGE = 3
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_COLOR_TYPE = {"/DeviceGray": (1, 0), "/DeviceRGB": (3, 2)}  # channels, PNG colour type


@dataclass(frozen=True)
class PageImage:
    data: bytes
    mime: str
    page: int = 1
    total: int = 1


def _chunk(kind: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(kind + body) & 0xFFFFFFFF
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)


def _png(width: int, height: int, color_type: int, idat: bytes) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return _PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _resolve(value: Any) -> Any:
    getter = getattr(value, "get_object", None)
    return getter() if getter is not None else value


def _int(obj: Any, key: str) -> int:
    value = _resolve(obj.get(key))
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _filter_name(obj: Any) -> str:
    value = _resolve(obj.get("/Filter"))
    if isinstance(value, list):
        if len(value) != 1:
            return ""
        value = _resolve(value[0])
    return str(value) if value is not None else ""


def _raw(obj: Any) -> bytes:
    data = getattr(obj, "_data", None)
    return data if isinstance(data, bytes) else b""


def _jpeg(obj: Any, max_bytes: int) -> bytes | None:
    raw = _raw(obj)
    if not raw or len(raw) > max_bytes or not raw.startswith(b"\xff\xd8"):
        return None
    return raw


def _predictor(obj: Any) -> tuple[int, int, int] | None:
    """(predictor, colors, columns) from /DecodeParms, None when it is too complex."""
    parms = _resolve(obj.get("/DecodeParms"))
    if isinstance(parms, list) and len(parms) == 1:
        parms = _resolve(parms[0])
    if parms is None:
        return 1, 0, 0
    if not hasattr(parms, "get"):
        return None
    return _int(parms, "/Predictor") or 1, _int(parms, "/Colors") or 1, _int(parms, "/Columns") or 1


def _flate_png(obj: Any, width: int, height: int, max_bytes: int) -> bytes | None:
    raw = _raw(obj)
    space = str(_resolve(obj.get("/ColorSpace")))
    if not raw or len(raw) > max_bytes or space not in _COLOR_TYPE:
        return None
    if _int(obj, "/BitsPerComponent") != 8 or obj.get("/Decode") is not None:
        return None
    channels, color_type = _COLOR_TYPE[space]
    row = width * channels
    parms = _predictor(obj)
    if parms is None:
        return None
    predictor, colors, columns = parms
    png_rows = predictor >= 10
    if predictor != 1 and not (png_rows and colors == channels and columns == width):
        return None
    expected = height * (row + (1 if png_rows else 0))
    if expected > MAX_DECODED_BYTES:
        return None
    body = zlib.decompressobj().decompress(raw, expected + 1)
    if len(body) != expected:
        return None
    idat = raw if png_rows else zlib.compress(
        b"".join(b"\x00" + body[i * row:(i + 1) * row] for i in range(height)), 6
    )
    out = _png(width, height, color_type, idat)
    return out if len(out) <= max_bytes else None


def _decode(obj: Any, width: int, height: int, max_bytes: int) -> PageImage | None:
    name = _filter_name(obj)
    if name == "/DCTDecode" and width * height <= MAX_JPEG_PIXELS:
        data = _jpeg(obj, max_bytes)
        return PageImage(data, "image/jpeg") if data else None
    if name == "/FlateDecode":
        data = _flate_png(obj, width, height, max_bytes)
        return PageImage(data, "image/png") if data else None
    return None


def _candidates(page: Any) -> list[tuple[int, Any, int, int]]:
    resources = _resolve(page.get("/Resources"))
    xobjects = _resolve(resources.get("/XObject")) if resources is not None else None
    found = []
    for key in list(xobjects or {}):
        obj = _resolve(xobjects[key])
        if str(_resolve(obj.get("/Subtype"))) != "/Image" or _resolve(obj.get("/ImageMask")):
            continue
        width, height = _int(obj, "/Width"), _int(obj, "/Height")
        if width > 0 and height > 0:
            found.append((width * height, obj, width, height))
    return sorted(found, key=lambda c: c[0], reverse=True)


def _page_image(page: Any, max_bytes: int) -> PageImage | None:
    for _area, obj, width, height in _candidates(page)[:MAX_TRIES_PER_PAGE]:
        try:
            image = _decode(obj, width, height, max_bytes)
        except Exception as exc:  # noqa: BLE001 - a bad image never stops the scan
            log.info("pdf image skipped: %s", type(exc).__name__)
            continue
        if image is not None:
            return image
    return None


def inspect_pdf(
    data: bytes, *, max_pages: int, max_image_bytes: int
) -> tuple[bool, list[PageImage]]:
    """(readable, images). ``readable`` is False for encrypted or corrupt files."""
    try:
        from pypdf import PdfReader  # lazy: only needed for PDFs

        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            return False, []
        total = len(reader.pages)
        images: list[PageImage] = []
        for index in range(min(max_pages, total)):
            try:
                found = _page_image(reader.pages[index], max_image_bytes)
            except Exception as exc:  # noqa: BLE001
                log.info("pdf page skipped: %s", type(exc).__name__)
                continue
            if found is not None:
                images.append(PageImage(found.data, found.mime, index + 1, total))
        return True, images
    except Exception as exc:  # noqa: BLE001 - corrupt PDFs are skipped silently
        log.info("pdf images unavailable: %s", type(exc).__name__)
        return False, []


def extract_page_images(data: bytes, *, max_pages: int, max_image_bytes: int) -> list[PageImage]:
    """Largest readable image of each of the first ``max_pages`` pages. Never raises."""
    return inspect_pdf(data, max_pages=max_pages, max_image_bytes=max_image_bytes)[1]
