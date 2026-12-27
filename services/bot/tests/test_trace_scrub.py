"""Trace refs drop every URL scheme, www links and token-like strings."""
from __future__ import annotations

from app.agent import trace


def test_clean_drops_other_schemes_and_www():
    assert trace._clean("ftp://host/a.pdf") == ""
    assert trace._clean("Laporan www.example.com/x") == "Laporan"
    assert trace._clean("Laporan/a.pdf") == "Laporan/a.pdf"


def test_clean_drops_token_like_values():
    assert trace._clean("token=abc123") == ""
    assert trace._clean("sk-" + "a" * 20) == ""
    assert trace._clean("aB3" * 15) == ""


def test_clean_keeps_legit_paths():
    for ref in (
        "kuliah/skripsi-bab-1.md",
        "kuliah/task-minggu-1.md",
        "catatan/risk-register.md",
        "kuliah/algoritma-dan-struktur-data-semester-3-pertemuan-ke-5.pdf",
        "kuliah/sk-penelitian-final-revisi-akhir-lengkap.pdf",
    ):
        assert trace._clean(ref, limit=200) == ref


def test_clean_drops_real_token_shapes():
    for raw in (
        "sk-proj-Ab12Cd34Ef56Gh78Ij90",
        "ghp_" + "a1B2" * 9,
        "AKIAIOSFODNN7EXAMPLE",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc123def",
        "a3f9" * 12,
        "path/" + "Qw3rTy" * 8,
    ):
        assert trace._clean(raw, limit=200) == ""
