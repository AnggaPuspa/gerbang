#!/usr/bin/env python3
"""Fetch the pinned front-end libraries, copy only the minified files we ship, write the manifest.

Usage: python tools/vendor.py            (needs node and npm, network access)

It installs the exact versions below into a temporary directory, copies the listed files to
``app/static/preview/vendor/<lib>-<version>/``, and regenerates ``manifest.json`` (sha256 and size
of every file) and ``THIRD_PARTY_NOTICES.md``. Review the diff before committing.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "app" / "static" / "preview" / "vendor"
SHEETJS_TGZ = "https://cdn.sheetjs.com/xlsx-0.20.3/xlsx-0.20.3.tgz"

# name, npm spec, version, license, homepage, purpose, [(source in package, dest relative to the lib dir)]
LIBS = [
    (
        "pdfjs-dist", "pdfjs-dist@6.5.438", "6.5.438", "Apache-2.0", "https://github.com/mozilla/pdf.js",
        "PDF rendering (core, worker, wasm image decoders)",
        [
            ("build/pdf.min.mjs", "pdf.min.mjs"),
            ("build/pdf.worker.min.mjs", "pdf.worker.min.mjs"),
            ("wasm/openjpeg.wasm", "wasm/openjpeg.wasm"),
            ("wasm/jbig2.wasm", "wasm/jbig2.wasm"),
            ("wasm/qcms_bg.wasm", "wasm/qcms_bg.wasm"),
            ("wasm/LICENSE_OPENJPEG", "wasm/LICENSE_OPENJPEG"),
            ("wasm/LICENSE_JBIG2", "wasm/LICENSE_JBIG2"),
            ("wasm/LICENSE_QCMS", "wasm/LICENSE_QCMS"),
            ("LICENSE", "LICENSE"),
        ],
    ),
    (
        "marked", "marked@18.4.4", "18.4.4", "MIT", "https://github.com/markedjs/marked",
        "Markdown (GFM tables, task lists) to HTML",
        [("lib/marked.umd.js", "marked.umd.js"), ("LICENSE", "LICENSE")],
    ),
    (
        "dompurify", "dompurify@3.5.2", "3.5.2", "MPL-2.0 OR Apache-2.0", "https://github.com/cure53/DOMPurify",
        "HTML sanitizer for markdown, mermaid, docx output",
        [("dist/purify.min.js", "purify.min.js"), ("LICENSE", "LICENSE")],
    ),
    (
        "highlight.js", "@highlightjs/cdn-assets@11.13.0", "11.13.0", "BSD-3-Clause", "https://github.com/highlightjs/highlight.js",
        "Syntax highlighting (common language bundle)",
        [("highlight.min.js", "highlight.min.js"), ("LICENSE", "LICENSE")],
    ),
    (
        "katex", "katex@0.19.1", "0.19.1", "MIT", "https://github.com/KaTeX/KaTeX",
        "LaTeX math rendering (core, css, woff2 fonts)",
        [
            ("dist/katex.min.js", "katex.min.js"),
            ("dist/katex.min.css", "katex.min.css"),
            ("dist/fonts/*.woff2", "fonts/"),
            ("LICENSE", "LICENSE"),
        ],
    ),
    (
        "mermaid", "mermaid@13.0.0", "13.0.0", "MIT", "https://github.com/mermaid-js/mermaid",
        "Diagrams in markdown (lazy: only when a mermaid block exists)",
        [("dist/mermaid.min.js", "mermaid.min.js"), ("LICENSE", "LICENSE")],
    ),
    (
        "docx-preview", "docx-preview@0.4.1", "0.4.1", "Apache-2.0", "https://github.com/VolodymyrBaydalka/docxjs",
        "DOCX rendering in the browser",
        [("dist/docx-preview.min.js", "docx-preview.min.js"), ("LICENSE", "LICENSE")],
    ),
    (
        "jszip", "jszip@3.10.2", "3.10.2", "MIT OR GPL-3.0-or-later (used under MIT)", "https://github.com/Stuk/jszip",
        "ZIP reader required by docx-preview",
        [("dist/jszip.min.js", "jszip.min.js"), ("LICENSE.markdown", "LICENSE.markdown")],
    ),
    (
        "papaparse", "papaparse@5.7.2", "5.7.2", "MIT", "https://github.com/mholt/PapaParse",
        "CSV parser",
        [("papaparse.min.js", "papaparse.min.js"), ("LICENSE", "LICENSE")],
    ),
    (
        "sheetjs", SHEETJS_TGZ, "0.20.3", "Apache-2.0", "https://cdn.sheetjs.com/ (docs.sheetjs.com)",
        "XLSX reader (community build, mini). The npm registry copy is stale and has known CVEs",
        [("dist/xlsx.mini.min.js", "xlsx.mini.min.js"), ("LICENSE", "LICENSE")],
    ),
]
NPM_NAME = {"sheetjs": "xlsx", "highlight.js": "@highlightjs/cdn-assets"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    if shutil.which("npm") is None:
        print("npm not found", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["npm", "init", "-y"], cwd=tmp, check=True, capture_output=True)
        specs = [spec for _, spec, *_ in LIBS]
        subprocess.run(["npm", "install", "--no-audit", "--no-fund", *specs], cwd=tmp, check=True)
        if VENDOR.exists():
            shutil.rmtree(VENDOR)
        manifest = []
        for name, _spec, version, lic, home, purpose, files in LIBS:
            pkg = Path(tmp) / "node_modules" / NPM_NAME.get(name, name)
            real = json.loads((pkg / "package.json").read_text())["version"]
            if real != version:
                print(f"{name}: expected {version}, installed {real}", file=sys.stderr)
                return 1
            out = []
            for src, dest in files:
                pairs = (
                    [(p, dest + p.name) for p in sorted(pkg.glob(src))] if "*" in src else [(pkg / src, dest)]
                )
                for source, rel in pairs:
                    target = VENDOR / f"{name}-{version}" / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                    out.append(
                        {
                            "path": target.relative_to(VENDOR).as_posix(),
                            "sha256": sha256(target),
                            "size": target.stat().st_size,
                        }
                    )
            manifest.append(
                {"name": name, "version": version, "license": lic, "source": home, "purpose": purpose, "files": out}
            )
    (VENDOR / "manifest.json").write_text(json.dumps({"libraries": manifest}, indent=2) + "\n")
    write_notices(manifest)
    return 0


def write_notices(manifest: list[dict]) -> None:
    lines = [
        "# Third-party notices",
        "",
        "Vendored, unmodified, minified files served from `/p/static/vendor/`. Generated by `tools/vendor.py`;",
        "the full license text of each library sits next to its files in `app/static/preview/vendor/<lib>-<version>/`.",
        "",
    ]
    for lib in manifest:
        total = sum(f["size"] for f in lib["files"])
        lines += [
            f"## {lib['name']} {lib['version']}",
            "",
            f"- License: {lib['license']}",
            f"- Source: {lib['source']}",
            f"- Use: {lib['purpose']}",
            f"- Total size shipped: {total:,} bytes",
            "",
            "| File | sha256 | Bytes |",
            "| --- | --- | ---: |",
        ]
        lines += [f"| `{f['path']}` | `{f['sha256']}` | {f['size']:,} |" for f in lib["files"]]
        lines.append("")
    grand = sum(f["size"] for lib in manifest for f in lib["files"])
    lines += [f"Total vendored: {grand:,} bytes.", ""]
    (ROOT / "THIRD_PARTY_NOTICES.md").write_text("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
