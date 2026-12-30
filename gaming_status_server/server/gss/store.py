"""Invites and paired devices, kept in SQLite in the data folder."""

from __future__ import annotations

import json
import secrets
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Collection

from .codes import hash_secret, new_device_token, new_friend_key, new_invite_code, normalize_code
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
    new_player  INTEGER NOT NULL DEFAULT 0,
    needs_approval INTEGER NOT NULL DEFAULT 1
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
    assign_pending INTEGER NOT NULL DEFAULT 0,
    over_mqtt   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS retained (
    device_id   TEXT NOT NULL,
    topic       TEXT NOT NULL,
    size        INTEGER NOT NULL,
    PRIMARY KEY (device_id, topic)
);
CREATE TABLE IF NOT EXISTS friend_invites (
    id          TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL,
    used_at     REAL,
    friend_id   TEXT
);
CREATE TABLE IF NOT EXISTS friends (
    id              TEXT PRIMARY KEY,
    ref             TEXT NOT NULL UNIQUE,
    label           TEXT NOT NULL,
    role            TEXT NOT NULL,
    remote_url      TEXT,
    key_hash        TEXT UNIQUE,
    key             TEXT,
    created_at      REAL NOT NULL,
    last_seen       REAL,
    their_version   TEXT NOT NULL DEFAULT '',
    shared          TEXT NOT NULL DEFAULT '[]',
    share_gamertags INTEGER NOT NULL DEFAULT 0,
    accepted        TEXT NOT NULL DEFAULT '[]',
    libraries       INTEGER NOT NULL DEFAULT 1,
    offered         TEXT NOT NULL DEFAULT '[]',
    known           TEXT NOT NULL DEFAULT '[]',
    their_accepted  TEXT NOT NULL DEFAULT '[]',
    their_libraries INTEGER NOT NULL DEFAULT 1,
    paused_at       REAL,
    ended           TEXT
);
CREATE TABLE IF NOT EXISTS friend_topics (
    friend_id   TEXT NOT NULL,
    topic       TEXT NOT NULL,
    digest      TEXT,
    size        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (friend_id, topic)
);
-- Friends' topics waiting to be cleared on the broker, kept until they are,
-- so a restart or broker outage can't leave a removed friend's players.
CREATE TABLE IF NOT EXISTS friend_clears (
    topic       TEXT PRIMARY KEY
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
    ("devices", "over_mqtt", "INTEGER NOT NULL DEFAULT 0"),
    ("friend_topics", "digest", "TEXT"),
    ("friend_topics", "size", "INTEGER NOT NULL DEFAULT 0"),
    # The images a friend's sensor uses, by hash, separated by spaces. NULL:
    # stored before this was recorded, so not known.
    ("friend_topics", "art", "TEXT"),
    # 1: an invite from before 0.9.0, made without this choice, asks first.
    ("invites", "needs_approval", "INTEGER NOT NULL DEFAULT 1"),
)

# Revoked devices stay listed this long, then are removed automatically.
REVOKED_KEEP_SECONDS = 30 * 24 * 60 * 60
# How long used or expired invites are kept before clean-up removes them.
INVITE_KEEP_SECONDS = 30 * 24 * 3600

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
    # Its device waits for the owner's approval before it can report.
    needs_approval: bool = False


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
    # It last reported straight to the broker, not through the Server.
    over_mqtt: bool = False


@dataclass(frozen=True)
class FriendInvite:
    id: str
    label: str
    created_at: float
    expires_at: float


@dataclass(frozen=True)
class Friend:
    """Another Gaming Status Server this one shares players with.

    role "host": they connect to this Server (this side sent the invite).
    role "guest": this Server connects to theirs, at remote_url.
    """

    id: str
    # Short and stable: names this friend in MQTT topics and entity IDs.
    ref: str
    label: str
    role: str
    remote_url: str | None
    created_at: float
    last_seen: float | None
    their_version: str
    # This side's players shared with them.
    shared: tuple[str, ...]
    share_gamertags: bool
    # Their players this side adds to Home Assistant, and whether with
    # their game libraries.
    accepted: tuple[str, ...]
    libraries: bool
    # The players they last said they share, and the ones this side has
    # already seen (any others are shown as new).
    offered: tuple[str, ...]
    known: tuple[str, ...]
    # Which of this side's players they've added, and whether with libraries.
    their_accepted: tuple[str, ...]
    their_libraries: bool
    paused: bool
    # Why the link ended from their side ("removed"), if it did.
    ended: str | None = None


MAX_FRIEND_PLAYERS = 50


def _names(value: object) -> tuple[str, ...]:
    """A clean, de-duplicated list of player names."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return ()
    if not isinstance(value, (list, tuple)):
        return ()
    names: list[str] = []
    for item in value[:MAX_FRIEND_PLAYERS]:
        name = _clip(item, MAX_LABEL)
        if name and name not in names:
            names.append(name)
    return tuple(names)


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
        # With WAL, NORMAL still can't corrupt the database; a power cut can
        # only lose the last moments of writes. FULL syncs the disk on every
        # stored message, which stalls everything on an SD card.
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)
        for table, column, definition in _ADDED_COLUMNS:
            columns = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        # Each friend's stored bytes, kept up to date as topics are recorded,
        # so checking a message against the limit doesn't sum every topic.
        self._friend_totals: dict[str, int] = {}
        # Open invites' codes: invite id -> code. They're only ever in memory,
        # so neither the database nor a backup of it has a code that works.
        self._open_codes: dict[str, str] = {}
        # Each device's stored (retained) messages: topic -> size, loaded the
        # first time it's needed, so checking a message against the device's
        # limit doesn't count and sum its rows.
        self._retained: dict[str, dict[str, int]] = {}
        self._retained_totals: dict[str, int] = {}

    def close(self) -> None:
        self._db.close()

    # --- invites ---------------------------------------------------------

    def create_invite(self, label: str, hours: int, now: float, profile: str = "",
                      player: str = "", new_player: bool = False,
                      needs_approval: bool = False) -> tuple[Invite, str]:
        """A new single-use invite and its code (see open_code()).

        With a profile, only a device reporting as that profile can use it.
        With a player, the device's sensor is offered to that Gaming Status
        player once the device is approved (new_player: add the player).
        With needs_approval, the device waits for the owner after pairing.
        """
        label = _clip(label, MAX_LABEL) or "New device"
        fixed = sanitize_profile(profile) if _clip(profile, MAX_LABEL) else None
        player_name = _clip(player, MAX_LABEL) or None
        while True:
            code = new_invite_code()
            try:
                invite = Invite(uuid.uuid4().hex, label, now, now + hours * 3600, fixed,
                                player_name, bool(player_name and new_player), needs_approval)
                self._db.execute(
                    "INSERT INTO invites (id, code_hash, label, created_at, expires_at, profile, player, new_player, "
                    "needs_approval) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (invite.id, hash_secret(code), invite.label, invite.created_at, invite.expires_at,
                     invite.profile, invite.player, int(invite.new_player), int(invite.needs_approval)),
                )
                self._open_codes[invite.id] = code
                return invite, code
            except sqlite3.IntegrityError:
                continue  # the same code twice: astronomically rare, just draw again

    def active_invites(self, now: float) -> list[Invite]:
        rows = self._db.execute(
            "SELECT id, label, created_at, expires_at, profile, player, new_player, needs_approval FROM invites "
            "WHERE used_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
            (now,),
        )
        return [Invite(**{**dict(r), "new_player": bool(r["new_player"]),
                          "needs_approval": bool(r["needs_approval"])}) for r in rows]

    def set_invite_approval(self, invite_id: str, needs_approval: bool, now: float) -> bool:
        """False if the invite has been used, has expired, or was canceled."""
        return self._db.execute(
            "UPDATE invites SET needs_approval = ? WHERE id = ? AND used_at IS NULL AND expires_at > ?",
            (int(needs_approval), invite_id, now),
        ).rowcount > 0

    def open_code(self, invite_id: str, now: float) -> str | None:
        """An open invite's code, for showing it to the owner again.

        None once the invite is used, canceled, or expired, or if the code was
        made before the Server last started: only its hash is ever saved.
        """
        code = self._open_codes.get(invite_id)
        if code is None:
            return None
        for table in ("invites", "friend_invites"):
            if self._db.execute(
                f"SELECT 1 FROM {table} WHERE id = ? AND used_at IS NULL AND expires_at > ?", (invite_id, now)
            ).fetchone():
                return code
        del self._open_codes[invite_id]
        return None

    def replace_code(self, invite_id: str, now: float, *, friend: bool = False) -> str | None:
        """A new code for an open invite, which otherwise stays as it is. The
        old code stops working. None if the invite is no longer open."""
        table = "friend_invites" if friend else "invites"
        while True:
            code = new_invite_code()
            try:
                changed = self._db.execute(
                    f"UPDATE {table} SET code_hash = ? WHERE id = ? AND used_at IS NULL AND expires_at > ?",
                    (hash_secret(code), invite_id, now),
                ).rowcount
            except sqlite3.IntegrityError:
                continue
            if not changed:
                return None
            self._open_codes[invite_id] = code
            return code

    def delete_invite(self, invite_id: str) -> bool:
        self._open_codes.pop(invite_id, None)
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
            "SELECT id, label, created_at, expires_at, profile, needs_approval FROM invites "
            "WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?",
            (hash_secret(code), now),
        ).fetchone()
        if row is None:
            raise _invalid()
        invite = Invite(**{**dict(row), "needs_approval": bool(row["needs_approval"])})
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
                "SELECT id, label, player, new_player, needs_approval FROM invites "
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
                # The invite's own choice is read again here, as the owner can
                # change it until the invite is used.
                approved=not (approve_required or row["needs_approval"]),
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
            self._open_codes.pop(row["id"], None)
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

    def set_over_mqtt(self, device_id: str, over_mqtt: bool) -> None:
        """Remember how a device last reported, so one that moved to the
        broker is still listed there while it's turned off."""
        self._db.execute("UPDATE devices SET over_mqtt = ? WHERE id = ? AND over_mqtt != ?",
                         (int(over_mqtt), device_id, int(over_mqtt)))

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
            if removed:
                self._retained.clear()
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
        return removed

    def remove_old_invites(self, now: float) -> int:
        """Remove device and friend invites used or expired more than
        INVITE_KEEP_SECONDS ago. Nothing reads them once they're done."""
        cutoff = now - INVITE_KEEP_SECONDS
        for invite_id in list(self._open_codes):
            self.open_code(invite_id, now)  # drops the code of an expired one
        removed = 0
        for table in ("invites", "friend_invites"):
            removed += self._db.execute(
                f"DELETE FROM {table} WHERE (used_at IS NOT NULL AND used_at < ?) "
                "OR (used_at IS NULL AND expires_at < ?)",
                (cutoff, cutoff),
            ).rowcount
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
        self._retained.pop(device_id, None)

    def delete_device(self, device_id: str) -> bool:
        """Remove a revoked device from the list."""
        deleted = self._db.execute(
            "DELETE FROM devices WHERE id = ? AND revoked_at IS NOT NULL", (device_id,)
        ).rowcount > 0
        if deleted:
            self._db.execute("DELETE FROM retained WHERE device_id = ?", (device_id,))
            self._retained.pop(device_id, None)
        return deleted

    # --- friends ---------------------------------------------------------

    def create_friend_invite(self, label: str, hours: int, now: float) -> tuple[FriendInvite, str]:
        """A new single-use friend invite and its code (returned only this once)."""
        label = _clip(label, MAX_LABEL) or "New friend"
        while True:
            code = new_invite_code()
            invite = FriendInvite(uuid.uuid4().hex, label, now, now + hours * 3600)
            try:
                self._db.execute(
                    "INSERT INTO friend_invites (id, code_hash, label, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                    (invite.id, hash_secret(code), invite.label, invite.created_at, invite.expires_at),
                )
                self._open_codes[invite.id] = code
                return invite, code
            except sqlite3.IntegrityError:
                continue

    def active_friend_invites(self, now: float) -> list[FriendInvite]:
        rows = self._db.execute(
            "SELECT id, label, created_at, expires_at FROM friend_invites "
            "WHERE used_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
            (now,),
        )
        return [FriendInvite(**dict(r)) for r in rows]

    def delete_friend_invite(self, invite_id: str) -> bool:
        self._open_codes.pop(invite_id, None)
        return self._db.execute(
            "DELETE FROM friend_invites WHERE id = ? AND used_at IS NULL", (invite_id,)
        ).rowcount > 0

    def redeem_friend_invite(self, code_text: object, now: float) -> tuple[Friend, str]:
        """Exchange a friend invite code for a new friend (who connects to
        this Server) and the key they connect with."""
        code = normalize_code(code_text)
        if code is None:
            raise _invalid()
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                "SELECT id, label FROM friend_invites WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?",
                (hash_secret(code), now),
            ).fetchone()
            if row is None:
                raise _invalid()
            key = new_friend_key()
            friend_id = self._insert_friend(row["label"], "host", None, key, now)
            self._db.execute(
                "UPDATE friend_invites SET used_at = ?, friend_id = ? WHERE id = ?", (now, friend_id, row["id"])
            )
            self._db.execute("COMMIT")
            self._open_codes.pop(row["id"], None)
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        friend = self.get_friend(friend_id)
        assert friend is not None
        return friend, key

    def add_guest_friend(self, label: str, remote_url: str, key: str, now: float) -> Friend:
        """A friend whose Server this one connects to, with the key it got."""
        friend_id = self._insert_friend(_clip(label, MAX_LABEL) or "Friend", "guest", remote_url, key, now)
        friend = self.get_friend(friend_id)
        assert friend is not None
        return friend

    def _insert_friend(self, label: str, role: str, remote_url: str | None, key: str, now: float) -> str:
        friend_id = uuid.uuid4().hex
        while True:
            ref = secrets.token_hex(4)
            if self._db.execute("SELECT 1 FROM friends WHERE ref = ?", (ref,)).fetchone() is None:
                break
        self._db.execute(
            "INSERT INTO friends (id, ref, label, role, remote_url, key_hash, key, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            # The host keeps only the key's hash, to check it; the guest keeps
            # the key itself, to present it. (Storing both on one Server is
            # what lets a Server link to itself, for testing.)
            (friend_id, ref, label, role, remote_url,
             hash_secret(key) if role == "host" else None, key if role == "guest" else None, now),
        )
        return friend_id

    def authenticate_friend(self, key: object) -> Friend | None:
        """The friend that connects with this key (one this Server invited)."""
        if not isinstance(key, str) or not key:
            return None
        row = self._db.execute(
            "SELECT * FROM friends WHERE key_hash = ? AND role = 'host'", (hash_secret(key),)
        ).fetchone()
        return self._friend(row) if row else None

    def friend_key(self, friend_id: str) -> str | None:
        row = self._db.execute("SELECT key FROM friends WHERE id = ? AND role = 'guest'", (friend_id,)).fetchone()
        return row["key"] if row else None

    def self_links(self) -> dict[str, str]:
        """Friends that are this Server linked to itself, for testing: each
        end's id mapped to the other end's. The guest end keeps the key and
        the host end its hash, so both are found in this one database."""
        hosts = {
            row["key_hash"]: row["id"]
            for row in self._db.execute("SELECT id, key_hash FROM friends WHERE role = 'host' AND key_hash IS NOT NULL")
        }
        pairs: dict[str, str] = {}
        for row in self._db.execute("SELECT id, key FROM friends WHERE role = 'guest' AND key IS NOT NULL"):
            host_id = hosts.get(hash_secret(row["key"]))
            if host_id:
                pairs[row["id"]] = host_id
                pairs[host_id] = row["id"]
        return pairs

    def get_friend(self, friend_id: str) -> Friend | None:
        row = self._db.execute("SELECT * FROM friends WHERE id = ?", (friend_id,)).fetchone()
        return self._friend(row) if row else None

    def friends(self) -> list[Friend]:
        rows = self._db.execute("SELECT * FROM friends ORDER BY label COLLATE NOCASE, created_at")
        return [self._friend(r) for r in rows]

    def update_friend(self, friend_id: str, **changes: object) -> bool:
        """Change this side's settings for a friend: label, shared,
        share_gamertags, accepted, libraries, or known."""
        columns: dict[str, object] = {}
        for name, value in changes.items():
            if name == "label":
                label = _clip(value, MAX_LABEL)
                if not label:
                    return False
                columns["label"] = label
            elif name in ("shared", "accepted", "known"):
                columns[name] = json.dumps(list(_names(value)))
            elif name in ("share_gamertags", "libraries"):
                columns[name] = int(bool(value))
            else:
                raise ValueError(name)
        if not columns:
            return self.get_friend(friend_id) is not None
        assignments = ", ".join(f"{name} = ?" for name in columns)
        return self._db.execute(
            f"UPDATE friends SET {assignments} WHERE id = ?", (*columns.values(), friend_id)
        ).rowcount > 0

    def friend_reported(self, friend_id: str, **changes: object) -> None:
        """Record what the friend's Server said: offered, their_accepted,
        their_libraries, their_version, or ended."""
        for name, value in changes.items():
            if name in ("offered", "their_accepted"):
                value = json.dumps(list(_names(value)))
            elif name == "their_libraries":
                value = int(bool(value))
            elif name == "their_version":
                value = _clip(value, MAX_FIELD)
            elif name != "ended":
                raise ValueError(name)
            self._db.execute(f"UPDATE friends SET {name} = ? WHERE id = ?", (value, friend_id))

    def friend_seen(self, friend_id: str, now: float) -> None:
        self._db.execute("UPDATE friends SET last_seen = ? WHERE id = ?", (now, friend_id))

    def pause_friend(self, friend_id: str, now: float) -> bool:
        return self._db.execute(
            "UPDATE friends SET paused_at = ? WHERE id = ? AND paused_at IS NULL", (now, friend_id)
        ).rowcount > 0

    def resume_friend(self, friend_id: str) -> bool:
        return self._db.execute(
            "UPDATE friends SET paused_at = NULL WHERE id = ? AND paused_at IS NOT NULL", (friend_id,)
        ).rowcount > 0

    def delete_friend(self, friend_id: str) -> bool:
        """Forget a friend. Their topics are cleared first (friend_topics)."""
        self._friend_totals.pop(friend_id, None)
        self._db.execute("DELETE FROM friend_topics WHERE friend_id = ?", (friend_id,))
        return self._db.execute("DELETE FROM friends WHERE id = ?", (friend_id,)).rowcount > 0

    def record_friend_topic(self, friend_id: str, topic: str, present: bool,
                            digest: str | None = None, size: int = 0,
                            art: Collection[str] = ()) -> None:
        """Note a topic published (or cleared) for a friend's player, so
        removing the friend can clear everything that's left. digest names
        what a sensor holds, so a reconnect doesn't send it again; size
        counts toward the friend's storage limit; art is the images it uses."""
        old = self._friend_topic_size(friend_id, topic)
        if friend_id in self._friend_totals:
            self._friend_totals[friend_id] += (size if present else 0) - (old or 0)
        if present:
            self._db.execute(
                "INSERT OR REPLACE INTO friend_topics (friend_id, topic, digest, size, art) VALUES (?, ?, ?, ?, ?)",
                (friend_id, topic, digest, size, " ".join(sorted(art))),
            )
        else:
            self._db.execute("DELETE FROM friend_topics WHERE friend_id = ? AND topic = ?", (friend_id, topic))

    def friend_topics(self, friend_id: str) -> list[str]:
        return [
            r["topic"]
            for r in self._db.execute("SELECT topic FROM friend_topics WHERE friend_id = ? ORDER BY topic", (friend_id,))
        ]

    def friend_digests(self, friend_id: str) -> dict[str, str]:
        """The digest of each sensor held for a friend, by topic, leaving out
        any whose images aren't known."""
        return {
            r["topic"]: r["digest"]
            for r in self._db.execute(
                "SELECT topic, digest FROM friend_topics WHERE friend_id = ? AND digest IS NOT NULL "
                "AND art IS NOT NULL", (friend_id,)
            )
        }

    def friend_art_used(self, friend_id: str) -> set[str] | None:
        """Every image a friend's sensors use, by hash. None if any sensor's
        images aren't known. (Only sensors have a digest.)"""
        used: set[str] = set()
        for row in self._db.execute(
            "SELECT art FROM friend_topics WHERE friend_id = ? AND digest IS NOT NULL", (friend_id,)
        ):
            if row["art"] is None:
                return None
            used.update(row["art"].split())
        return used

    def _friend_topic_size(self, friend_id: str, topic: str) -> int | None:
        row = self._db.execute(
            "SELECT size FROM friend_topics WHERE friend_id = ? AND topic = ?", (friend_id, topic)
        ).fetchone()
        return None if row is None else int(row["size"])

    def has_friend_topic(self, friend_id: str, topic: str) -> bool:
        return self._friend_topic_size(friend_id, topic) is not None

    def count_friend_topics(self, friend_id: str, prefix: str) -> int:
        """How many of a friend's topics start with prefix (an index range)."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n FROM friend_topics WHERE friend_id = ? AND topic >= ? AND topic < ?",
            (friend_id, prefix, prefix + "\U0010ffff"),
        ).fetchone()
        return int(row["n"])

    def friend_bytes(self, friend_id: str, excluding: str | None = None) -> int:
        """How much is stored on the broker for a friend, leaving out one topic."""
        total = self._friend_totals.get(friend_id)
        if total is None:
            row = self._db.execute(
                "SELECT COALESCE(SUM(size), 0) AS total FROM friend_topics WHERE friend_id = ?", (friend_id,)
            ).fetchone()
            total = self._friend_totals[friend_id] = int(row["total"])
        if excluding:
            total -= self._friend_topic_size(friend_id, excluding) or 0
        return total

    def queue_friend_clear(self, topic: str) -> None:
        self._db.execute("INSERT OR IGNORE INTO friend_clears (topic) VALUES (?)", (topic,))

    def friend_clear_done(self, topic: str) -> None:
        """Cleared, or replaced by something newer before it was."""
        self._db.execute("DELETE FROM friend_clears WHERE topic = ?", (topic,))

    def pending_friend_clears(self) -> list[str]:
        return [r["topic"] for r in self._db.execute("SELECT topic FROM friend_clears ORDER BY topic")]

    def orphan_friend_topics(self) -> list[tuple[str, str]]:
        """(friend id, topic) left over from friends that no longer exist."""
        return [
            (r["friend_id"], r["topic"])
            for r in self._db.execute(
                "SELECT friend_id, topic FROM friend_topics WHERE friend_id NOT IN (SELECT id FROM friends)"
            )
        ]

    @staticmethod
    def _friend(row: sqlite3.Row) -> Friend:
        return Friend(
            id=row["id"],
            ref=row["ref"],
            label=row["label"],
            role=row["role"],
            remote_url=row["remote_url"],
            created_at=row["created_at"],
            last_seen=row["last_seen"],
            their_version=row["their_version"],
            shared=_names(row["shared"]),
            share_gamertags=bool(row["share_gamertags"]),
            accepted=_names(row["accepted"]),
            libraries=bool(row["libraries"]),
            offered=_names(row["offered"]),
            known=_names(row["known"]),
            their_accepted=_names(row["their_accepted"]),
            their_libraries=bool(row["their_libraries"]),
            paused=row["paused_at"] is not None,
            ended=row["ended"],
        )

    # --- stored (retained) messages --------------------------------------

    def record_retained(self, device_id: str, topic: str, size: int) -> str | None:
        """Note a retained publish before it's sent. Returns why it would
        exceed the device's quota (and records nothing), or None.

        An empty payload removes the stored message, so it frees its space.
        """
        sizes = self._retained_sizes(device_id)
        if size == 0:
            freed = sizes.pop(topic, None)
            if freed is not None:
                self._db.execute("DELETE FROM retained WHERE device_id = ? AND topic = ?", (device_id, topic))
                self._retained_totals[device_id] -= freed
            return None
        old = sizes.get(topic)
        if old == size:
            return None  # Same topic, same size: nothing to record.
        count = len(sizes) - (old is not None)
        total = self._retained_totals[device_id] - (old or 0)
        if count + 1 > MAX_RETAINED_TOPICS:
            return f"This device already keeps {count} stored messages, the most allowed."
        if total + size > MAX_RETAINED_BYTES:
            return f"This device's stored messages would pass {MAX_RETAINED_BYTES // (1024 * 1024)} MiB."
        self._db.execute(
            "INSERT INTO retained (device_id, topic, size) VALUES (?, ?, ?) "
            "ON CONFLICT (device_id, topic) DO UPDATE SET size = excluded.size",
            (device_id, topic, size),
        )
        sizes[topic] = size
        self._retained_totals[device_id] = total + size
        return None

    def _retained_sizes(self, device_id: str) -> dict[str, int]:
        sizes = self._retained.get(device_id)
        if sizes is None:
            sizes = {
                row["topic"]: row["size"]
                for row in self._db.execute("SELECT topic, size FROM retained WHERE device_id = ?", (device_id,))
            }
            self._retained[device_id] = sizes
            self._retained_totals[device_id] = sum(sizes.values())
        return sizes

    def retained_usage(self, device_id: str) -> tuple[int, int]:
        """(stored messages, bytes) this device keeps on the broker."""
        sizes = self._retained_sizes(device_id)
        return len(sizes), self._retained_totals[device_id]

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
            over_mqtt=bool(row["over_mqtt"]),
        )
