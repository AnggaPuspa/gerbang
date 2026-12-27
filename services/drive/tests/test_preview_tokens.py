"""Signed preview tokens: sign, verify, tamper, expiry, derivation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from app.preview.tokens import (
    MAX_TOKEN_CHARS,
    MAX_TTL_SECONDS,
    ExpiredToken,
    InvalidToken,
    TokenSigner,
    derive_key,
)

KEY = b"k" * 32
NOW = 1_700_000_000.0


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def forge(payload: dict, key: bytes = KEY) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_b64(hmac.new(key, body.encode(), hashlib.sha256).digest())}"


@pytest.fixture
def signer() -> TokenSigner:
    return TokenSigner(KEY)


def test_roundtrip_binds_path_and_expiry(signer: TokenSigner) -> None:
    token, exp = signer.sign("dokumen/a.pdf", 1800, NOW)
    assert exp == int(NOW) + 1800
    assert signer.verify(token, NOW) == "dokumen/a.pdf"
    assert signer.verify_claims(token, NOW + 10) == ("dokumen/a.pdf", exp)


def test_unicode_path_roundtrip(signer: TokenSigner) -> None:
    token, _ = signer.sign("dokumen/laporan é 日本.pdf", 60, NOW)
    assert signer.verify(token, NOW) == "dokumen/laporan é 日本.pdf"


def test_expiry_boundary_has_no_tolerance(signer: TokenSigner) -> None:
    token, exp = signer.sign("a.txt", 60, NOW)
    assert signer.verify(token, exp - 1)
    with pytest.raises(ExpiredToken):
        signer.verify(token, exp)
    with pytest.raises(ExpiredToken):
        signer.verify(token, exp + 1)


def test_tokens_differ_per_call(signer: TokenSigner) -> None:
    assert signer.sign("a.txt", 60, NOW)[0] != signer.sign("a.txt", 60, NOW)[0]


def test_tampered_payload_or_signature_rejected(signer: TokenSigner) -> None:
    token, _ = signer.sign("a.txt", 60, NOW)
    body, mac = token.split(".")
    other = forge({"v": 1, "p": "b.txt", "e": int(NOW) + 60, "n": "x"}).split(".")[0]
    for bad in (f"{other}.{mac}", f"{body}.{mac[:-2]}AA", f"{body}.", f".{mac}", body, token + "x"):
        with pytest.raises(InvalidToken):
            signer.verify(bad, NOW)


def test_wrong_key_rejected(signer: TokenSigner) -> None:
    token, _ = TokenSigner(b"z" * 32).sign("a.txt", 60, NOW)
    with pytest.raises(InvalidToken):
        signer.verify(token, NOW)


@pytest.mark.parametrize(
    "payload",
    [
        {"v": 2, "p": "a.txt", "e": int(NOW) + 60, "n": "x"},
        {"p": "a.txt", "e": int(NOW) + 60, "n": "x"},
        {"v": 1, "p": "", "e": int(NOW) + 60, "n": "x"},
        {"v": 1, "p": 5, "e": int(NOW) + 60, "n": "x"},
        {"v": 1, "p": "a.txt", "e": "9999999999", "n": "x"},
        {"v": 1, "p": "a.txt", "e": True, "n": "x"},
        {"v": 1, "p": "a.txt", "e": int(NOW) + 60},
        {"v": 1, "p": "a.txt", "e": int(NOW) + MAX_TTL_SECONDS + 3600, "n": "x"},
    ],
)
def test_correctly_signed_but_bad_payload_rejected(signer: TokenSigner, payload: dict) -> None:
    with pytest.raises(InvalidToken):
        signer.verify(forge(payload), NOW)


@pytest.mark.parametrize("bad", ["", "a", "a.b.c", "é.é", "!!!.???", "x" * (MAX_TOKEN_CHARS + 1)])
def test_garbage_rejected(signer: TokenSigner, bad: str) -> None:
    with pytest.raises(InvalidToken):
        signer.verify(bad, NOW)


def test_sign_rejects_bad_ttl(signer: TokenSigner) -> None:
    for ttl in (0, -1, MAX_TTL_SECONDS + 1):
        with pytest.raises(ValueError):
            signer.sign("a.txt", ttl, NOW)


def test_key_derivation() -> None:
    bearer = "bearer-token-0123456789abcdef"
    derived = derive_key(bearer)
    assert derived != bearer.encode() and len(derived) == 32
    assert derive_key(bearer) == derived
    assert derive_key("other-token-0123456789abcdef") != derived
    assert derive_key(bearer, "explicit-signing-key-0123456789") == b"explicit-signing-key-0123456789"
    with pytest.raises(ValueError):
        TokenSigner(b"short")
