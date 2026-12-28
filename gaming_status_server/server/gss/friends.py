"""Friends: sharing Gaming Status players with other Gaming Status Servers.

Two friends' Servers share one WebSocket, opened by the side that accepted
the invite (the "guest"). Only the side that sent the invite (the "host")
needs a public address, so a friend behind CGNAT without a tunnel can still
link with one who has one. Once connected, both sides send the same
messages (see PROTOCOL.md):

  offer        {"players": [...]}        the players I share with you
  accept       {"players": [...], "libraries": bool, "have": {...}}
                                         which of yours I add, whether with
                                         their game libraries, and the
                                         digest of each sensor I already
                                         hold, so it isn't sent again
  sensor       {"player", "object_id", "data", "digest"}
                                         one of a player's sensors, in full
  drop_sensor  {"player", "object_id"}   that sensor is gone
  art          {"hash", "data"}           an image a sent sensor uses that
                                         has no public source (custom art,
                                         avatars), base64
  bye          {"reason": "removed"}     I removed you as a friend

Each side sends only what its owner chose for that friend, and never relies
on the other side to filter anything.

Locally, over MQTT (ha_link.py publishes and reads these):

  gaming_status/share/<slug>/<object_id>     (read) Gaming Status's shared
      players' sensors, already filtered like its public page
  gaming_status_server/sharing               the players shared with any
      friend, so Gaming Status publishes only those
  gaming_status_server/friends               each friend, whether
      connected, and the players being received from them
  gaming_status_server/friends/<ref>/<slug>/<object_id>
                                             a friend's player's sensor
  gaming_status/share_art/<sha256>           (read) an image a shared sensor
                                             uses that has no public source
  gaming_status_server/friend_art/<ref>/<sha256>
                                             such an image, from a friend
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import aiohttp
from aiohttp import WSMsgType, web

from . import __version__
from .codes import FRIEND_KEY_PREFIX, format_code, normalize_code
from .jsonutil import load_json
from .ratelimit import PendingLimiter, busy_response
from .store import MAX_LABEL, Friend, Store
from .throttle import Throttle

_LOG = logging.getLogger(__name__)

# 2: the link key goes in the Authorization header, checked before the
# connection is accepted, instead of in the hello (0.6.4).
FRIEND_PROTOCOL = 2
WS_PATH = "/api/v1/friend"
PAIR_PATH = "/api/v1/friend/pair"
LEAVE_PATH = "/api/v1/friend/leave"

SHARE_PREFIX = "gaming_status/share/"
SHARING_TOPIC = "gaming_status_server/sharing"
FRIENDS_TOPIC = "gaming_status_server/friends"
FRIENDS_PREFIX = "gaming_status_server/friends/"
ART_PREFIX = "gaming_status/share_art/"
FRIEND_ART_PREFIX = "gaming_status_server/friend_art/"

HEARTBEAT = 30
HELLO_TIMEOUT = 10
CONNECT_TIMEOUT = 15
# A game library can list thousands of games.
MAX_MESSAGE = 8 * 1024 * 1024
# Before the key is known: the hello, and refusals. A connection without a
# valid key gets this limit and no compression, so it can't make the Server
# hold (or parse) megabytes for someone who isn't a friend.
MAX_HELLO = 4096
# What's stored on the broker stays well under Mosquitto 2.1's default
# packet limit (2,000,000 bytes): a larger publish disconnects the client
# that sent it, dropping everything else in flight. Gaming Status keeps
# shared sensors under 1,000,000 bytes and images under 512 KiB.
MAX_SENSOR_BYTES = 1024 * 1024
MAX_SENSORS_PER_PLAYER = 200
MAX_STRING = 20_000
MAX_LIST = 20_000
MAX_DEPTH = 10
RETRY_SECONDS = (1, 2, 5, 10, 30, 60)
PAUSED_RETRY_SECONDS = 60
SEEN_INTERVAL = 60

# Incoming messages from one friend: slowed down, never cut off, past this.
MESSAGES_PER_SECOND = 50
MESSAGE_BURST = 2_000
BYTES_PER_SECOND = 1024 * 1024
BYTE_BURST = 64 * 1024 * 1024

CLOSE_UNAUTHORIZED = 4001
CLOSE_REPLACED = 4004
CLOSE_REMOVED = 4005
CLOSE_PROTOCOL = 4006
CLOSE_PAUSED = 4007

# Image addresses a friend's sensors may point at: the game services
# Gaming Status itself takes artwork from. Anything else is removed, so a
# friend's Server can't make your dashboards load images from elsewhere.
IMAGE_HOSTS = (
    "steamstatic.com", "steampowered.com", "steamusercontent.com", "akamaihd.net", "steamgriddb.com",
    "xboxlive.com", "xbox.com", "s-microsoft.com",
    "playstation.com", "playstation.net",
    "epicgames.com", "gog.com", "gog-statics.com", "ubisoft.com", "ubi.com",
    "discordapp.com", "discordapp.net", "nintendo.com", "nintendo.net",
)
# Gaming Status's own artwork folders: the same path on the receiving side
# shows that Home Assistant's own copy, if it has one.
LOCAL_ART = ("/local/gaming_status_cache/", "/local/gaming_status/")
_LOCAL_ART_RE = re.compile(r"^/local/gaming_status(_cache)?/[A-Za-z0-9._-]+(\?v=[0-9]+)?$")

_OBJECT_RE = re.compile(r"^(sensor|binary_sensor)\.[a-z0-9_]{1,100}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_GAMERTAG_RE = re.compile(r"(gamertag|display_name|persona)", re.IGNORECASE)
# Discord avatar addresses carry the account's ID (and a server avatar the
# server's): the same addresses Gaming Status's public page hides.
_DISCORD_AVATAR_RE = re.compile(
    r"^https://(?:cdn\.discordapp\.com|media\.discordapp\.net)/(?:avatars/\d+|guilds/\d+/users/\d+/avatars)/",
    re.IGNORECASE,
)
_DROP = object()

# Images sent over a link: custom art and avatars, which have no public
# source a friend's Gaming Status could download from instead.
MAX_ART_BYTES = 512 * 1024
# Images sent as bytes, per sensor; images with a public source can be many
# more (a game library has up to four per game).
MAX_ART_PER_SENSOR = 20
MAX_ART_SOURCES = 10_000
# What one friend can have stored on this side's broker, sensors and images.
MAX_FRIEND_BYTES = 128 * 1024 * 1024
# Images stored for one friend, and image hashes one connection waits for:
# tiny images would otherwise let the count grow far past what's useful.
MAX_FRIEND_ART = 5_000
MAX_EXPECTED_ART = 20_000
MAX_HAVE = 10_000
_HAVE_KEY_RE = re.compile(r"^[a-z0-9_]{1,80}/(sensor|binary_sensor)\.[a-z0-9_]{1,100}$")
MAX_LOCAL_ART = 2_000
# Gaming Status's shared sensors this Server keeps to send to friends.
MAX_LOCAL_SENSORS = 5_000
# A friend's answer to an invite link, and the text from it that's logged
# or shown.
MAX_REPLY = 16 * 1024
MAX_SHOWN = 300
# How long shutdown waits for friend connections to close.
SHUTDOWN_TIMEOUT = 3
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_ART_EXT = ("jpg", "png", "webp", "gif")


def image_type(data: bytes) -> str | None:
    """The image file type of data, from its first bytes, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def valid_art(digest: object, data: bytes) -> bool:
    return (isinstance(digest, str) and bool(_HASH_RE.match(digest)) and 0 < len(data) <= MAX_ART_BYTES
            and image_type(data) is not None and hashlib.sha256(data).hexdigest() == digest)


def clean_art(value: object) -> dict:
    """A shared sensor's artwork sources: for each of its own artwork paths
    (without ?v=), the image's public address or the hash of its bytes."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, dict] = {}
    sent = 0
    for path, entry in list(value.items())[:MAX_ART_SOURCES + MAX_ART_PER_SENSOR]:
        if not isinstance(path, str) or not isinstance(entry, dict) or not path.startswith(LOCAL_ART):
            continue
        if not _LOCAL_ART_RE.match(path) or "?" in path:
            continue
        source = entry.get("source")
        digest = entry.get("hash")
        if isinstance(source, str) and len(source) <= 2000 and image_allowed(source):
            out[path] = {"source": source}
        elif (isinstance(digest, str) and _HASH_RE.match(digest) and entry.get("ext") in _ART_EXT
              and sent < MAX_ART_PER_SENSOR):
            out[path] = {"hash": digest, "ext": entry["ext"]}
            sent += 1
    return out


def sensor_digest(sensor: dict) -> str:
    """What a sensor holds, leaving out when it was written: a copy with
    the same digest needn't be sent again."""
    content = {k: sensor[k] for k in ("state", "attributes", "art") if k in sensor}
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def parse_have(value: object) -> dict[str, str]:
    """A friend's "have" list: the digest of each sensor they hold, by
    "<player slug>/<object_id>"."""
    if not isinstance(value, dict):
        return {}
    return {
        k: v for k, v in list(value.items())[:MAX_HAVE]
        if isinstance(k, str) and _HAVE_KEY_RE.match(k) and isinstance(v, str) and _HASH_RE.match(v)
    }


def art_hashes(sensor: dict) -> set[str]:
    art = sensor.get("art")
    return {e["hash"] for e in art.values() if "hash" in e} if isinstance(art, dict) else set()


class FriendError(Exception):
    """Something the owner should be told, such as a link that won't work."""


def player_slug(name: str) -> str:
    """A player's name as it appears in topics."""
    return _SLUG_RE.sub("_", name.lower()).strip("_")[:40] or "player"


def is_library(object_id: str) -> bool:
    return object_id.split(".", 1)[-1].startswith("library")


def _clip(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


async def _read_limited(resp: aiohttp.ClientResponse, limit: int) -> bytes | None:
    """A response's body, or None if it's longer than limit."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in resp.content.iter_chunked(8192):
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _names(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    names: list[str] = []
    for item in value[:50]:
        name = _clip(item, MAX_LABEL)
        if name and name not in names:
            names.append(name)
    return names


def image_allowed(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or not _HOST_RE.match(host) or parts.username or parts.password:
        return False
    return any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS)


_HOST_RE = re.compile(r"[a-z0-9.-]+\Z")
# Browsers skip these at the start of an address, and remove tabs and line
# breaks anywhere in one.
_LEADING_IGNORED = "".join(map(chr, range(0x21)))


def _as_browser_reads(text: str) -> str:
    """text as a browser would read it as an address."""
    return re.sub(r"[\t\r\n]", "", text).lstrip(_LEADING_IGNORED).replace("\\", "/")


def _looks_like_address(text: str) -> bool:
    low = text.lstrip().lower()
    return text.startswith("/") or low.startswith(
        ("http:", "https:", "//", "data:", "javascript:", "blob:", "file:", "ftp:", "ws:", "wss:")
    )


def clean_value(value: Any, depth: int = 0) -> Any:
    """A friend's attribute value, with anything not allowed removed.

    Addresses must be images from known game services, or Gaming Status's
    own artwork folders; any other address is removed.
    """
    if depth > MAX_DEPTH:
        return _DROP
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            return _DROP
        plain = _as_browser_reads(value)
        if plain != value and _looks_like_address(plain):
            # An address written so it doesn't look like one here (a line
            # break inside "https:", "\\\\host", ...). Nothing real does this.
            return _DROP
        if _looks_like_address(value):
            if value.startswith(LOCAL_ART):
                return value if _LOCAL_ART_RE.match(value) else _DROP
            return value if image_allowed(value) else _DROP
        return value
    if isinstance(value, list):
        items = (clean_value(v, depth + 1) for v in value[:MAX_LIST])
        return [v for v in items if v is not _DROP]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 100:
                continue
            cleaned = clean_value(item, depth + 1)
            if cleaned is not _DROP:
                out[key] = cleaned
        return out
    return _DROP


def clean_sensor(msg: dict) -> tuple[str, str, dict] | None:
    """(player, object_id, data) from a friend's sensor message, checked
    and cleaned, or None if it isn't acceptable."""
    player = _clip(msg.get("player"), MAX_LABEL)
    object_id = msg.get("object_id")
    data = msg.get("data")
    if not player or not isinstance(object_id, str) or not _OBJECT_RE.match(object_id):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("attributes", {}), dict):
        return None
    state = data.get("state")
    if not isinstance(state, str) or len(state) > 255:
        return None
    attributes = clean_value(data.get("attributes") or {})
    clean = {"state": state, "attributes": attributes}
    for stamp in ("last_changed", "last_updated"):
        if isinstance(data.get(stamp), str) and len(data[stamp]) <= 40:
            clean[stamp] = data[stamp]
    art = clean_art(data.get("art"))
    if art:
        clean["art"] = art
    return player, object_id, clean


def strip_gamertags(value: Any) -> Any:
    """Remove account names (and Discord avatar addresses, which carry the
    Discord account's ID), for a friend who doesn't get gamertags."""
    if isinstance(value, dict):
        return {k: strip_gamertags(v) for k, v in value.items() if not _GAMERTAG_RE.search(str(k))
                and not (isinstance(v, str) and _DISCORD_AVATAR_RE.match(v))}
    if isinstance(value, list):
        return [strip_gamertags(v) for v in value if not (isinstance(v, str) and _DISCORD_AVATAR_RE.match(v))]
    return value


def parse_friend_link(text: object) -> tuple[str, str]:
    """(their Server's address, code) from a pasted friend invite link."""
    if not isinstance(text, str) or "/friend/" not in text:
        raise FriendError("Paste the whole friend invite link, such as https://gaming.example.com/friend/7K4M-2QXP.")
    text = text.strip()
    base, _, rest = text.rpartition("/friend/")
    code = normalize_code(rest)
    try:
        parts = urlsplit(base)
    except ValueError:
        parts = None
    if code is None or parts is None or not parts.hostname or parts.username or parts.password:
        raise FriendError("That isn't a friend invite link. Ask your friend for a new one.")
    if parts.scheme != "https":
        # Plain http only on your own network (for example, for testing).
        host = parts.hostname
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if parts.scheme != "http" or not local:
            raise FriendError("Friend invite links start with https://.")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}", code


def _ws_url(base: str) -> str:
    return ("wss" + base[5:] if base.startswith("https") else "ws" + base[4:]) + WS_PATH


class _Link:
    """One open connection to a friend. Outgoing messages are queued by
    key, so a newer copy of a sensor replaces one not sent yet."""

    def __init__(self, friend_id: str, ws: Any):
        self.friend_id = friend_id
        self.ws = ws
        # A message, or its JSON text when it's encoded once for every friend.
        self._pending: dict[tuple, dict | str] = {}
        self._ready = asyncio.Event()
        self.end_reason: str | None = None
        # Images sent to the friend on this connection, and images the
        # friend's sensors use that this side will accept.
        self.sent_art: set[str] = set()
        # Ordered (a dict), so the oldest are dropped first past the limit.
        self.expected_art: dict[str, None] = {}
        # What the friend already holds (from their accept), by
        # "<player slug>/<object_id>": unchanged sensors aren't sent again.
        self.have: dict[str, str] = {}
        self.warned_full = False

    def queue(self, key: tuple, msg: dict | str) -> None:
        # A newer copy keeps its place, so a sensor stays ahead of the
        # images queued after it.
        self._pending[key] = msg
        self._ready.set()

    async def writer(self) -> None:
        while True:
            await self._ready.wait()
            self._ready.clear()
            while self._pending:
                key = next(iter(self._pending))
                msg = self._pending.pop(key)
                await self.ws.send_str(msg if isinstance(msg, str) else json.dumps(msg, separators=(",", ":")))


class _LocalArt:
    """Images Gaming Status published for its shared sensors, by hash. On
    disk when the Server has a folder for them, so up to MAX_LOCAL_ART
    images don't sit in memory; the broker sends them all again when the
    Server starts, so the folder starts empty."""

    def __init__(self, folder: Path | None):
        self._folder = folder
        self._memory: dict[str, bytes] = {}
        self._hashes: set[str] = set()
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.iterdir():
                if old.is_file():
                    old.unlink(missing_ok=True)

    def __contains__(self, digest: object) -> bool:
        return digest in self._hashes

    def __len__(self) -> int:
        return len(self._hashes)

    def put(self, digest: str, data: bytes) -> None:
        if self._folder is None:
            self._memory[digest] = data
        else:
            (self._folder / digest).write_bytes(data)
        self._hashes.add(digest)

    def get(self, digest: str) -> bytes | None:
        if digest not in self._hashes:
            return None
        if self._folder is None:
            return self._memory.get(digest)
        try:
            return (self._folder / digest).read_bytes()
        except OSError:
            self._hashes.discard(digest)
            return None

    def discard(self, digest: str) -> None:
        if digest not in self._hashes:
            return
        self._hashes.discard(digest)
        if self._folder is None:
            self._memory.pop(digest, None)
        else:
            (self._folder / digest).unlink(missing_ok=True)


class Friends:
    def __init__(self, store: Store, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic, sleep: Callable = asyncio.sleep,
                 pending: PendingLimiter | None = None,
                 http: Callable[[], aiohttp.ClientSession] | None = None,
                 art_folder: Path | None = None):
        self._store = store
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self.pending = pending or PendingLimiter()
        self._http_factory = http
        self._http: aiohttp.ClientSession | None = None
        self._links: dict[str, _Link] = {}
        # Kept across reconnects, so reconnecting doesn't reset a friend's limit.
        self._throttles: dict[str, Throttle] = {}
        self._dialers: dict[str, asyncio.Task] = {}
        # Gaming Status's shared sensors: player -> object_id -> data, and
        # which player and sensor each topic holds.
        self._local: dict[str, dict[str, dict]] = {}
        self._local_topics: dict[str, tuple[str, str]] = {}
        # Images Gaming Status published for shared sensors, by hash.
        self._local_art = _LocalArt(art_folder)
        # Each shared sensor's message, encoded once for all friends:
        # (player, object_id, with gamertags) -> (digest, JSON text).
        self._encoded: dict[tuple[str, str, bool], tuple[str, str]] = {}
        self._warned_local_full = False
        # MQTT messages for ha_link to publish (retained), newest per topic.
        self._outbox: dict[str, bytes] = {}
        self.on_change: Callable[[], None] = lambda: None

    # --- lifecycle --------------------------------------------------------

    def start(self) -> None:
        # Clears not yet published before the last stop.
        for topic in self._store.pending_friend_clears():
            self._outbox.setdefault(topic, b"")
        # Topics left by friends removed while Home Assistant wasn't reachable.
        for friend_id, topic in self._store.orphan_friend_topics():
            self._queue(topic, b"")
            self._store.record_friend_topic(friend_id, topic, False)
        for friend in self._store.friends():
            self._maybe_dial(friend)

    async def close(self) -> None:
        """Close every friend connection at once, waiting at most
        SHUTDOWN_TIMEOUT seconds: a friend that doesn't answer mustn't hold
        up the Server's stop."""
        waiting: list[asyncio.Future] = []
        for task in self._dialers.values():
            task.cancel()
            waiting.append(task)
        for link in list(self._links.values()):
            link.end_reason = "shutdown"
            waiting.append(asyncio.ensure_future(
                link.ws.close(code=aiohttp.WSCloseCode.GOING_AWAY, message=b"shutdown")))
        if waiting:
            await asyncio.wait(waiting, timeout=SHUTDOWN_TIMEOUT)
        if self._http is not None:
            await self._http.close()

    def connected(self, friend_id: str) -> bool:
        return friend_id in self._links

    def _queue(self, topic: str, payload: bytes) -> None:
        """Queue a retained message for the broker. A clear is also stored,
        until it's published (published()), so it survives a restart; a
        newer message for the topic replaces a stored clear."""
        self._outbox[topic] = payload
        if payload:
            self._store.friend_clear_done(topic)
        else:
            self._store.queue_friend_clear(topic)

    def published(self, topic: str, payload: bytes) -> None:
        """The Home Assistant link published this."""
        if not payload and self._outbox.get(topic) is None:
            self._store.friend_clear_done(topic)

    def take_outbox(self) -> list[tuple[str, bytes]]:
        items = list(self._outbox.items())
        self._outbox.clear()
        return items

    def requeue(self, items: list[tuple[str, bytes]]) -> None:
        """Put back messages that couldn't be published, unless newer ones
        for the same topics are already waiting."""
        for topic, payload in items:
            self._outbox.setdefault(topic, payload)

    def _session(self) -> aiohttp.ClientSession:
        if self._http is None:
            self._http = self._http_factory() if self._http_factory else aiohttp.ClientSession()
        return self._http

    # --- what Home Assistant is told -------------------------------------

    def sharing_payload(self) -> bytes:
        names = {p for f in self._store.friends() if not f.paused and not f.ended for p in f.shared}
        return json.dumps({"players": sorted(names, key=str.lower)}).encode()

    def index_payload(self) -> bytes:
        friends = []
        for f in self._store.friends():
            friends.append({
                "ref": f.ref,
                "label": f.label,
                "connected": self.connected(f.id),
                "players": [] if f.ended else [p for p in f.accepted if p in f.offered],
                "libraries": f.libraries,
            })
        return json.dumps({"friends": friends}, sort_keys=True).encode()

    # --- Gaming Status's shared sensors ----------------------------------

    def local_message(self, topic: str, payload: bytes) -> None:
        """A shared sensor from Gaming Status, or its removal (empty)."""
        if not topic.startswith(SHARE_PREFIX):
            return
        if not payload:
            old = self._local_topics.pop(topic, None)
            if old is None:
                return
            player, object_id = old
            self._forget_encoded(player, object_id)
            self._local.get(player, {}).pop(object_id, None)
            if not self._local.get(player):
                self._local.pop(player, None)
            for link, friend in self._granted_links(player, object_id):
                link.queue(("sensor", player, object_id),
                           {"type": "drop_sensor", "player": player, "object_id": object_id})
            return
        if len(payload) > MAX_SENSOR_BYTES:
            _LOG.warning("Not sharing %s: it's larger than %d KiB", topic, MAX_SENSOR_BYTES // 1024)
            return
        try:
            data = load_json(payload)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        player = _clip(data.get("player"), MAX_LABEL)
        object_id = data.get("object_id")
        if not player or not isinstance(object_id, str) or not _OBJECT_RE.match(object_id):
            return
        if topic not in self._local_topics and len(self._local_topics) >= MAX_LOCAL_SENSORS:
            if not self._warned_local_full:
                self._warned_local_full = True
                _LOG.warning("Not sharing more sensors: Gaming Status already shares %d, the most allowed",
                             MAX_LOCAL_SENSORS)
            return
        sensor = {k: data[k] for k in ("state", "attributes", "last_changed", "last_updated") if k in data}
        art = clean_art(data.get("art"))
        if art:
            sensor["art"] = art
        old = self._local_topics.get(topic)
        if old is not None:
            self._forget_encoded(*old)
        self._local_topics[topic] = (player, object_id)
        self._forget_encoded(player, object_id)
        self._local.setdefault(player, {})[object_id] = sensor
        # An unchanged copy (Gaming Status republishes after a restart) isn't
        # sent again: _send_sensor checks what each friend holds.
        for link, friend in self._granted_links(player, object_id):
            self._send_sensor(link, friend, player, object_id, sensor)

    def _granted_links(self, player: str, object_id: str) -> list[tuple[_Link, Friend]]:
        result = []
        for friend_id, link in self._links.items():
            friend = self._store.get_friend(friend_id)
            if friend and self._grants(friend, player, object_id):
                result.append((link, friend))
        return result

    @staticmethod
    def _grants(friend: Friend, player: str, object_id: str | None = None) -> bool:
        """Whether this side sends this player (and sensor) to the friend."""
        if friend.paused or player not in friend.shared or player not in friend.their_accepted:
            return False
        return object_id is None or friend.their_libraries or not is_library(object_id)

    def _forget_encoded(self, player: str, object_id: str) -> None:
        self._encoded.pop((player, object_id, True), None)
        self._encoded.pop((player, object_id, False), None)

    def _sensor_message(self, friend: Friend, player: str, object_id: str, sensor: dict) -> tuple[str, str]:
        """(digest, JSON text) of a sensor's message. It's the same for
        every friend that gets gamertags, and for every one that doesn't, so
        it's worked out once per change, not once per friend."""
        key = (player, object_id, friend.share_gamertags)
        cached = self._encoded.get(key)
        if cached is not None and self._local.get(player, {}).get(object_id) is sensor:
            return cached
        data = sensor if friend.share_gamertags else strip_gamertags(sensor)
        digest = sensor_digest(data)
        text = json.dumps({"type": "sensor", "player": player, "object_id": object_id, "data": data,
                           "digest": digest}, separators=(",", ":"))
        if self._local.get(player, {}).get(object_id) is sensor:
            self._encoded[key] = (digest, text)
        return digest, text

    def _send_sensor(self, link: _Link, friend: Friend, player: str, object_id: str, sensor: dict,
                     force: bool = False) -> None:
        """One sensor to a friend, followed by any images it uses that they
        don't have from this connection yet. (The friend accepts only images
        a sensor it already has names, so the sensor goes first.)"""
        sensor_hash, text = self._sensor_message(friend, player, object_id, sensor)
        key = f"{player_slug(player)}/{object_id}"
        if link.have.get(key) == sensor_hash and not force:
            return  # the friend already has this copy, and its images
        link.have[key] = sensor_hash
        link.queue(("sensor", player, object_id), text)
        for digest in art_hashes(sensor):
            if digest in self._local_art and digest not in link.sent_art:
                image = self._local_art.get(digest)
                if image is None:
                    continue
                link.sent_art.add(digest)
                link.queue(("art", digest), {"type": "art", "hash": digest,
                                             "data": base64.b64encode(image).decode()})

    def _send_all(self, link: _Link, friend: Friend) -> None:
        """Everything this side shares with the friend, except what they
        said they already hold; and removals for what they hold that's no
        longer shared (it went while they weren't connected)."""
        sending: set[str] = set()
        for player in friend.shared:
            if not self._grants(friend, player):
                continue
            for object_id, sensor in self._local.get(player, {}).items():
                if self._grants(friend, player, object_id):
                    sending.add(f"{player_slug(player)}/{object_id}")
                    self._send_sensor(link, friend, player, object_id, sensor)
        for key in [k for k in link.have if k not in sending]:
            slug, object_id = key.split("/", 1)
            del link.have[key]
            link.queue(("sensor", slug, object_id), {"type": "drop_sensor", "player": slug, "object_id": object_id})

    def local_art(self, topic: str, payload: bytes) -> None:
        """An image Gaming Status published for its shared sensors, or its
        removal (empty)."""
        if not topic.startswith(ART_PREFIX):
            return
        digest = topic[len(ART_PREFIX):]
        if not payload:
            self._local_art.discard(digest)
            return
        if not valid_art(digest, payload):
            _LOG.debug("Ignoring artwork %s: not a valid image under %d KiB", topic, MAX_ART_BYTES // 1024)
            return
        if digest not in self._local_art and len(self._local_art) >= MAX_LOCAL_ART:
            return
        self._local_art.put(digest, payload)
        # Sensors that arrived before their image: send it now.
        for friend_id, link in self._links.items():
            friend = self._store.get_friend(friend_id)
            if friend is None or digest in link.sent_art:
                continue
            for player, sensors in self._local.items():
                for object_id, sensor in sensors.items():
                    if digest in art_hashes(sensor) and self._grants(friend, player, object_id):
                        # Again, even if unchanged: the friend accepts only
                        # images named by a sensor sent on this connection.
                        self._send_sensor(link, friend, player, object_id, sensor, force=True)

    # --- links -----------------------------------------------------------

    async def handle(self, request: web.Request, address: str = "") -> web.StreamResponse:
        """A friend's Server connecting to this one (this side invited it)."""
        if not self.pending.acquire(address):
            return busy_response()
        try:
            auth = request.headers.get("Authorization", "")
            key = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else None
            friend = self._store.authenticate_friend(key) if key else None
            if friend is not None and friend.ended:
                friend = None  # they left: the key is no longer good
            # Large messages and compression only once the key checks out.
            trusted = friend is not None and not friend.paused
            ws = web.WebSocketResponse(heartbeat=HEARTBEAT, compress=trusted,
                                       max_msg_size=MAX_MESSAGE if trusted else MAX_HELLO)
            await ws.prepare(request)
            try:
                raw = await asyncio.wait_for(ws.receive(), HELLO_TIMEOUT)
                hello = (load_json(raw.data) if raw.type == WSMsgType.TEXT and len(raw.data) <= MAX_HELLO
                         else None)
            except (asyncio.TimeoutError, ValueError):
                hello = None
            if not isinstance(hello, dict) or hello.get("type") != "hello":
                await ws.close(code=CLOSE_PROTOCOL, message=b"no hello")
                return ws
            if hello.get("protocol") != FRIEND_PROTOCOL or key is None:
                await self._refuse(ws, "unsupported_protocol",
                                   "Your friend's Gaming Status Server is a different version. Update both.", CLOSE_PROTOCOL)
                return ws
            if friend is None:
                await self._refuse(ws, "unauthorized", "You're no longer friends on this Server.", CLOSE_UNAUTHORIZED)
                return ws
            if friend.paused:
                await self._refuse(ws, "paused", "Your friend paused sharing with you.", CLOSE_PAUSED)
                return ws
            await ws.send_json({"type": "welcome", "protocol": FRIEND_PROTOCOL, "version": __version__})
        finally:
            self.pending.release(address)
        await self._run(friend.id, ws, hello)
        return ws

    @staticmethod
    async def _refuse(ws: web.WebSocketResponse, code: str, message: str, close_code: int) -> None:
        await ws.send_json({"type": "error", "code": code, "message": message})
        await ws.close(code=close_code, message=code.encode())

    def _maybe_dial(self, friend: Friend, restart: bool = False) -> None:
        """Start connecting to a friend whose invite this side used.
        restart: try again now instead of at the next scheduled attempt."""
        if friend.role != "guest" or friend.paused or friend.ended:
            return
        task = self._dialers.get(friend.id)
        if task is not None and not task.done():
            if not restart or self.connected(friend.id):
                return
            task.cancel()
        self._dialers[friend.id] = asyncio.create_task(self._dial(friend.id))

    async def _dial(self, friend_id: str) -> None:
        """Keep a connection open to a friend whose invite this side used."""
        attempt = 0
        while True:
            friend = self._store.get_friend(friend_id)
            key = self._store.friend_key(friend_id)
            if friend is None or friend.paused or friend.ended or not key or not friend.remote_url:
                return
            close_code = None
            try:
                async with self._session().ws_connect(
                    _ws_url(friend.remote_url), heartbeat=HEARTBEAT, max_msg_size=MAX_MESSAGE, compress=15,
                    timeout=aiohttp.ClientWSTimeout(ws_close=10), autoping=True,
                    headers={"Authorization": f"Bearer {key}"},
                ) as ws:
                    await ws.send_json({"type": "hello", "protocol": FRIEND_PROTOCOL, "version": __version__})
                    raw = await asyncio.wait_for(ws.receive(), HELLO_TIMEOUT)
                    reply = load_json(raw.data) if raw.type == WSMsgType.TEXT else {}
                    if isinstance(reply, dict) and reply.get("type") == "welcome":
                        attempt = 0
                        await self._run(friend_id, ws, reply)
                    elif isinstance(reply, dict) and reply.get("type") == "error":
                        _LOG.info("%s's Server: %s", friend.label, _clip(reply.get("message"), MAX_SHOWN))
                        await ws.receive()  # the close that follows
                    close_code = ws.close_code
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError) as err:
                _LOG.debug("Can't reach %s's Server: %s", friend.label, err)
            if close_code in (CLOSE_UNAUTHORIZED, CLOSE_REMOVED):
                _LOG.info("%s removed you as a friend", friend.label)
                self._ended(friend_id)
                return
            if close_code == CLOSE_PAUSED:
                wait = PAUSED_RETRY_SECONDS
            else:
                wait = RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)]
                attempt += 1
            await self._sleep(wait)

    async def _run(self, friend_id: str, ws: Any, hello: dict) -> None:
        link = _Link(friend_id, ws)
        old = self._links.get(friend_id)
        # Registered before the old connection is closed (which can take up
        # to ws_close seconds): a pause or removal meanwhile finds this one.
        self._links[friend_id] = link
        if old is not None:
            old.end_reason = "replaced"
            await old.ws.close(code=CLOSE_REPLACED, message=b"replaced by a newer connection")
        current = self._store.get_friend(friend_id)
        if current is None or current.paused or current.ended or self._links.get(friend_id) is not link:
            # Paused, removed, or replaced again while the old one closed.
            if self._links.get(friend_id) is link:
                self._links.pop(friend_id, None)
            await ws.close(code=CLOSE_PAUSED if current is not None and current.paused else CLOSE_REMOVED,
                           message=b"ended")
            return
        now = self._clock()
        self._store.friend_seen(friend_id, now)
        self._store.friend_reported(friend_id, their_version=hello.get("version"))
        friend = self._store.get_friend(friend_id)
        _LOG.info("Connected to friend %s", friend.label if friend else friend_id)
        writer = asyncio.create_task(link.writer())
        if friend is not None:
            self._prune_art(friend)
            self._send_settings(link, friend)
        self.on_change()
        throttle = self._throttles.setdefault(friend_id, Throttle(
            self._monotonic(), MESSAGES_PER_SECOND, MESSAGE_BURST, BYTES_PER_SECOND, BYTE_BURST))
        last_seen = now
        try:
            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    if raw.type == WSMsgType.BINARY:
                        await ws.close(code=CLOSE_PROTOCOL, message=b"send JSON text")
                    break
                wait = throttle.delay(len(raw.data), self._monotonic())
                if wait > 0:
                    await self._sleep(wait)
                try:
                    msg = load_json(raw.data)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    if await self._receive(friend_id, link, msg):
                        break
                now = self._clock()
                if now - last_seen >= SEEN_INTERVAL:
                    self._store.friend_seen(friend_id, now)
                    last_seen = now
        finally:
            writer.cancel()
            if self._links.get(friend_id) is link:
                del self._links[friend_id]
            if self._store.get_friend(friend_id):
                self._store.friend_seen(friend_id, self._clock())
            self.on_change()

    def _send_settings(self, link: _Link, friend: Friend) -> None:
        link.queue(("offer",), {"type": "offer", "players": list(friend.shared) if not friend.paused else []})
        prefix = f"{FRIENDS_PREFIX}{friend.ref}/"
        have = {
            topic[len(prefix):]: digest
            # Not one whose images aren't known (from an older version): the
            # friend sends it again, once, which records them.
            for topic, digest in self._store.friend_digests(friend.id).items()
            if topic.startswith(prefix)
        }
        link.queue(("accept",), {"type": "accept", "players": list(friend.accepted), "libraries": friend.libraries,
                                 "have": have})

    async def _receive(self, friend_id: str, link: _Link, msg: dict) -> bool:
        """Handle one message from a friend. True ends the connection."""
        kind = msg.get("type")
        friend = self._store.get_friend(friend_id)
        if friend is None:
            return True
        if kind == "offer":
            self._store.friend_reported(friend_id, offered=_names(msg.get("players")))
            self._prune(friend_id)
            self.on_change()
        elif kind == "accept":
            self._store.friend_reported(friend_id, their_accepted=_names(msg.get("players")),
                                        their_libraries=msg.get("libraries") is not False)
            link.have = parse_have(msg.get("have"))
            friend = self._store.get_friend(friend_id)
            if friend:
                self._send_all(link, friend)
            self.on_change()
        elif kind == "sensor":
            cleaned = clean_sensor(msg)
            if cleaned is None:
                return False
            player, object_id, data = cleaned
            if player not in friend.accepted or player not in friend.offered:
                return False
            if is_library(object_id) and not friend.libraries:
                return False
            topic = self._friend_topic(friend, player, object_id)
            # UTF-8, as Gaming Status writes it, so a sensor that fit there
            # fits here: escaping each accented letter would make it longer.
            body = json.dumps({"player": player, "object_id": object_id, **data},
                              separators=(",", ":"), ensure_ascii=False).encode()
            if len(body) > MAX_SENSOR_BYTES:
                _LOG.warning("Not storing %s's %s from %s: it's larger than %d KiB",
                             player, object_id, friend.label, MAX_SENSOR_BYTES // 1024)
                return False
            prefix = self._friend_topic(friend, player, "")
            if (not self._store.has_friend_topic(friend_id, topic)
                    and self._store.count_friend_topics(friend_id, prefix) >= MAX_SENSORS_PER_PLAYER):
                return False
            if not self._room(friend_id, link, topic, len(body)):
                return False
            declared = msg.get("digest")
            digest = declared if isinstance(declared, str) and _HASH_RE.match(declared) else sensor_digest(data)
            self._queue(topic, body)
            images = art_hashes(data)
            self._store.record_friend_topic(friend_id, topic, True, digest, len(body), images)
            for digest in images:
                link.expected_art.pop(digest, None)
                link.expected_art[digest] = None
            while len(link.expected_art) > MAX_EXPECTED_ART:
                del link.expected_art[next(iter(link.expected_art))]
            self.on_change()
        elif kind == "art":
            # Only images a sensor this side accepted uses, checked to be
            # what the sensor named: an image of the right type and size.
            digest = msg.get("hash")
            if digest not in link.expected_art or not isinstance(msg.get("data"), str):
                return False
            try:
                data_bytes = base64.b64decode(msg["data"], validate=True)
            except (binascii.Error, ValueError):
                return False
            if not valid_art(digest, data_bytes):
                return False
            topic = f"{FRIEND_ART_PREFIX}{friend.ref}/{digest}"
            if (not self._store.has_friend_topic(friend_id, topic)
                    and self._store.count_friend_topics(friend_id, f"{FRIEND_ART_PREFIX}{friend.ref}/")
                    >= MAX_FRIEND_ART):
                return False
            if not self._room(friend_id, link, topic, len(data_bytes)):
                return False
            self._queue(topic, data_bytes)
            self._store.record_friend_topic(friend_id, topic, True, None, len(data_bytes))
            self.on_change()
        elif kind == "drop_sensor":
            player = _clip(msg.get("player"), MAX_LABEL)
            object_id = msg.get("object_id")
            if player and isinstance(object_id, str) and _OBJECT_RE.match(object_id):
                self._clear(friend_id, [self._friend_topic(friend, player, object_id)])
        elif kind == "bye" and msg.get("reason") == "removed":
            _LOG.info("%s removed you as a friend", friend.label)
            link.end_reason = "removed"
            self._ended(friend_id)
            await link.ws.close()
            return True
        return False

    def _room(self, friend_id: str, link: _Link, topic: str, size: int) -> bool:
        """Whether a friend's message fits in what they can store here."""
        if self._store.friend_bytes(friend_id, excluding=topic) + size <= MAX_FRIEND_BYTES:
            return True
        if not link.warned_full:
            link.warned_full = True
            friend = self._store.get_friend(friend_id)
            _LOG.warning("Not storing more from %s: they've reached the %d MiB limit",
                         friend.label if friend else friend_id, MAX_FRIEND_BYTES // (1024 * 1024))
        return False

    @staticmethod
    def _friend_topic(friend: Friend, player: str, object_id: str) -> str:
        return f"{FRIENDS_PREFIX}{friend.ref}/{player_slug(player)}/{object_id}"

    def _clear(self, friend_id: str, topics: list[str]) -> None:
        for topic in topics:
            if self._store.has_friend_topic(friend_id, topic):
                self._queue(topic, b"")
                self._store.record_friend_topic(friend_id, topic, False)
        self.on_change()

    def _prune(self, friend_id: str) -> None:
        """Clear what's no longer received from a friend: players they stopped
        sharing or this side stopped adding, and libraries if turned off."""
        friend = self._store.get_friend(friend_id)
        if friend is None:
            return
        keep = {player_slug(p) for p in friend.accepted if p in friend.offered and not friend.ended}
        stale = []
        for topic in self._store.friend_topics(friend_id):
            if not topic.startswith(FRIENDS_PREFIX):
                continue  # images: cleared when the friend is removed
            parts = topic[len(FRIENDS_PREFIX):].split("/")
            if len(parts) != 3 or parts[1] not in keep or (is_library(parts[2]) and not friend.libraries):
                stale.append(topic)
        self._clear(friend_id, stale)

    def _prune_art(self, friend: Friend) -> None:
        """Clear a friend's images that none of their players' sensors use.

        Only as a connection starts: within one, the friend doesn't send an
        image twice, so one cleared too early (artwork that changes back)
        would stay missing."""
        used = self._store.friend_art_used(friend.id)
        if used is None:
            return  # some sensor's images aren't known yet
        prefix = f"{FRIEND_ART_PREFIX}{friend.ref}/"
        unused = [topic for topic in self._store.friend_topics(friend.id)
                  if topic.startswith(prefix) and topic[len(prefix):] not in used]
        if unused:
            _LOG.debug("Clearing %d unused image(s) from %s", len(unused), friend.label)
            self._clear(friend.id, unused)

    def _ended(self, friend_id: str) -> None:
        """The friend removed this side: stop, and clear what was received."""
        self._store.friend_reported(friend_id, ended="removed")
        self._clear(friend_id, self._store.friend_topics(friend_id))
        self.on_change()

    # --- the owner's actions (admin UI) ----------------------------------

    async def connect(self, link_text: object, label: object) -> Friend:
        """Use a friend's invite link: pair with their Server and connect."""
        base, code = parse_friend_link(link_text)
        name = _clip(label, MAX_LABEL)
        if not name:
            raise FriendError("Enter your friend's name.")
        try:
            async with self._session().post(
                base + PAIR_PATH, json={"code": format_code(code), "version": __version__},
                timeout=aiohttp.ClientTimeout(total=CONNECT_TIMEOUT),
                # The code is for that Server only, not wherever it points.
                allow_redirects=False,
            ) as resp:
                body = await _read_limited(resp, MAX_REPLY)
                status = resp.status
            data = load_json(body) if body is not None else {"message": None}
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as err:
            raise FriendError(f"Couldn't reach your friend's Server at {base}: {err or type(err).__name__}.") from None
        if not isinstance(data, dict):
            data = {}
        if status != 200:
            raise FriendError(_clip(data.get("message"), MAX_SHOWN) or f"Your friend's Server answered {status}.")
        key = data.get("key")
        if not isinstance(key, str) or not key.startswith(FRIEND_KEY_PREFIX) or len(key) > 200:
            raise FriendError("Your friend's Server didn't answer as expected. Update both Servers.")
        friend = self._store.add_guest_friend(name, base, key, self._clock())
        self._maybe_dial(friend)
        self.on_change()
        return friend

    async def _leave(self, friend: Friend) -> None:
        key = self._store.friend_key(friend.id)
        if not key or not friend.remote_url:
            return
        try:
            async with self._session().post(
                friend.remote_url + LEAVE_PATH, json={"key": key},
                timeout=aiohttp.ClientTimeout(total=5), allow_redirects=False,
            ) as resp:
                await _read_limited(resp, MAX_REPLY)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            _LOG.info("Couldn't tell %s's Server; it shows you as not connected", friend.label)

    async def left(self, friend_id: str) -> None:
        """A friend this Server invited removed it while not connected."""
        link = self._links.get(friend_id)
        if link is not None:
            link.end_reason = "removed"
            await link.ws.close(code=CLOSE_REMOVED, message=b"removed")
        self._ended(friend_id)

    def settings_changed(self, before: Friend) -> None:
        """Tell the friend what changed in this side's choices."""
        friend = self._store.get_friend(before.id)
        if friend is None:
            return
        link = self._links.get(friend.id)
        if link is not None:
            if friend.shared != before.shared or friend.accepted != before.accepted or friend.libraries != before.libraries:
                self._send_settings(link, friend)
            if friend.share_gamertags != before.share_gamertags or friend.shared != before.shared:
                self._send_all(link, friend)
        if friend.accepted != before.accepted or friend.libraries != before.libraries:
            self._prune(friend.id)
        self.on_change()

    async def pause(self, friend_id: str) -> None:
        link = self._links.get(friend_id)
        if link is not None:
            link.end_reason = "paused"
            await link.ws.close(code=CLOSE_PAUSED, message=b"paused")
        task = self._dialers.pop(friend_id, None)
        if task:
            task.cancel()
        self.on_change()

    def resume(self, friend_id: str) -> None:
        friend = self._store.get_friend(friend_id)
        if friend:
            self._maybe_dial(friend, restart=True)
        self.on_change()

    async def remove(self, friend_id: str) -> None:
        """Stop being friends: tell their Server, clear what was received
        from them, and forget them."""
        friend = self._store.get_friend(friend_id)
        link = self._links.get(friend_id)
        told = False
        if link is not None:
            link.end_reason = "removed"
            try:
                await link.ws.send_str(json.dumps({"type": "bye", "reason": "removed"}))
                await link.ws.close(code=CLOSE_REMOVED, message=b"removed")
                told = True
            except Exception:  # noqa: BLE001 - leaving anyway
                pass
        if not told and friend is not None and friend.role == "guest" and not friend.ended:
            # Not connected (for example, they paused this side): the host
            # would otherwise never find out, since only this side dials.
            await self._leave(friend)
        task = self._dialers.pop(friend_id, None)
        if task:
            task.cancel()
        for topic in self._store.friend_topics(friend_id):
            self._queue(topic, b"")
        self._store.delete_friend(friend_id)
        self._throttles.pop(friend_id, None)
        self.on_change()
