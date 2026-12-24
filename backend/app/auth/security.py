"""Password hashing and token primitives (standard library only).

- Passwords: scrypt with a random 16-byte salt (memory-hard, built into Python's hashlib). The cost settings are
  stored with every hash, so they can be raised later without breaking existing logins.
- Tokens: 32 random bytes, URL-safe. Only the SHA-256 hash is stored, so a database leak does not
  leak usable tokens. A fast hash is fine here because the tokens are long random values, not
  guessable passwords.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

_COST = (2**14, 8, 5)  # n, r, p: the OWASP minimum for scrypt with 16 MiB of memory
_FIRST_COST = (2**14, 8, 1)  # hashes made before the settings were stored: "scrypt$salt$digest"
UNKNOWN_USER_HASH = "scrypt$16384$8$5$AAAAAAAAAAAAAAAAAAAAAA==$AAAA"  # matches nothing, takes as long as a real check
TOKEN_PREFIXES = {"session": "twg_sess_", "personal": "twg_pat_", "eval": "twg_eval_", "agent": "twg_agent_"}


def _scrypt(password: str, salt: bytes, cost: tuple[int, int, int]) -> bytes:
    n, r, p = cost
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)


def _read_hash(stored: str | None) -> tuple[tuple[int, int, int], bytes, bytes] | None:
    method, *parts = (stored or "").split("$")
    if method != "scrypt" or len(parts) not in (2, 5):
        return None
    cost = _FIRST_COST if len(parts) == 2 else (int(parts[0]), int(parts[1]), int(parts[2]))
    return cost, base64.b64decode(parts[-2]), base64.b64decode(parts[-1])


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    encoded = [base64.b64encode(part).decode() for part in (salt, _scrypt(password, salt, _COST))]
    return "$".join(["scrypt", *map(str, _COST), *encoded])


def verify_password(password: str, stored: str | None) -> bool:
    found = _read_hash(stored)
    if found is None:
        return False
    cost, salt, expected = found
    return hmac.compare_digest(_scrypt(password, salt, cost), expected)


def needs_new_hash(stored: str | None) -> bool:
    """True for a hash made with older, cheaper settings. It is replaced at the next successful login."""
    found = _read_hash(stored)
    return found is not None and found[0] != _COST


def new_token(kind: str) -> str:
    return TOKEN_PREFIXES[kind] + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
