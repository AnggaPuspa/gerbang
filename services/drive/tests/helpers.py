"""Builders for test fixtures: sample PDF/DOCX files and a sample drive tree."""

from __future__ import annotations

from pathlib import Path


def make_pdf(pages: list[str]) -> bytes:
    """Build a small, valid PDF with one line of Helvetica text per page."""
    count = len(pages)
    page_ids = [4 + 2 * i for i in range(count)]
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: (
            f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {count} >>"
        ).encode(),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for i, text in enumerate(pages):
        page_id, content_id = page_ids[i], page_ids[i] + 1
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for obj_id in sorted(objects):
        offsets[obj_id] = len(out)
        out += f"{obj_id} 0 obj\n".encode() + objects[obj_id] + b"\nendobj\n"
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for obj_id in range(1, size):
        out += f"{offsets[obj_id]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def make_docx(path: Path, paragraphs: list[str], table: list[list[str]] | None = None) -> None:
    from docx import Document

    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if table:
        grid = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                grid.cell(r, c).text = value
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(path))


def write(root: Path, rel: str, data: str | bytes) -> Path:
    path = root.joinpath(*rel.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8", newline="")  # keep '\n' on Windows too
    return path


def build_sample_drive(root: Path) -> Path:
    write(root, "notes/kuliah.md", "# Kuliah\nMateri basis data dan normalisasi.\n")
    write(root, "notes/sub/deep.txt", "catatan dalam folder bertingkat\n")
    write(root, "notes/.obsidian/config.json", '{"secret": true}')
    write(root, "notes/foto.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")
    make_docx(
        root / "courses" / "laporan.docx",
        ["Laporan praktikum jaringan", "Kesimpulan akhir"],
        table=[["Nama", "Nilai"], ["Budi", "A"]],
    )
    write(root, "courses/makalah.pdf", make_pdf(["Halaman satu makalah", "Halaman dua"]))
    write(root, "dokumen/surat.txt", "Surat keterangan aktif kuliah\n")
    write(root, "dokumen/scan.pdf", make_pdf(["Dokumen penting"]))
    write(root, "projects/app-alpha/readme.md", "# App Alpha\nAplikasi penghitung kalori.\n")
    write(root, "projects/personal/diary.md", "Catatan pribadi, jangan di-ingest.\n")
    write(root, "projects/unknown-bank/x.md", "Bank tidak ada di allowlist.\n")
    write(root, "projects/top.md", "File langsung di bawah projects.\n")
    write(root, "lost+found/orphan.txt", "orphan inode\n")
    write(root, ".secret.txt", "TOP SECRET\n")
    write(root, "config.yaml", "service: bridge\nport: 8000\n")
    return root
