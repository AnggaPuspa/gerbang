#!/usr/bin/env python3
"""Measure i18n coverage per module of one service and print a Markdown table.

Usage: python3 scripts/i18n_coverage.py <bot|gateway|drive>

migrated  = distinct catalog keys the module references (``texts.NAME`` through a
            catalog-backed module, or ``t("key")``).
remaining = user-facing string literals still written in Indonesian: multi-word string
            constants (docstrings of functions that are not MCP tools, log calls and
            ``app/i18n`` catalogs excluded) containing at least one Indonesian stop word.
percent   = migrated / (migrated + remaining).

The remaining count is a heuristic and can miss short or unusual phrases, so the
percentages are an upper bound. See docs/i18n.md.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "services"
PACKAGE = {"bot": "app", "gateway": "gateway", "drive": "app"}
SKIP_DIRS = {"tests", "__pycache__", "i18n", "evals"}
SKIP_FILES = {"i18n.py", "i18n_en.py", "i18n_id.py"}
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log"}
NAMESPACE_MODULES = {
    ("app", "texts"): "texts",
    ("app.agent", "copy"): "agent",
    ("app.ui", "copy"): "ui",
    ("app.drive", "copy"): "drive",
}
DIRECT_MODULES = {"app.agent.copy": "agent", "app.ui.copy": "ui", "app.drive.copy": "drive", "app.texts": "texts"}
STOP_WORDS = re.compile(
    r"\b(yang|dan|tidak|nggak|belum|untuk|atau|dengan|kamu|aku|sudah|bisa|dari|pada|lagi|buat|"
    r"kalau|harus|pakai|jadwal|tugas|catatan|gagal|coba|ya|ini|itu|ada|tersedia|pengguna|salah|"
    r"matkul|materi|simpan|tersimpan|dihapus|pilih|ketik|nama|ditemukan|nilai|lampiran|kuliah|"
    r"akan|sedang|bukan|jika|hanya|semua|sebutkan|minta|isi|tidak|belum)\b",
    re.IGNORECASE,
)


def catalog_keys(service: str) -> set[str]:
    sys.path.insert(0, str(ROOT / service))
    package = PACKAGE[service]
    module = __import__(f"{package}.i18n", fromlist=["catalog"])
    return set(module.catalog("en"))


def source_files(service: str) -> list[Path]:
    base = ROOT / service / PACKAGE[service]
    return sorted(
        p for p in base.rglob("*.py")
        if not (set(p.relative_to(base).parts[:-1]) & SKIP_DIRS) and p.name not in SKIP_FILES
    )


def _aliases(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    """(alias -> namespace for module imports, name -> namespace for direct imports)."""
    modules: dict[str, str] = {}
    direct: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        for item in node.names:
            ns = NAMESPACE_MODULES.get((node.module, item.name))
            if ns:
                modules[item.asname or item.name] = ns
            elif node.module in DIRECT_MODULES:
                direct[item.asname or item.name] = f"{DIRECT_MODULES[node.module]}.{item.name}"
    return modules, direct


def referenced_keys(tree: ast.AST, keys: set[str]) -> set[str]:
    modules, direct = _aliases(tree)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            ns = modules.get(node.value.id)
            if ns and f"{ns}.{node.attr}" in keys:
                found.add(f"{ns}.{node.attr}")
        elif isinstance(node, ast.Name) and node.id in direct and direct[node.id] in keys:
            found.add(direct[node.id])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in keys:
            found.add(node.value)
    return found


def _is_tool(node: ast.AST) -> bool:
    decorators = getattr(node, "decorator_list", [])
    return any("tool" in ast.unparse(d) for d in decorators)


def _skipped_ids(tree: ast.AST) -> set[int]:
    """ids of docstrings (except MCP tool docstrings) and log-call string arguments."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and not _is_tool(node):
                skip.add(id(first.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in LOG_METHODS:
            skip.update(id(n) for a in node.args for n in ast.walk(a))
    return skip


def indonesian_literals(tree: ast.AST) -> int:
    skip = _skipped_ids(tree)
    count = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in skip:
            continue
        text = node.value.strip()
        if len(text.split()) >= 2 and STOP_WORDS.search(text):
            count += 1
    return count


def measure(service: str) -> list[tuple[str, int, int]]:
    keys = catalog_keys(service)
    base = ROOT / service
    rows = []
    for path in source_files(service):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        rows.append((str(path.relative_to(base)), len(referenced_keys(tree, keys)), indonesian_literals(tree)))
    return rows


def render(service: str, rows: list[tuple[str, int, int]]) -> str:
    lines = [f"### {service}", "", "| Module | Migrated | Remaining | Percent |", "|---|---:|---:|---:|"]
    for name, done, left in rows:
        if done or left:
            lines.append(f"| `{name}` | {done} | {left} | {done * 100 // (done + left)}% |")
    done_total = sum(r[1] for r in rows)
    left_total = sum(r[2] for r in rows)
    pct = f"{done_total * 100 // (done_total + left_total)}%" if done_total + left_total else "n/a"
    lines.append(f"| **Total (per-module sums)** | {done_total} | {left_total} | {pct} |")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in PACKAGE:
        print(__doc__)
        return 2
    print(render(argv[1], measure(argv[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
