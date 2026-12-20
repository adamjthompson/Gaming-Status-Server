"""Invite codes and device tokens.

Invite codes are 8 characters of Crockford base32 (about 40 bits), shown as
XXXX-XXXX. They're typed on Steam Deck keyboards, so input is forgiving:
case, spaces and dashes are ignored, O reads as 0, and I and L read as 1. A
whole invite link is accepted too.

Only SHA-256 hashes of codes and tokens are stored.
"""

from __future__ import annotations

import hashlib
import secrets

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8
TOKEN_PREFIX = "gss_"
FRIEND_KEY_PREFIX = "gssf_"

_LOOKALIKES = str.maketrans({"O": "0", "I": "1", "L": "1"})


def new_invite_code() -> str:
    """A new code in its stored form, without the dash."""
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def format_code(code: str) -> str:
    """7K4M2QXP -> 7K4M-2QXP."""
    return f"{code[:4]}-{code[4:]}"


def normalize_code(text: object) -> str | None:
    """A typed or pasted code (or invite link) in stored form, or None."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    for marker in ("/pair/", "/friend/"):
        if marker in text:
            text = text.rsplit(marker, 1)[1]
    text = text.split("?", 1)[0].split("#", 1)[0]
    cleaned = "".join(ch for ch in text.upper() if ch not in " -_/").translate(_LOOKALIKES)
    if len(cleaned) != CODE_LENGTH or any(ch not in ALPHABET for ch in cleaned):
        return None
    return cleaned


def new_device_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def new_friend_key() -> str:
    """The key one friend's Server uses to connect to the other's."""
    return FRIEND_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
