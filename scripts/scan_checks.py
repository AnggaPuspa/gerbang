#!/usr/bin/env python3
"""Regex based release checks used by scan.sh. Exit 1 on any finding in a blocking check.

Usage: scan_checks.py [DENYLIST_FILE]
Blocking: denylist (content, paths, commit messages, strings of binaries), email, public IP, binary metadata.
Informational: long hex and base64 candidates outside vendored code.
"""
from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = "/vendor/"
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".pdf", ".db", ".zip"}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
HEX = re.compile(r"\b[A-Fa-f0-9]{32,}\b")
B64 = re.compile(r"(?<![A-Za-z0-9+/_-])(?=[A-Za-z0-9+/_-]*[A-Z])(?=[A-Za-z0-9+/_-]*[a-z])(?=[A-Za-z0-9+/_-]*\d)[A-Za-z0-9+/_-]{40,}={0,2}")
EMAIL_OK_SUFFIX = (
    "example.com", "example.org", "example.net", "example.ac.id", "example.edu", ".example", ".test",
    ".invalid", ".localhost", "users.noreply.github.com",
)
# Test-only public addresses: tests assert that these classify as public, so documentation ranges cannot be used.
TEST_PUBLIC_NETS = [ipaddress.ip_network(n) for n in (
    "1.0.0.0/16", "8.8.0.0/16", "93.184.216.0/24", "151.101.0.0/16", "185.199.108.0/22")]
DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
METADATA_MARKERS = (b"Exif", b"<x:xmpmeta", b"/Author", b"/Creator", b"/Producer", b"tEXt", b"iTXt", b"eXIf")


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        names = [n for n in out.decode().split("\0") if n]
    except (subprocess.CalledProcessError, FileNotFoundError):
        names = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*")
                 if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts]
    return [ROOT / n for n in names if (ROOT / n).is_file()]


def load_denylist(path: str) -> list[re.Pattern[str]]:
    if not path or not Path(path).is_file():
        print("WARNING: GERBANG_DENYLIST not set or missing, denylist check skipped")
        return []
    lines = [ln.strip() for ln in Path(path).read_text().splitlines()]
    return [re.compile(ln, re.I) for ln in lines if ln and not ln.startswith("#")]


def printable_runs(data: bytes) -> str:
    return "\n".join(m.decode("latin-1") for m in re.findall(rb"[\x20-\x7e]{6,}", data))


def ip_allowed(text: str, rel: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return True  # not an address (version numbers and similar)
    if any(ip in n for n in DOC_NETS) or ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return True
    if not ip.is_global:
        return True  # private, link-local, multicast, reserved: cannot identify a server
    return "/tests/" in "/" + rel and any(ip in n for n in TEST_PUBLIC_NETS)


def email_allowed(addr: str) -> bool:
    domain = addr.rsplit("@", 1)[1].lower()
    return domain.endswith(EMAIL_OK_SUFFIX)


def main() -> int:
    deny = load_denylist(sys.argv[1] if len(sys.argv) > 1 else "")
    findings: dict[str, list[str]] = {"denylist": [], "email": [], "ip": [], "metadata": []}
    info: dict[str, int] = {"hex": 0, "base64": 0}
    files = tracked_files()
    for path in files:
        rel = str(path.relative_to(ROOT))
        vendored = VENDOR in "/" + rel
        data = path.read_bytes()
        binary = path.suffix.lower() in BINARY_EXT or b"\0" in data[:4096]
        text = printable_runs(data) if binary else data.decode("utf-8", "replace")
        for pat in deny:
            if pat.search(rel):
                findings["denylist"].append(f"{rel}: file name")
            if pat.search(text):
                findings["denylist"].append(f"{rel}: content")
        if binary and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".pdf", ".gif"}:
            if any(m in data for m in METADATA_MARKERS):
                findings["metadata"].append(f"{rel}: metadata marker")
        if vendored or binary or rel == "scripts/scan_checks.py":
            continue
        findings["email"] += [f"{rel}: {m}" for m in EMAIL.findall(text) if not email_allowed(m)]
        findings["ip"] += [f"{rel}: {m}" for m in IPV4.findall(text) if not ip_allowed(m, rel)]
        info["hex"] += len(HEX.findall(text))
        info["base64"] += len(B64.findall(text))
    log = subprocess.run(["git", "log", "--format=%B%n%an %ae %cn %ce"], cwd=ROOT, capture_output=True, text=True)
    if log.returncode == 0:
        findings["denylist"] += [f"commit log: {p.pattern[:0]}match" for p in deny if p.search(log.stdout)]
    bad = 0
    for name, items in findings.items():
        print(f"{name}: {len(items)} finding(s)")
        for item in items[:50]:
            print("  ", item)
        bad += len(items)
    print(f"info: {info['hex']} hex(32+) and {info['base64']} base64(40+) candidates outside vendored code (review)")
    print(f"files scanned: {len(files)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
