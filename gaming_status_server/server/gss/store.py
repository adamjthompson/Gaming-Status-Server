"""Invites and paired devices, kept in SQLite in the data folder."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

from .codes import hash_secret, new_device_token, new_invite_code, normalize_code
from .topics import sanitize_profile

_SCHEMA = """
CREATE TABLE IF NOT EXISTS invites (
    id          TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL,
    used_at     REAL,
    device_id   TEXT
);
CREATE TABLE IF NOT EXISTS devices (
    id          TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    profile     TEXT NOT NULL,
    token_hash  TEXT NOT NULL UNIQUE,
    agent       TEXT NOT NULL DEFAULT '',
    version     TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    last_seen   REAL,
    approved    INTEGER NOT NULL,
    revoked_at  REAL,
    invite_id   TEXT
);
"""

MAX_LABEL = 60
MAX_FIELD = 40


class PairingError(Exception):
    """A pairing request the Server refuses. code is part of the protocol."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Invite:
    id: str
    label: str
    created_at: float
    expires_at: float


@dataclass(frozen=True)
class Device:
    id: str
    label: str
    profile: str
    agent: str
    version: str
    created_at: float
    last_seen: float | None
    approved: bool
    revoked: bool


def _clip(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


class Store:
    def __init__(self, path: Path | str):
        # Autocommit; transactions are opened explicitly where needed.
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    # --- invites ---------------------------------------------------------

    def create_invite(self, label: str, hours: int, now: float) -> tuple[Invite, str]:
        """A new single-use invite and its code (returned only this once)."""
        label = _clip(label, MAX_LABEL) or "New device"
        while True:
            code = new_invite_code()
            try:
                invite = Invite(uuid.uuid4().hex, label, now, now + hours * 3600)
                self._db.execute(
                    "INSERT INTO invites (id, code_hash, label, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                    (invite.id, hash_secret(code), invite.label, invite.created_at, invite.expires_at),
                )
                return invite, code
            except sqlite3.IntegrityError:
                continue  # the same code twice: astronomically rare, just draw again

    def active_invites(self, now: float) -> list[Invite]:
        rows = self._db.execute(
            "SELECT id, label, created_at, expires_at FROM invites "
            "WHERE used_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
            (now,),
        )
        return [Invite(**dict(r)) for r in rows]

    def delete_invite(self, invite_id: str) -> bool:
        return self._db.execute("DELETE FROM invites WHERE id = ? AND used_at IS NULL", (invite_id,)).rowcount > 0

    def redeem(self, code_text: object, device_info: dict, approve_required: bool, now: float) -> tuple[Device, str]:
        """Exchange an invite code for a new device and its token.

        Wrong, used and expired codes get the same answer, so the reply
        doesn't reveal which codes exist.
        """
        code = normalize_code(code_text)
        invalid = PairingError("invalid_code", "That invite code isn't valid. Codes work once and expire; ask for a new one.")
        if code is None:
            raise invalid
        profile = sanitize_profile(device_info.get("profile") or device_info.get("name") or "")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                "SELECT id, label FROM invites WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?",
                (hash_secret(code), now),
            ).fetchone()
            if row is None:
                raise invalid
            clash = self._db.execute(
                "SELECT label FROM devices WHERE profile = ? AND revoked_at IS NULL", (profile,)
            ).fetchone()
            if clash is not None:
                raise PairingError(
                    "profile_in_use",
                    f"The device \"{clash['label']}\" already reports as \"{profile}\". Revoke it in the "
                    "Server first, or give this Agent a different device name.",
                    status=409,
                )
            token = new_device_token()
            device = Device(
                id=uuid.uuid4().hex,
                label=row["label"],
                profile=profile,
                agent=_clip(device_info.get("agent"), MAX_FIELD),
                version=_clip(device_info.get("version"), MAX_FIELD),
                created_at=now,
                last_seen=None,
                approved=not approve_required,
                revoked=False,
            )
            self._db.execute(
                "INSERT INTO devices (id, label, profile, token_hash, agent, version, created_at, approved, invite_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (device.id, device.label, device.profile, hash_secret(token), device.agent, device.version,
                 device.created_at, int(device.approved), row["id"]),
            )
            self._db.execute("UPDATE invites SET used_at = ?, device_id = ? WHERE id = ?", (now, device.id, row["id"]))
            self._db.execute("COMMIT")
            return device, token
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    # --- devices ---------------------------------------------------------

    def authenticate(self, token: object) -> Device | None:
        """The device a token belongs to, unless it's unknown or revoked."""
        if not isinstance(token, str) or not token:
            return None
        row = self._db.execute(
            "SELECT * FROM devices WHERE token_hash = ? AND revoked_at IS NULL", (hash_secret(token),)
        ).fetchone()
        return self._device(row) if row else None

    def get_device(self, device_id: str) -> Device | None:
        row = self._db.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        return self._device(row) if row else None

    def devices(self) -> list[Device]:
        rows = self._db.execute("SELECT * FROM devices ORDER BY revoked_at IS NOT NULL, label COLLATE NOCASE")
        return [self._device(r) for r in rows]

    def seen(self, device_id: str, now: float, agent: object = None, version: object = None) -> None:
        self._db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now, device_id))
        if agent is not None or version is not None:
            self._db.execute(
                "UPDATE devices SET agent = ?, version = ? WHERE id = ?",
                (_clip(agent, MAX_FIELD), _clip(version, MAX_FIELD), device_id),
            )

    def rename(self, device_id: str, label: str) -> bool:
        label = _clip(label, MAX_LABEL)
        if not label:
            return False
        return self._db.execute("UPDATE devices SET label = ? WHERE id = ?", (label, device_id)).rowcount > 0

    def approve(self, device_id: str) -> bool:
        return self._db.execute(
            "UPDATE devices SET approved = 1 WHERE id = ? AND revoked_at IS NULL", (device_id,)
        ).rowcount > 0

    def revoke(self, device_id: str, now: float) -> bool:
        return self._db.execute(
            "UPDATE devices SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (now, device_id)
        ).rowcount > 0

    def delete_device(self, device_id: str) -> bool:
        """Remove a revoked device from the list."""
        return self._db.execute(
            "DELETE FROM devices WHERE id = ? AND revoked_at IS NOT NULL", (device_id,)
        ).rowcount > 0

    @staticmethod
    def _device(row: sqlite3.Row) -> Device:
        return Device(
            id=row["id"],
            label=row["label"],
            profile=row["profile"],
            agent=row["agent"],
            version=row["version"],
            created_at=row["created_at"],
            last_seen=row["last_seen"],
            approved=bool(row["approved"]),
            revoked=row["revoked_at"] is not None,
        )
