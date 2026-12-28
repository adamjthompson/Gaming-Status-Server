"""Gaming Status's public page, served from the Server's public port.

The integration builds the page inside Home Assistant: which players are
shown, the privacy filtering, the layout, the theme, the cards script, and
the private-link key check all stay there. The Server only passes a
visitor's request on to Home Assistant over the local network and returns
the answer, so Home Assistant itself never has to be reachable from the
internet. Only the page's own addresses are passed on, only GET, and only
the query parameters they use:

  /gaming_status/public (and its icon, scripts, and avatars)
  /api/gaming_status/public.json
  /local/gaming_status_cache/   cached game artwork (images only)
  /local/gaming_status/         image overrides (images only)
  /api/image_proxy/image.*      gamerpics when gamertags are shown; each
                                URL carries that image's own short-lived token

The rest of Home Assistant, including the rest of /local/, isn't reachable.

Home Assistant counts every request from the Server against one shared
limit, so the Server limits each visitor itself and keeps short-lived
copies of what many visitors fetch alike: the data (30 s, as Home Assistant
caches it), the scripts, icon, and versioned artwork (a day; their addresses
change with each version), other artwork (10 minutes), avatars and
gamerpics (30 s), and the page itself (10 s). Each visitor still gets the
page with a security nonce of their own.

Images have their own, higher limits and their own space for copies: a
library card can show hundreds of covers, and Home Assistant doesn't limit
/local/ itself.

"Not found" is kept too, for 10 seconds. Requests with a key that has never
worked, or for a file that has never been found, may use only part of the
shared limit, so they can't keep out visitors with the right link.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import re
import secrets
import ssl
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import quote, urlencode, urlsplit

import aiohttp
from aiohttp import web

from .ratelimit import bucket

_LOG = logging.getLogger(__name__)

PAGE_PATH = "/gaming_status/public"
JSON_PATH = "/api/gaming_status/public.json"
ICON_PATH = PAGE_PATH + "/icon.png"
SCRIPT_PREFIX = PAGE_PATH + "/script/"
AVATAR_PREFIX = PAGE_PATH + "/avatar/"
LOCAL_FOLDERS = ("/local/gaming_status_cache/", "/local/gaming_status/")
IMAGE_PROXY_PREFIX = "/api/image_proxy/"
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico")
_ENTITY_RE = re.compile(r"^image\.[a-z0-9_]{1,128}$")
# An image opened directly, rather than shown in the page, stays inert.
IMAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"

# The query parameters the page uses: the private-link key, a file's
# version, and a gamerpic's token. Anything else a visitor adds is dropped,
# as is one where the page doesn't use it.
_QUERY_KEYS = ("key", "v", "token")
_VERSION_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
# Artwork's version is when its file changed.
_ART_VERSION_RE = re.compile(r"[0-9]{1,20}\Z")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$")
_PASS_HEADERS = (
    "Content-Type",
    "Cache-Control",
    "Content-Security-Policy",
    "Referrer-Policy",
    "X-Robots-Tag",
    "X-Content-Type-Options",
    "X-Frame-Options",
    "Vary",
)
MAX_BODY = 8 * 1024 * 1024
CACHE_MAX_BYTES = 32 * 1024 * 1024
CACHE_MAX_ENTRIES = 500
# "Not found" answers, which are tiny and easy to cause many of.
MISSING_MAX_BYTES = 1024 * 1024
MISSING_MAX_ENTRIES = 200
TIMEOUT_SECONDS = 15
MISSING_CACHE = 10
PAGE_CACHE = 10
SHORT_CACHE = 30
ARTWORK_CACHE = 10 * 60
LONG_CACHE = 24 * 60 * 60

# Per visitor, as Home Assistant's own page allows.
VISITOR_WINDOW = 60
VISITOR_MAX_REQUESTS = 120
VISITOR_MAX_IMAGES = 1200
# Requests for the page and its data that the cache can't answer go to Home
# Assistant, which allows each address (and it sees only the Server's) 120 a
# minute. Every visitor shares that, so each may cause only a few, and all of
# them together stay under it: random ?key= values can't use it all up.
VISITOR_MAX_MISSES = 30
UPSTREAM_MAX_MISSES = 90
# The part of that for requests that have never worked: a wrong key, or a
# file that isn't there.
UNPROVEN_MAX_MISSES = 45
# Images aren't part of Home Assistant's limit, but reading them still takes
# work, so made-up versions of them are limited for all visitors together.
IMAGE_MAX_MISSES = 3000
# How many keys and addresses that have worked are remembered.
MAX_PROVEN = 1000
# How often the web UI may check whether the page opens without a key.
PROBE_INTERVAL = 60
_NONCE_RE = re.compile(r"'nonce-([A-Za-z0-9_-]{16,})'")


def cache_seconds(path: str, query: dict[str, str]) -> int:
    """How long an answer for this address is kept; 0 for not at all."""
    if path == JSON_PATH or path.startswith((AVATAR_PREFIX, IMAGE_PROXY_PREFIX)):
        return SHORT_CACHE
    if path.startswith(LOCAL_FOLDERS):
        return LONG_CACHE if query.get("v") else ARTWORK_CACHE
    if path == ICON_PATH:
        return LONG_CACHE
    if path.startswith(SCRIPT_PREFIX):
        return LONG_CACHE if query.get("v") else SHORT_CACHE
    if path == PAGE_PATH:
        return PAGE_CACHE
    return 0


def used_query(path: str, query: dict[str, str]) -> dict[str, str]:
    """The query parameters the page uses at this address."""
    if path.startswith(LOCAL_FOLDERS):
        return {"v": query["v"]} if _ART_VERSION_RE.match(query.get("v", "")) else {}
    if path.startswith(IMAGE_PROXY_PREFIX):
        return {k: query[k] for k in ("token",) if k in query}
    used = {k: query[k] for k in ("key",) if k in query}
    if path not in (PAGE_PATH, JSON_PATH) and _VERSION_RE.match(query.get("v", "")):
        used["v"] = query["v"]
    return used


def compressible(content_type: str) -> bool:
    """Whether compressing helps: text does, and photos are compressed
    already."""
    kind = content_type.split(";", 1)[0].strip().lower()
    return kind.startswith("text/") or kind in (
        "application/json", "application/javascript", "application/manifest+json", "image/svg+xml")


def fresh_nonce(headers: dict[str, str], body: bytes) -> tuple[dict[str, str], bytes]:
    """The page with a new script nonce, in its Content-Security-Policy and
    wherever the page uses it, so visitors sharing a kept copy don't share a
    nonce."""
    csp = headers.get("Content-Security-Policy", "")
    match = _NONCE_RE.search(csp)
    if not match:
        return headers, body
    old, new = match.group(1), secrets.token_urlsafe(16)
    return (
        {**headers, "Content-Security-Policy": csp.replace(old, new)},
        body.replace(old.encode(), new.encode()),
    )


def upstream_ssl(base_url: str) -> ssl.SSLContext | bool | None:
    """Certificates are checked, except for Home Assistant's own name on the
    app network, whose certificate (if it has one) is for the owner's public
    domain and can't match; that traffic never leaves the machine."""
    parts = urlsplit(base_url)
    if parts.scheme == "https" and (parts.hostname or "").lower() == "homeassistant":
        return False
    return None


@dataclass
class _Entry:
    status: int
    headers: dict[str, str]
    body: bytes
    expires: float
    # The body compressed, once a visitor has needed it.
    gzipped: bytes | None = None


@dataclass
class ProxyStatus:
    """The last answer from Home Assistant, for the web UI."""
    last_ok: float | None = None
    last_error: str | None = None
    last_error_at: float | None = None
    errors: int = field(default=0)


class VisitorLimiter:
    """At most VISITOR_MAX_REQUESTS a minute from each visitor. A public IPv6
    address counts by its /64, which one home is usually given whole."""

    def __init__(self, window: float = VISITOR_WINDOW, limit: int = VISITOR_MAX_REQUESTS):
        self.window = window
        self.limit = limit
        self._hits: dict[str, tuple[float, int]] = {}
        self._pruned = 0.0

    bucket = staticmethod(bucket)

    def allow(self, address: str, now: float) -> bool:
        if len(self._hits) > 1000 and now - self._pruned > self.window:
            self._hits = {k: v for k, v in self._hits.items() if now - v[0] <= self.window}
            if len(self._hits) > 10000:
                self._hits.clear()
            self._pruned = now
        key = self.bucket(address)
        start, count = self._hits.get(key, (now, 0))
        if now - start > self.window:
            start, count = now, 0
        self._hits[key] = (start, count + 1)
        return count + 1 <= self.limit


class _Copies:
    """Kept answers, dropping the least recently used past a limit."""

    def __init__(self, max_bytes: int, max_entries: int):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._bytes = 0

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, key: str, now: float) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.expires <= now:
            self.drop(key)
            return None
        self._entries.move_to_end(key)
        return entry

    def drop(self, key: str) -> None:
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._bytes -= len(entry.body)

    def keep(self, key: str, entry: _Entry) -> None:
        self.drop(key)
        self._entries[key] = entry
        self._bytes += len(entry.body)
        while self._entries and (self._bytes > self.max_bytes or len(self._entries) > self.max_entries):
            self.drop(next(iter(self._entries)))


class PageProxy:
    def __init__(
        self,
        base_url: str,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ):
        self.base_url = base_url.rstrip("/")
        self.clock = clock
        self.wall_clock = wall_clock
        self.status = ProxyStatus()
        self.limiter = VisitorLimiter()
        self.image_limiter = VisitorLimiter(limit=VISITOR_MAX_IMAGES)
        self.miss_limiter = VisitorLimiter(limit=VISITOR_MAX_MISSES)
        self.upstream_limiter = VisitorLimiter(limit=UPSTREAM_MAX_MISSES)
        self.unproven_limiter = VisitorLimiter(limit=UNPROVEN_MAX_MISSES)
        self.image_miss_limiter = VisitorLimiter(limit=IMAGE_MAX_MISSES)
        # Images apart from the page's own files, so many covers can't push
        # those out.
        self._pages = _Copies(CACHE_MAX_BYTES, CACHE_MAX_ENTRIES)
        self._images = _Copies(CACHE_MAX_BYTES, CACHE_MAX_ENTRIES)
        self._missing = _Copies(MISSING_MAX_BYTES, MISSING_MAX_ENTRIES)
        # Private-link keys, and files opened without one, that have worked.
        self._proven: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._inflight: dict[str, asyncio.Future] = {}
        self._session: aiohttp.ClientSession | None = None
        # Whether Gaming Status's page opens without a private-link key, for
        # the web UI's link to it. None until checked, or if the check failed.
        self.open_without_key: bool | None = None
        self._probed = float("-inf")

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _client(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
                connector=aiohttp.TCPConnector(ssl=upstream_ssl(self.base_url)),
                # Home Assistant answers with the visitor's original request
                # in mind; it must not see cookies or redirects of its own.
                cookie_jar=aiohttp.DummyCookieJar(),
            )
        return self._session

    # -- what has worked before ----------------------------------------------

    @staticmethod
    def _proof(path: str, query: dict[str, str]) -> tuple[str, str] | None:
        """What a request relies on to work: its key, or without one, its
        file. None for the page's fixed addresses without a key, which can't
        be made up."""
        if query.get("key"):
            return ("key", query["key"])
        if path in (PAGE_PATH, JSON_PATH, ICON_PATH) and not query.get("v"):
            return None
        return ("file", path)

    def _learn(self, path: str, query: dict[str, str], status: int) -> None:
        proof = self._proof(path, query)
        if proof is None:
            return
        # Only the data says whether a key is right; other files may open
        # without one.
        if proof[0] == "key" and path != JSON_PATH:
            return
        if status == 200:
            self._proven[proof] = None
            self._proven.move_to_end(proof)
            if len(self._proven) > MAX_PROVEN:
                self._proven.popitem(last=False)
        elif status == 404:
            self._proven.pop(proof, None)

    def _allow_miss(self, path: str, query: dict[str, str], visitor: str | None, image: bool) -> bool:
        """Whether a request may go on to Home Assistant."""
        now = self.clock()
        if image:
            return self.image_miss_limiter.allow("home-assistant", now)
        if visitor is not None and not self.miss_limiter.allow(visitor, now):
            return False
        proof = self._proof(path, query)
        if proof is not None and proof not in self._proven and not self.unproven_limiter.allow("home-assistant", now):
            return False
        return self.upstream_limiter.allow("home-assistant", now)

    # -- requests ------------------------------------------------------------

    async def get(self, path: str, query: dict[str, str], visitor: str | None = None,
                  image: bool = False) -> _Entry:
        """Home Assistant's answer for one of the page's addresses. Raises
        _Busy if it isn't cached and the page's share of Home Assistant's
        request limit (or this visitor's part of it) is used up."""
        query = used_query(path, query)
        qs = urlencode([(k, query[k]) for k in _QUERY_KEYS if k in query])
        key = f"{path}?{qs}"
        keep = cache_seconds(path, query)
        copies = self._images if image else self._pages
        if keep:
            now = self.clock()
            hit = copies.get(key, now) or self._missing.get(key, now)
            if hit is not None:
                return hit
            # Visitors arriving together share one request to Home Assistant.
            pending = self._inflight.get(key)
            if pending is not None:
                return await asyncio.shield(pending)
        if not self._allow_miss(path, query, visitor, image):
            raise _Busy()
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        if keep:
            self._inflight[key] = future
        try:
            entry = await self._fetch(path, qs, keep)
            self._learn(path, query, entry.status)
            if keep and entry.status == 200:
                copies.keep(key, entry)
            elif keep and entry.status == 404:
                entry.expires = self.clock() + MISSING_CACHE
                self._missing.keep(key, entry)
            future.set_result(entry)
            return entry
        except BaseException as err:
            future.set_exception(err)
            # Nobody else may be waiting; don't warn about an unread error.
            future.exception()
            raise
        finally:
            if keep:
                self._inflight.pop(key, None)

    async def _fetch(self, path: str, qs: str, keep: int) -> _Entry:
        url = self.base_url + quote(path) + (f"?{qs}" if qs else "")
        try:
            async with self._client().get(url, allow_redirects=False) as resp:
                if resp.content_length is not None and resp.content_length > MAX_BODY:
                    raise _TooLarge()
                chunks: list[bytes] = []
                size = 0
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    size += len(chunk)
                    if size > MAX_BODY:
                        raise _TooLarge()
                    chunks.append(chunk)
                body = b"".join(chunks)
                headers = {h: resp.headers[h] for h in _PASS_HEADERS if h in resp.headers}
                status = resp.status
        except _TooLarge:
            self._failed("Home Assistant sent more than 8 MB for one request.")
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
            self._failed(_describe(err, self.base_url))
            raise _Unreachable() from err
        if 300 <= status < 400:
            # The page never redirects; a redirect means the address points
            # at something else, such as a login page.
            self._failed(f"Home Assistant answered with a redirect (HTTP {status}).")
            raise _Unreachable()
        self.status.last_ok = self.wall_clock()
        return _Entry(status, headers, body, self.clock() + keep)

    async def probe(self) -> None:
        """Checks, at most once a minute, whether the page's data opens
        without a key. Home Assistant answers "Not found" alike when the page
        is off, nobody is shown on it, or it needs its key."""
        now = self.clock()
        if now - self._probed < PROBE_INTERVAL:
            return
        self._probed = now
        try:
            entry = await self.get(JSON_PATH, {})
        except (_Unreachable, _TooLarge, _Busy):
            return
        if entry.status in (200, 404):
            self.open_without_key = entry.status == 200

    def _failed(self, message: str) -> None:
        self.status.errors += 1
        self.status.last_error = message
        self.status.last_error_at = self.wall_clock()
        _LOG.warning("Public page: %s", message)

    def status_json(self) -> dict:
        s = self.status
        # An error counts only if nothing has worked since.
        failing = s.last_error_at is not None and (s.last_ok is None or s.last_error_at > s.last_ok)
        return {
            "enabled": True,
            "home_assistant_url": self.base_url,
            "last_ok": s.last_ok,
            "error": s.last_error if failing else None,
            "error_at": s.last_error_at if failing else None,
            "open_without_key": self.open_without_key,
        }


class _TooLarge(Exception):
    pass


class _Busy(Exception):
    pass


class _Unreachable(Exception):
    pass


def _describe(err: BaseException, base_url: str) -> str:
    if isinstance(err, asyncio.TimeoutError):
        return f"Home Assistant didn't answer at {base_url} within {TIMEOUT_SECONDS} s."
    return f"Couldn't reach Home Assistant at {base_url}: {err or type(err).__name__}"


def add_routes(
    app: web.Application,
    proxy: PageProxy,
    address_of: Callable[[web.Request], str],
) -> None:
    """The page's addresses on the public port, the same as in Home
    Assistant, so the page's own relative links keep working."""

    async def handle(request: web.Request, path: str) -> web.Response:
        image = path.startswith(LOCAL_FOLDERS + (IMAGE_PROXY_PREFIX,))
        limiter = proxy.image_limiter if image else proxy.limiter
        if not limiter.allow(address_of(request), proxy.clock()):
            return web.Response(status=429, text="Too many requests", headers={"Retry-After": "60"})
        query = {k: request.query[k][:256] for k in _QUERY_KEYS if k in request.query}
        try:
            entry = await proxy.get(path, query, address_of(request), image)
        except _Busy:
            return web.Response(
                status=503,
                text="The page is busy. Try again in a minute.",
                headers={"Cache-Control": "no-store", "Retry-After": "60"},
            )
        except (_Unreachable, _TooLarge):
            return web.Response(
                status=502,
                text="The page isn't available right now. Try again in a minute.",
                headers={"Cache-Control": "no-store", "Retry-After": "60"},
            )
        headers, body = dict(entry.headers), entry.body
        if image:
            headers["Content-Security-Policy"] = IMAGE_CSP
            headers["X-Content-Type-Options"] = "nosniff"
        elif path == PAGE_PATH:
            headers, body = fresh_nonce(headers, body)
        if len(body) <= 1024 or not compressible(headers.get("Content-Type", "")):
            return web.Response(status=entry.status, body=body, headers=headers)
        if body is entry.body and "gzip" in request.headers.get("Accept-Encoding", "").lower():
            # The same for everyone, so it's compressed once and kept with
            # the answer. (The page itself has a nonce for each visitor.)
            if entry.gzipped is None:
                entry.gzipped = await asyncio.to_thread(gzip.compress, body, 6)
            headers["Content-Encoding"] = "gzip"
            vary = headers.get("Vary")
            if "accept-encoding" not in (vary or "").lower():
                headers["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
            return web.Response(status=entry.status, body=entry.gzipped, headers=headers)
        response = web.Response(status=entry.status, body=body, headers=headers)
        # Follows the visitor's Accept-Encoding.
        response.enable_compression()
        return response

    def segment(prefix: str):
        async def handler(request: web.Request) -> web.Response:
            name = request.match_info["name"]
            if not _SEGMENT_RE.match(name):
                return web.Response(status=404, text="Not found")
            return await handle(request, prefix + name)
        return handler

    def fixed(path: str):
        async def handler(request: web.Request) -> web.Response:
            return await handle(request, path)
        return handler

    app.router.add_get(PAGE_PATH, fixed(PAGE_PATH))
    app.router.add_get(JSON_PATH, fixed(JSON_PATH))
    app.router.add_get(ICON_PATH, fixed(ICON_PATH))
    app.router.add_get(SCRIPT_PREFIX + "{name}", segment(SCRIPT_PREFIX))
    app.router.add_get(AVATAR_PREFIX + "{name}", segment(AVATAR_PREFIX))

    def local(folder: str):
        async def handler(request: web.Request) -> web.Response:
            parts = request.match_info["tail"].split("/")
            if (
                len(parts) > 6
                or not all(_SEGMENT_RE.match(p) for p in parts)
                or not parts[-1].lower().endswith(IMAGE_TYPES)
            ):
                return web.Response(status=404, text="Not found")
            return await handle(request, folder + "/".join(parts))
        return handler

    for folder in LOCAL_FOLDERS:
        app.router.add_get(folder + "{tail:.+}", local(folder))

    async def gamerpic(request: web.Request) -> web.Response:
        entity = request.match_info["entity"]
        if not _ENTITY_RE.match(entity) or "token" not in request.query:
            return web.Response(status=404, text="Not found")
        return await handle(request, IMAGE_PROXY_PREFIX + entity)

    app.router.add_get(IMAGE_PROXY_PREFIX + "{entity}", gamerpic)
