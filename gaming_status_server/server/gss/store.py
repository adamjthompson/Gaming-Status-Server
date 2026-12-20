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
    device_id   TEXT,
    profile     TEXT,
    player      TEXT,
    new_player  INTEGER NOT NULL DEFAULT 0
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
    invite_id   TEXT,
    takes_over  INTEGER NOT NULL DEFAULT 0,
    paused_at   REAL,
    player      TEXT,
    new_player  INTEGER NOT NULL DEFAULT 0,
    assign_pending INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS retained (
    device_id   TEXT NOT NULL,
    topic       TEXT NOT NULL,
    size        INTEGER NOT NULL,
    PRIMARY KEY (device_id, topic)
);
"""

# Columns added after 0.1: (table, column, definition).
_ADDED_COLUMNS = (
    ("invites", "profile", "TEXT"),
    ("devices", "takes_over", "INTEGER NOT NULL DEFAULT 0"),
    ("devices", "paused_at", "REAL"),
    ("invites", "player", "TEXT"),
    ("invites", "new_player", "INTEGER NOT NULL DEFAULT 0"),
    ("devices", "player", "TEXT"),
    ("devices", "new_player", "INTEGER NOT NULL DEFAULT 0"),
    ("devices", "assign_pending", "INTEGER NOT NULL DEFAULT 0"),
    ("devices", "clear_pending", "INTEGER NOT NULL DEFAULT 0"),
)

# Revoked devices stay listed this long, then are removed automatically.
REVOKED_KEEP_SECONDS = 30 * 24 * 60 * 60

# What one device may keep stored (retained) on the broker, which keeps it on
# Home Assistant's disk. The Ubisoft icons are most of it: one small picture
# per achievement, thousands for a large library.
MAX_RETAINED_TOPICS = 20_000
MAX_RETAINED_BYTES = 256 * 1024 * 1024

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
    # The profile (device name) the invite is for, if its creator fixed one.
    profile: str | None = None
    # The Gaming Status player the device's sensor goes to, if any, and
    # whether Gaming Status should add that player.
    player: str | None = None
    new_player: bool = False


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
    # It paired under the name of a sensor Home Assistant already had.
    takes_over: bool = False
    # Paused by the owner: refused until resumed, but keeps its key and name.
    paused: bool = False
    revoked_at: float | None = None
    # The Gaming Status player its invite named, if any.
    player: str | None = None


def _clip(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def device_profile(device_info: dict) -> str:
    """The profile a pairing device will report as."""
    return sanitize_profile(device_info.get("profile") or device_info.get("name") or "")


def _invalid() -> PairingError:
    return PairingError("invalid_code", "That invite code isn't valid. Codes work once and expire; ask for a new one.")


class Store:
    def __init__(self, path: Path | str):
        # Autocommit; transactions are opened explicitly where needed.
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        for table, column, definition in _ADDED_COLUMNS:
            columns = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def close(self) -> None:
        self._db.close()

    # --- invites ---------------------------------------------------------

    def create_invite(self, label: str, hours: int, now: float, profile: str = "",
                      player: str = "", new_player: bool = False) -> tuple[Invite, str]:
        """A new single-use invite and its code (returned only this once).

        With a profile, only a device reporting as that profile can use it.
        With a player, the device's sensor is offered to that Gaming Status
        player once the device is approved (new_player: add the player).
        """
        label = _clip(label, MAX_LABEL) or "New device"
        fixed = sanitize_profile(profile) if _clip(profile, MAX_LABEL) else None
        player_name = _clip(player, MAX_LABEL) or None
        while True:
            code = new_invite_code()
            try:
                invite = Invite(uuid.uuid4().hex, label, now, now + hours * 3600, fixed,
                                player_name, bool(player_name and new_player))
                self._db.execute(
                    "INSERT INTO invites (id, code_hash, label, created_at, expires_at, profile, player, new_player) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (invite.id, hash_secret(code), invite.label, invite.created_at, invite.expires_at,
                     invite.profile, invite.player, int(invite.new_player)),
                )
                return invite, code
            except sqlite3.IntegrityError:
                continue  # the same code twice: astronomically rare, just draw again

    def active_invites(self, now: float) -> list[Invite]:
        rows = self._db.execute(
            "SELECT id, label, created_at, expires_at, profile, player, new_player FROM invites "
            "WHERE used_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
            (now,),
        )
        return [Invite(**{**dict(r), "new_player": bool(r["new_player"])}) for r in rows]

    def delete_invite(self, invite_id: str) -> bool:
        return self._db.execute("DELETE FROM invites WHERE id = ? AND used_at IS NULL", (invite_id,)).rowcount > 0

    def check_invite(self, code_text: object, device_info: dict, now: float) -> Invite:
        """The invite a pairing request would use, without using it up.

        Raises PairingError for a code that won't work, or a device that
        can't use it. Wrong, used and expired codes get the same answer, so
        the reply doesn't reveal which codes exist.
        """
        code = normalize_code(code_text)
        if code is None:
            raise _invalid()
        profile = device_profile(device_info)
        row = self._db.execute(
            "SELECT id, label, created_at, expires_at, profile FROM invites "
            "WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?",
            (hash_secret(code), now),
        ).fetchone()
        if row is None:
            raise _invalid()
        invite = Invite(**dict(row))
        if invite.profile and profile != invite.profile:
            raise PairingError(
                "profile_mismatch",
                f"This invite is for the device that reports as sensor.gsa_{invite.profile}. Change this "
                f"device's name to match, then pair again. The invite still works.",
                status=409,
            )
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
        return invite

    def redeem(self, code_text: object, device_info: dict, approve_required: bool, now: float,
               takes_over: bool = False) -> tuple[Device, str]:
        """Exchange an invite code for a new device and its token.

        Checks everything check_invite() does again, inside the transaction,
        so two requests can't both use one code.
        """
        code = normalize_code(code_text)
        if code is None:
            raise _invalid()
        profile = device_profile(device_info)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self.check_invite(code_text, device_info, now)
            row = self._db.execute(
                "SELECT id, label, player, new_player FROM invites "
                "WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?",
                (hash_secret(code), now),
            ).fetchone()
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
                takes_over=takes_over,
                player=row["player"],
            )
            self._db.execute(
                "INSERT INTO devices (id, label, profile, token_hash, agent, version, created_at, approved, "
                "invite_id, takes_over, player, new_player, assign_pending) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (device.id, device.label, device.profile, hash_secret(token), device.agent, device.version,
                 device.created_at, int(device.approved), row["id"], int(takes_over),
                 row["player"], int(row["new_player"] or 0), int(bool(row["player"]))),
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

    def waiting_for_approval(self) -> list[Device]:
        rows = self._db.execute(
            "SELECT * FROM devices WHERE approved = 0 AND revoked_at IS NULL ORDER BY created_at"
        )
        return [self._device(r) for r in rows]

    def pending_assignments(self) -> list[tuple[str, str, str, bool]]:
        """(device id, profile, player, new player) for approved devices whose
        invite named a player that Gaming Status hasn't been told about yet."""
        rows = self._db.execute(
            "SELECT id, profile, player, new_player FROM devices WHERE assign_pending = 1 AND approved = 1 "
            "AND revoked_at IS NULL AND player IS NOT NULL ORDER BY created_at"
        )
        return [(r["id"], r["profile"], r["player"], bool(r["new_player"])) for r in rows]

    def assignment_sent(self, device_id: str) -> None:
        self._db.execute("UPDATE devices SET assign_pending = 0 WHERE id = ?", (device_id,))

    def pause(self, device_id: str, now: float) -> bool:
        """Stop an approved device from reporting until it's resumed."""
        return self._db.execute(
            "UPDATE devices SET paused_at = ? WHERE id = ? AND approved = 1 "
            "AND revoked_at IS NULL AND paused_at IS NULL",
            (now, device_id),
        ).rowcount > 0

    def resume(self, device_id: str) -> bool:
        return self._db.execute(
            "UPDATE devices SET paused_at = NULL WHERE id = ? AND revoked_at IS NULL AND paused_at IS NOT NULL",
            (device_id,),
        ).rowcount > 0

    def remove_old_revoked(self, now: float) -> int:
        """Remove devices revoked more than REVOKED_KEEP_SECONDS ago."""
        cutoff = now - REVOKED_KEEP_SECONDS
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute(
                "DELETE FROM retained WHERE device_id IN "
                "(SELECT id FROM devices WHERE revoked_at IS NOT NULL AND revoked_at < ?)",
                (cutoff,),
            )
            removed = self._db.execute(
                "DELETE FROM devices WHERE revoked_at IS NOT NULL AND revoked_at < ?", (cutoff,)
            ).rowcount
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
        return removed

    def revoke(self, device_id: str, now: float, remove_sensor: bool = False) -> bool:
        """Cut a device off for good. remove_sensor: also remove what it
        stored on the broker (its sensor, update entity, and Ubisoft data),
        which the Home Assistant link does next (pending_clears)."""
        return self._db.execute(
            "UPDATE devices SET revoked_at = ?, clear_pending = ? WHERE id = ? AND revoked_at IS NULL",
            (now, int(remove_sensor), device_id),
        ).rowcount > 0

    def pending_clears(self) -> list[tuple[str, str, list[str]]]:
        """(device id, profile, topics) for revoked devices whose stored
        messages are to be removed: discovery configs first, so Home
        Assistant removes the entities before their data goes."""
        result = []
        for row in self._db.execute(
            "SELECT id, profile FROM devices WHERE clear_pending = 1 AND revoked_at IS NOT NULL"
        ).fetchall():
            profile = row["profile"]
            first = [
                f"homeassistant/sensor/gsa_{profile}/config",
                f"homeassistant/update/gsa_{profile}/config",
            ]
            stored = [
                r["topic"]
                for r in self._db.execute("SELECT topic FROM retained WHERE device_id = ?", (row["id"],))
            ]
            rest = [
                f"homeassistant/sensor/gsa_{profile}/state",
                f"homeassistant/update/gsa_{profile}/state",
            ]
            topics = first + sorted(t for t in set(stored + rest) if t not in first)
            result.append((row["id"], profile, topics))
        return result

    def clearing(self, device_id: str) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM devices WHERE id = ? AND revoked_at IS NOT NULL AND clear_pending = 1", (device_id,)
        ).fetchone()
        return row is not None

    def clear_done(self, device_id: str) -> None:
        self._db.execute("UPDATE devices SET clear_pending = 0 WHERE id = ?", (device_id,))
        self._db.execute("DELETE FROM retained WHERE device_id = ?", (device_id,))

    def delete_device(self, device_id: str) -> bool:
        """Remove a revoked device from the list."""
        deleted = self._db.execute(
            "DELETE FROM devices WHERE id = ? AND revoked_at IS NOT NULL", (device_id,)
        ).rowcount > 0
        if deleted:
            self._db.execute("DELETE FROM retained WHERE device_id = ?", (device_id,))
        return deleted

    # --- stored (retained) messages --------------------------------------

    def record_retained(self, device_id: str, topic: str, size: int) -> str | None:
        """Note a retained publish before it's sent. Returns why it would
        exceed the device's quota (and records nothing), or None.

        An empty payload removes the stored message, so it frees its space.
        """
        if size == 0:
            self._db.execute("DELETE FROM retained WHERE device_id = ? AND topic = ?", (device_id, topic))
            return None
        count, total = self._db.execute(
            "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM retained WHERE device_id = ? AND topic != ?",
            (device_id, topic),
        ).fetchone()
        if count + 1 > MAX_RETAINED_TOPICS:
            return f"This device already keeps {count} stored messages, the most allowed."
        if total + size > MAX_RETAINED_BYTES:
            return f"This device's stored messages would pass {MAX_RETAINED_BYTES // (1024 * 1024)} MiB."
        self._db.execute(
            "INSERT INTO retained (device_id, topic, size) VALUES (?, ?, ?) "
            "ON CONFLICT (device_id, topic) DO UPDATE SET size = excluded.size",
            (device_id, topic, size),
        )
        return None

    def retained_usage(self, device_id: str) -> tuple[int, int]:
        """(stored messages, bytes) this device keeps on the broker."""
        count, total = self._db.execute(
            "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM retained WHERE device_id = ?", (device_id,)
        ).fetchone()
        return count, total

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
            takes_over=bool(row["takes_over"]),
            paused=row["paused_at"] is not None,
            revoked_at=row["revoked_at"],
            player=row["player"],
        )
