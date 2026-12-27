#!/usr/bin/env python3
"""Headless-browser smoke test of the preview viewer (optional, not part of pytest).

Builds fixtures of every supported type (including XSS payloads), serves them with the real app on
localhost, mints preview tokens, then runs ``tools/smoke_viewer.mjs`` in Chromium at 390x844 and
saves screenshots to ``docs/preview-screenshots/``.

Setup (once, outside the repo so nothing is added to requirements):
    npm install --prefix /tmp/smoke playwright && npx --prefix /tmp/smoke playwright install chromium
Run:
    SMOKE_NODE_MODULES=/tmp/smoke/node_modules .venv/bin/python tools/smoke_viewer.py
"""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.helpers import make_pdf  # noqa: E402

XSS = "window.__xss=1"

MARKDOWN = f"""# Judul Uji

Paragraf dengan **tebal**, *miring*, dan [tautan aman](https://example.com).

| Nama | Nilai |
| ---- | ----- |
| satu | 1 |
| dua | 2 |

- [x] selesai
- [ ] belum

```python
def halo(nama):
    return "hai " + nama
```

Rumus inline $E = mc^2$ dan blok:

$$
\\int_0^1 x^2 \\, dx = \\frac{{1}}{{3}}
$$

```mermaid
graph TD
  A[Mulai] --> B{{Pilih}}
  B --> C[Selesai]
```

## Payload XSS

<script>{XSS}</script>

<img src=x onerror="{XSS}">

<svg onload="{XSS}"><script>{XSS}</script></svg>

<iframe srcdoc="<script>parent.{XSS}</script>"></iframe>

[klik](javascript:{XSS}) dan [data](data:text/html,<script>{XSS}</script>)

![beacon](https://evil.test/beacon.png)

$\\href{{javascript:{XSS}}}{{x}}$ dan <a href="javascript:{XSS}" onclick="{XSS}">a</a>

<style>body{{display:none}}</style>
<form action="https://evil.test"><input name="x"><button>kirim</button></form>
"""

SVG = f"""<svg xmlns="http://www.w3.org/2000/svg" width="240" height="160" onload="{XSS}">
<script>{XSS}</script><rect width="240" height="160" fill="#4a90d9"/>
<circle cx="120" cy="80" r="50" fill="#f5a623" onclick="{XSS}"/>
<foreignObject><iframe xmlns="http://www.w3.org/1999/xhtml" srcdoc="&lt;script&gt;{XSS}&lt;/script&gt;"/></foreignObject>
</svg>"""


def png_bytes(w: int = 240, h: int = 160) -> bytes:
    rows = b"".join(b"\x00" + bytes(v for x in range(w) for v in (x * 255 // w, y * 255 // h, 160)) for y in range(h))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    )


def make_docx(path: Path) -> None:
    import docx
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    d = docx.Document()
    d.add_heading("Dokumen Uji DOCX", 1)
    d.add_paragraph("Paragraf biasa dengan teks tebal.").runs[0].bold = True
    d.add_paragraph(f"<script>{XSS}</script> <img src=x onerror=\"{XSS}\">")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Kolom A", "Kolom B"
    table.cell(1, 0).text, table.cell(1, 1).text = "a1", "b1"
    para = d.add_paragraph("Tautan jahat: ")
    rid = para.part.relate_to(f"javascript:{XSS}", RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rid)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "klik di sini"
    run.append(text)
    link.append(run)
    para._p.append(link)
    d.save(path)


def make_xlsx(path: Path) -> None:
    def cell(ref: str, value: str, formula: str = "") -> str:
        f = f"<f>{formula}</f>" if formula else ""
        v = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f'<c r="{ref}" t="inlineStr">{f}<is><t>{v}</t></is></c>'

    rows1 = [
        [("A1", "Item"), ("B1", "Jumlah")],
        [("A2", "apel"), ("B2", "3")],
        [("A3", f"<img src=x onerror=\"{XSS}\">"), ("B3", "=cmd|' /C calc'!A0")],
    ]
    sheet1 = "".join(
        f'<row r="{i + 1}">' + "".join(cell(r, v, "1+1" if r == "B3" else "") for r, v in row) + "</row>"
        for i, row in enumerate(rows1)
    )
    sheet2 = '<row r="1">' + cell("A1", "Sheet kedua") + "</row>"
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    files = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<?xml version="1.0"?><workbook {ns} xmlns:r="{rel}"><sheets>'
        '<sheet name="Data" sheetId="1" r:id="rId1"/><sheet name="Lain" sheetId="2" r:id="rId2"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{rel}/worksheet" Target="worksheets/sheet2.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<?xml version="1.0"?><worksheet {ns}><sheetData>{sheet1}</sheetData></worksheet>',
        "xl/worksheets/sheet2.xml": f'<?xml version="1.0"?><worksheet {ns}><sheetData>{sheet2}</sheetData></worksheet>',
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)


def build_fixtures(drive: Path) -> dict[str, str]:
    (drive / "f").mkdir()
    f = drive / "f"
    (f / "doc.pdf").write_bytes(make_pdf([f"Halaman {i} kata unik-{i}" for i in range(1, 31)]))
    (f / "note.md").write_text(MARKDOWN, encoding="utf-8")
    (f / "pic.png").write_bytes(png_bytes())
    (f / "evil.svg").write_text(SVG, encoding="utf-8")
    (f / "code.py").write_text("import os\n\n\ndef main():\n    print('halo', 42)  # komentar\n", encoding="utf-8")
    (f / "data.json").write_text('{"nama": "uji", "angka": [1, 2, 3], "ok": true}', encoding="utf-8")
    (f / "notes.txt").write_text("Catatan biasa.\nBaris kedua <b>bukan html</b>.\n", encoding="utf-8")
    (f / "data.csv").write_text(
        f'nama,nilai,catatan\napel,3,"=cmd|\' /C calc\'!A0"\njeruk,5,"<img src=x onerror=""{XSS}"">"\nmangga,7,ok\n',
        encoding="utf-8",
    )
    (f / "big.csv").write_text("id,val\n" + "".join(f"{i},v{i}\n" for i in range(6000)), encoding="utf-8")
    make_docx(f / "doc.docx")
    make_xlsx(f / "sheet.xlsx")
    return {p.name: f"f/{p.name}" for p in sorted(f.iterdir())}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    out = ROOT / "docs" / "preview-screenshots"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        drive = Path(tmp) / "drive"
        drive.mkdir()
        files = build_fixtures(drive)
        port = free_port()
        settings = Settings(
            drive_mcp_token="smoke-token-0123456789abcdef0123456789",
            drive_root=drive,
            state_db=Path(tmp) / "state" / "bridge.db",
            allowed_hosts=("127.0.0.1", "localhost", f"127.0.0.1:{port}"),
            hindsight_api_url="",
            hindsight_api_key="",
        )
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        else:
            print("server did not start", file=sys.stderr)
            return 1
        svc = app.app.state.preview
        urls = {}
        for name, rel in files.items():
            token, _ = svc.signer.sign(rel, 600, svc.clock())
            urls[name] = f"http://127.0.0.1:{port}/p/{token}"
        expired, _ = svc.signer.sign("f/doc.pdf", 1, svc.clock() - 3600)
        urls["__expired__"] = f"http://127.0.0.1:{port}/p/{expired}"
        spec = Path(tmp) / "urls.json"
        spec.write_text(json.dumps({"urls": urls, "out": str(out)}))
        env = dict(os.environ)
        modules = env.get("SMOKE_NODE_MODULES", "")
        if modules:
            env["NODE_PATH"] = modules
        try:
            rc = subprocess.run(["node", str(ROOT / "tools" / "smoke_viewer.mjs"), str(spec)], env=env).returncode
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    return rc


if __name__ == "__main__":
    sys.exit(main())
