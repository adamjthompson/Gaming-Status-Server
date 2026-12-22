"""The public listener: the only part of the Server a tunnel should expose.

  GET  /                  the public page, when it's on (a redirect that
                          keeps its key); otherwise just the Server's name
  GET  /pair/<code>       what an invite link opens in a browser
  POST /api/v1/pair       exchange an invite code for a device token
  GET  /api/v1/agent      the Agent WebSocket (relay.py)
  GET  /friend/<code>     what a friend invite link opens in a browser
  POST /api/v1/friend/pair
  POST /api/v1/friend/leave
                          exchange a friend invite code for a friend key
  GET  /api/v1/friend     a friend's Server's WebSocket (friends.py)
  GET  /healthz           for tunnels and monitoring
  GET  /gaming_status/public and its files
                          Gaming Status's public page, from Home Assistant,
                          when it's switched on (page_proxy.py)

The admin UI is never served here.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import time
from urllib.parse import urlencode
from typing import TYPE_CHECKING, Callable

from aiohttp import web

from . import PROTOCOL_VERSION
from . import page_proxy
from .friends import FRIEND_PROTOCOL
from .ratelimit import FailureLimiter, PendingLimiter, busy_response
from .relay import Relay
from .store import PairingError, Store, device_profile

if TYPE_CHECKING:
    from .friends import Friends

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}

_PAIR_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gaming Status Server invite</title>
<style>body{{font-family:system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1rem;line-height:1.5}}
code{{font-size:1.4rem;letter-spacing:.1em}}</style></head>
<body><h1>Gaming Status Server invite</h1>
<p>This link connects Gaming Status Agent or Gaming Status for Decky to a Gaming Status Server.</p>
<ol><li>Open Gaming Status Agent and choose <b>Connect to Gaming Status Server</b>.</li>
<li>Paste this page's address, or enter the server address and the code <code>{code}</code>.</li></ol>
<p>Invite codes work once and expire. If this one doesn't work, ask for a new one.</p>
</body></html>
"""


_FRIEND_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gaming Status Server friend invite</title>
<style>body{{font-family:system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1rem;line-height:1.5}}
code{{font-size:1.4rem;letter-spacing:.1em}}</style></head>
<body><h1>Gaming Status Server friend invite</h1>
<p>This link lets your Gaming Status Server share players with a friend's.</p>
<ol><li>Open Gaming Status Server's web UI in Home Assistant.</li>
<li>Under <b>Friends → Add a friend</b>, paste this page's address under <b>Use an invite you received</b>,
enter your friend's name, and select <b>Connect</b>.</li></ol>
<p>Invite links work once and expire. If this one doesn't work, ask for a new one.</p>
</body></html>
"""


PROXY_HEADERS = ("cloudflare", "x_forwarded_for", "none")


def client_address(request: web.Request, proxy_header: str = "cloudflare") -> str:
    """The address to rate-limit by.

    Behind a tunnel or reverse proxy every request comes from the proxy, so
    the address it forwards is used instead. Only the header that proxy sets
    is read, since a visitor can send any header and only the proxy
    overwrites its own, and only when the request came from a private or
    local address, where such a proxy would run:

    - cloudflare: CF-Connecting-IP (Cloudflare Tunnel).
    - x_forwarded_for: the last X-Forwarded-For entry, the one the nearest
      proxy added (Tailscale Funnel, nginx, Caddy, Traefik, and others).
    - none: the connecting address (no proxy in front).
    """
    peer = request.remote or ""
    if proxy_header == "none":
        return peer
    try:
        local = ipaddress.ip_address(peer.split("%", 1)[0])
        trusted = local.is_private or local.is_loopback
    except ValueError:
        trusted = False
    if trusted:
        if proxy_header == "x_forwarded_for":
            forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        else:
            forwarded = request.headers.get("CF-Connecting-IP", "").strip()
        if forwarded:
            return forwarded
    return peer


@web.middleware
async def _headers(request: web.Request, handler):
    response = await handler(request)
    if not response.prepared:
        # A response that sets its own (the public page's, from Home
        # Assistant) keeps them.
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
    return response


# How long a request body may take to arrive: a body trickled in slowly
# would otherwise hold a pairing slot indefinitely.
BODY_TIMEOUT = 10


async def _read_json(request: web.Request) -> object:
    """The request's JSON body, None if it isn't JSON. Raises
    asyncio.TimeoutError if it doesn't arrive in time."""
    try:
        return await asyncio.wait_for(request.json(), BODY_TIMEOUT)
    except ValueError:
        return None


def _too_slow() -> web.Response:
    return web.json_response({"error": "timeout", "message": "The request took too long to arrive."}, status=408)


def create_public_app(
    store: Store,
    relay: Relay,
    approve_required: Callable[[], bool],
    limiter: FailureLimiter | None = None,
    clock: Callable[[], float] = time.time,
    proxy_header: str = "cloudflare",
    page: page_proxy.PageProxy | None = None,
    on_paired: Callable[[], None] | None = None,
    friends: "Friends | None" = None,
    pair_pending: PendingLimiter | None = None,
) -> web.Application:
    # Each kind of wrong code has its own budget, so filling one (for example
    # with made-up friend codes) doesn't lock out device pairing.
    limiter = limiter or FailureLimiter()
    friend_limiter = FailureLimiter()
    leave_limiter = FailureLimiter()
    # Pairing and leave requests have their own slots, so they can't use up
    # the ones devices and friends reconnect with (and the other way round).
    pair_pending = pair_pending or PendingLimiter()
    app = web.Application(client_max_size=64 * 1024, middlewares=[_headers])

    async def index(request: web.Request) -> web.Response:
        if page is not None:
            # A short address to share. Only the page's private-link key is
            # carried over. Temporary (302), so browsers don't remember it
            # if the page is turned off.
            target = page_proxy.PAGE_PATH
            if "key" in request.query:
                target += "?" + urlencode({"key": request.query["key"][:256]})
            return web.Response(status=302, headers={"Location": target})
        return web.Response(text="Gaming Status Server\n")

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def pair_page(request: web.Request) -> web.Response:
        # Doesn't check the code: the page reads the same for any code, so it
        # can't be used to test which codes exist.
        code = html.escape(request.match_info["code"][:20])
        return web.Response(text=_PAIR_PAGE.format(code=code), content_type="text/html")

    async def pair(request: web.Request) -> web.Response:
        address = client_address(request, proxy_header)
        if not pair_pending.acquire(address):
            return busy_response()
        try:
            return await _pair(request, address)
        except asyncio.TimeoutError:
            return _too_slow()
        finally:
            pair_pending.release(address)

    async def _pair(request: web.Request, address: str) -> web.Response:
        now = clock()
        wait = limiter.retry_after(address, now)
        if wait:
            return web.json_response(
                {"error": "too_many_attempts", "message": "Too many wrong codes. Try again later."},
                status=429,
                headers={"Retry-After": str(wait)},
            )
        if request.content_type != "application/json":
            return web.json_response({"error": "bad_request", "message": "Send JSON."}, status=415)
        body = await _read_json(request)
        if body is None:
            return web.json_response({"error": "bad_request", "message": "That isn't valid JSON."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request", "message": "Send a JSON object."}, status=400)
        device_info = body.get("device") if isinstance(body.get("device"), dict) else {}
        try:
            invite = store.check_invite(body.get("code"), device_info, now)
            # A device pairing under the name of a sensor Home Assistant
            # already has would take that sensor over: a household computer
            # switching to the Server, or someone else claiming its name.
            # Unless the invite's creator fixed that name, the owner decides.
            takes_over = await relay.sensor_exists(device_profile(device_info))
            needs_approval = approve_required() or (takes_over and not invite.profile)
            device, token = store.redeem(body.get("code"), device_info, needs_approval, now, takes_over)
        except PairingError as err:
            if err.code == "invalid_code":
                limiter.record_failure(address, now)
            return web.json_response({"error": err.code, "message": str(err)}, status=err.status)
        if on_paired:
            on_paired()
        return web.json_response({
            "protocol": PROTOCOL_VERSION,
            "token": token,
            "device": {
                "id": device.id,
                "label": device.label,
                "profile": device.profile,
                "approved": device.approved,
            },
            "websocket": "/api/v1/agent",
        })

    app.router.add_get("/", index)
    app.router.add_get("/healthz", health)
    app.router.add_get("/pair/{code}", pair_page)
    app.router.add_post("/api/v1/pair", pair)
    async def agent(request: web.Request) -> web.StreamResponse:
        return await relay.handle(request, client_address(request, proxy_header))

    app.router.add_get("/api/v1/agent", agent)

    if friends is not None:
        async def friend_page(request: web.Request) -> web.Response:
            # The same for any code, like the device invite page.
            return web.Response(text=_FRIEND_PAGE.format(), content_type="text/html")

        async def friend_pair(request: web.Request) -> web.Response:
            address = client_address(request, proxy_header)
            if not pair_pending.acquire(address):
                return busy_response()
            try:
                now = clock()
                wait = friend_limiter.retry_after(address, now)
                if wait:
                    return web.json_response(
                        {"error": "too_many_attempts", "message": "Too many wrong codes. Try again later."},
                        status=429, headers={"Retry-After": str(wait)},
                    )
                if request.content_type != "application/json":
                    return web.json_response({"error": "bad_request", "message": "Send JSON."}, status=415)
                try:
                    body = await _read_json(request)
                except asyncio.TimeoutError:
                    return _too_slow()
                if not isinstance(body, dict):
                    return web.json_response({"error": "bad_request", "message": "Send a JSON object."}, status=400)
                try:
                    friend, key = store.redeem_friend_invite(body.get("code"), now)
                except PairingError as err:
                    friend_limiter.record_failure(address, now)
                    return web.json_response(
                        {"error": err.code, "message": "That friend invite isn't valid. Invites work once and "
                         "expire; ask your friend for a new one."}, status=err.status)
                friends.on_change()
                return web.json_response({"protocol": FRIEND_PROTOCOL, "key": key, "websocket": "/api/v1/friend"})
            finally:
                pair_pending.release(address)

        async def friend_ws(request: web.Request) -> web.StreamResponse:
            return await friends.handle(request, client_address(request, proxy_header))

        app.router.add_get("/friend/{code}", friend_page)
        app.router.add_post("/api/v1/friend/pair", friend_pair)
        app.router.add_get("/api/v1/friend", friend_ws)

        async def friend_leave(request: web.Request) -> web.Response:
            # A friend's Server (the one that used this Server's invite)
            # removed this Server while their link was down.
            address = client_address(request, proxy_header)
            if not pair_pending.acquire(address):
                return busy_response()
            try:
                now = clock()
                wait = leave_limiter.retry_after(address, now)
                if wait:
                    return web.json_response({"error": "too_many_attempts"}, status=429,
                                             headers={"Retry-After": str(wait)})
                try:
                    body = await _read_json(request)
                except asyncio.TimeoutError:
                    return _too_slow()
                friend = store.authenticate_friend(body.get("key") if isinstance(body, dict) else None)
                if friend is None:
                    leave_limiter.record_failure(address, now)
                    return web.json_response({"error": "unknown_friend"}, status=404)
                if not friend.ended:
                    await friends.left(friend.id)
                return web.json_response({"ok": True})
            finally:
                pair_pending.release(address)

        app.router.add_post("/api/v1/friend/leave", friend_leave)
    if page is not None:
        page_proxy.add_routes(app, page, lambda request: client_address(request, proxy_header))
    return app
