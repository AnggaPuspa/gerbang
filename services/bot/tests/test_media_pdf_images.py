import struct
import tracemalloc
import zlib

from app.media.pdf_images import extract_page_images
from tests.media_helpers import flate_entry, jpeg_entry, make_image_pdf
from tests.upload_helpers import make_pdf

CAP = 1_500_000


def run(pdf, pages=2):
    return extract_page_images(pdf, max_pages=pages, max_image_bytes=CAP)


def test_dct_jpeg_is_returned_raw():
    entry = jpeg_entry()
    [img] = run(make_image_pdf([entry]))
    assert img.mime == "image/jpeg" and img.data == entry[1] and (img.page, img.total) == (1, 1)


def _png_parts(data):
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    pos, chunks = 8, {}
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        crc = struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])[0]
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF
        chunks[kind] = body
        pos += 12 + n
    return chunks


def test_flate_rgb_without_predictor_becomes_valid_png():
    [img] = run(make_image_pdf([flate_entry(8, 6)]))
    chunks = _png_parts(img.data)
    assert struct.unpack(">IIBBBBB", chunks[b"IHDR"]) == (8, 6, 8, 2, 0, 0, 0)
    assert len(zlib.decompress(chunks[b"IDAT"])) == 6 * (1 + 8 * 3)


def test_flate_gray_with_png_predictor_reuses_stream():
    [img] = run(make_image_pdf([flate_entry(10, 4, channels=1, png=True)]))
    chunks = _png_parts(img.data)
    assert struct.unpack(">IIBBBBB", chunks[b"IHDR"])[3] == 0
    assert len(zlib.decompress(chunks[b"IDAT"])) == 4 * (1 + 10)


def test_only_first_pages_and_largest_image():
    pdf = make_image_pdf([jpeg_entry(10, 10), jpeg_entry(30, 30), jpeg_entry(5, 5)])
    images = run(pdf, pages=2)
    assert [i.page for i in images] == [1, 2] and all(i.total == 3 for i in images)


def test_unsupported_filters_are_skipped():
    jpx = ("/Width 20 /Height 20 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /JPXDecode", b"x" * 50)
    ccitt = ("/Width 20 /Height 20 /BitsPerComponent 1 /Filter /CCITTFaxDecode", b"x" * 50)
    indexed = (
        "/Width 4 /Height 4 /ColorSpace [/Indexed /DeviceRGB 1 <000000ffffff>] "
        "/BitsPerComponent 8 /Filter /FlateDecode", zlib.compress(b"\0" * 16),
    )
    assert run(make_image_pdf([jpx, ccitt, indexed], pages=3), pages=3) == []


def test_oversize_images_are_skipped_before_decoding():
    big_jpeg = jpeg_entry(size=2000)
    pdf = make_image_pdf([big_jpeg, flate_entry(40, 40)])
    assert extract_page_images(pdf, max_pages=2, max_image_bytes=150) == []
    assert len(extract_page_images(pdf, max_pages=2, max_image_bytes=1000)) == 1


def test_decompression_bomb_is_rejected_cheaply():
    bomb = zlib.compress(b"\0" * (200 * 1024 * 1024), 9)  # ~200 KB compressed
    entry = ("/Width 10 /Height 10 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode", bomb)
    pdf = make_image_pdf([entry])
    tracemalloc.start()
    try:
        assert run(pdf) == []
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 20 * 1024 * 1024


def test_declared_huge_dimensions_are_rejected_without_allocation():
    entry = ("/Width 60000 /Height 60000 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode",
             zlib.compress(b"\0" * 100))
    assert run(make_image_pdf([entry])) == []


def test_short_stream_and_dct_garbage_are_rejected():
    short = flate_entry(8, 8)
    short = (short[0], zlib.compress(b"\0" * 10))
    fake_jpeg = (jpeg_entry()[0], b"not a jpeg at all")
    assert run(make_image_pdf([short, fake_jpeg])) == []


def test_text_pdf_corrupt_and_encrypted_return_empty():
    assert run(make_pdf("hello")) == []
    assert run(b"%PDF-1.4 garbage") == []
    assert run(b"") == []


def test_declared_huge_dimensions_are_refused_before_decompression(monkeypatch):
    calls = []
    real = zlib.decompressobj
    monkeypatch.setattr(zlib, "decompressobj", lambda *a, **k: calls.append(1) or real(*a, **k))
    entry = flate_entry(2, 2)
    huge = (entry[0].replace("/Width 2", "/Width 6000").replace("/Height 2", "/Height 6000"), entry[1])
    assert "/Width 6000" in huge[0] and run(make_image_pdf([huge])) == []
    assert calls == []
