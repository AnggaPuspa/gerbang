"""Password hashing (scrypt) and the `python -m gateway.hashpw` CLI.

Format: scrypt:N:r:p:salt_b64:hash_b64 (colons only, no `$`, so it is safe in
.env files and compose files).
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import secrets
import sys

DEFAULT_N = 2**15
DEFAULT_R = 8
DEFAULT_P = 1
_MAXMEM = 256 * 1024 * 1024
_MAX_N = 2**20


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str, n: int = DEFAULT_N, r: int = DEFAULT_R, p: int = DEFAULT_P) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=_MAXMEM, dklen=32)
    return f"scrypt:{n}:{r}:{p}:{_b64(salt)}:{_b64(digest)}"


def parse_hash(encoded: str) -> tuple[int, int, int, bytes, bytes]:
    """Parse a stored hash. Raises ValueError when malformed."""
    parts = encoded.split(":")
    if len(parts) != 6 or parts[0] != "scrypt":
        raise ValueError("bad hash format")
    n, r, p = (int(x) for x in parts[1:4])
    if n < 2 or n & (n - 1) or n > _MAX_N or not 1 <= r <= 32 or not 1 <= p <= 16:
        raise ValueError("bad scrypt parameters")
    salt, digest = _unb64(parts[4]), _unb64(parts[5])
    if len(salt) < 8 or len(digest) < 16:
        raise ValueError("bad hash length")
    return n, r, p, salt, digest


def verify_password(password: str, encoded: str) -> bool:
    try:
        n, r, p, salt, expected = parse_hash(encoded)
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=_MAXMEM, dklen=len(expected))
    return hmac.compare_digest(actual, expected)


def main() -> int:
    first = getpass.getpass("Password: ")
    if len(first) < 12:
        print("Password must be at least 12 characters.", file=sys.stderr)
        return 1
    if getpass.getpass("Repeat: ") != first:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    print(hash_password(first))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
