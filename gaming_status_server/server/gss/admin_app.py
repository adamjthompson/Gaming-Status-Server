"""The admin listener: invites and devices.

Under Home Assistant it's only reachable through ingress, which handles
login. As a plain container it should only be published on localhost (see
docker-compose.example.yml), with ADMIN_PASSWORD set if it isn't. Never
point a tunnel at it.
"""

from __future__ import annotations

import base64
import binascii
import asyncio
import hmac
import ipaddress
import re
import socket
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

import segno
from aiohttp import web

from . import __version__
from .codes import format_code
from .config import Settings
from .jsonutil import load_json
from .ratelimit import FailureLimiter
from .relay import Relay
from .store import Device, Friend, FriendInvite, Invite, Store

if TYPE_CHECKING:
    from .friends import Friends
    from .ha_link import HomeAssistantLink
    from .page_proxy import PageProxy

_STATIC = Path(__file__).parent / "admin"
_PROFILE = re.compile(r"[a-z0-9_]{1,100}")

_NO_PUBLIC_URL = "Set the Server's public URL first: your friend's Server connects to it."
# How long an invite works, in hours.
DEFAULT_INVITE_HOURS = 24
MAX_INVITE_HOURS = 168
_BAD_HOURS = f"Expiration must be a whole number of hours from 1 to {MAX_INVITE_HOURS}."

# What an Agent's diagnostics error codes mean, for the web UI.
_DIAGNOSTICS_ERRORS = {
    "turned_off": "Remote diagnostics is turned off on this computer: Allow Remote Diagnostics in "
                  "Gaming Status Agent, or in the Steam Deck plugin's settings.",
    "busy": "This computer sent a report less than 30 seconds ago, or is still preparing one. "
            "Try again in a moment.",
}
_NO_ANSWER = ("No answer. The Agent may be older than Gaming Status Agent 2026.12.9 (Windows 1.7.4, "
              "Linux 1.4.4) or its Steam Deck plugin 0.3.4, or it may have just disconnected.")

_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; frame-ancestors 'self'"
)


def host_allowed(host_header: str | None, extra_hosts: tuple[str, ...]) -> bool:
    """Whether a request's Host names this machine.

    Blocks DNS rebinding: a page on another site can point its own domain at
    a local address and call this UI from the visitor's browser, but the
    browser still sends that domain as the Host.
    """
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return False
        host = host[1:end]
    else:
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    host = host.rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if host == "localhost" or host.endswith(".localhost"):
        return True
    own = socket.gethostname().lower()
    if host in (own, f"{own}.local"):
        return True
    return host in extra_hosts


def _invite_hours(body: dict) -> int | None:
    """The hours a new invite lasts, or None if they aren't valid."""
    hours = body.get("hours", DEFAULT_INVITE_HOURS)
    if type(hours) is not int or not 1 <= hours <= MAX_INVITE_HOURS:
        return None
    return hours


def _password_ok(header: str, password: str) -> bool:
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    supplied = decoded.split(":", 1)[1] if ":" in decoded else ""
    return hmac.compare_digest(supplied.encode(), password.encode())


def create_admin_app(
    settings: Settings,
    store: Store,
    relay: Relay,
    clock: Callable[[], float] = time.time,
    page: "PageProxy | None" = None,
    link: "HomeAssistantLink | None" = None,
    friends: "Friends | None" = None,
) -> web.Application:
    wrong_passwords = FailureLimiter()

    @web.middleware
    async def guard(request: web.Request, handler):
        peer = (request.remote or "").removeprefix("::ffff:")
        if settings.admin_allowed_clients and peer not in settings.admin_allowed_clients:
            raise web.HTTPForbidden()
        if settings.admin_allowed_hosts is not None and not host_allowed(
            request.headers.get("Host"), settings.admin_allowed_hosts
        ):
            raise web.HTTPForbidden(text="This address is not allowed. Add its name to ADMIN_ALLOWED_HOSTS.\n")
        if settings.admin_password:
            now = clock()
            wait = wrong_passwords.retry_after(peer, now)
            if wait:
                # Even the right password, or guessing could simply go on.
                raise web.HTTPTooManyRequests(
                    text="Too many wrong passwords. Try again later.\n", headers={"Retry-After": str(wait)})
            supplied = request.headers.get("Authorization", "")
            if not _password_ok(supplied, settings.admin_password):
                if supplied:  # a browser's first request has none
                    wrong_passwords.record_failure(peer, now)
                raise web.HTTPUnauthorized(headers={"WWW-Authenticate": 'Basic realm="Gaming Status Server"'})
        if request.method == "POST" and request.content_type != "application/json":
            # A plain cross-site form post can't send JSON.
            raise web.HTTPUnsupportedMediaType(text="Expected JSON")
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app = web.Application(client_max_size=64 * 1024, middlewares=[guard])

    agents = link.agents if link else None

    def device_json(device: Device) -> dict:
        online = relay.online(device.id)
        # Its sensor and update entity, as seen on the broker.
        record = agents.get(device.profile) if agents else None
        return {
            "id": device.id,
            "label": device.label,
            "profile": device.profile,
            "agent": device.agent,
            "version": device.version,
            "created_at": device.created_at,
            "last_seen": device.last_seen,
            "approved": device.approved,
            "revoked": device.revoked,
            "takes_over": device.takes_over,
            "paused": device.paused,
            "revoked_at": device.revoked_at,
            "player": device.player,
            "online": online,
            # Paired, but reporting straight to the broker for now.
            "reporting_over_mqtt": agents is not None and agents.over_mqtt(device, online),
            # From its update entity on the broker; None until seen.
            "update": record.update_json() if record else None,
        }

    def mqtt_agents_json(devices: list[Device]) -> list[dict]:
        """The Agents on the broker, with the paired devices that report
        there for now."""
        paired = {d.profile for d in devices if not d.revoked}
        through_server = {d.profile for d in devices
                          if not d.revoked and not agents.over_mqtt(d, relay.online(d.id))}
        return [{**a, "paired": a["profile"] in paired} for a in agents.as_json(through_server)]

    def invite_json(invite: Invite) -> dict:
        return {"id": invite.id, "label": invite.label, "created_at": invite.created_at,
                "expires_at": invite.expires_at, "profile": invite.profile,
                "player": invite.player, "new_player": invite.new_player,
                "needs_approval": invite.needs_approval,
                "has_code": store.open_code(invite.id, clock()) is not None}

    # The two answers with an invite's code in them. They're sent only when
    # the owner creates an invite or asks to see one, never with the status.

    def invite_answer(invite: Invite, code: str) -> web.Response:
        shown = format_code(code)
        link = f"{settings.public_url}/pair/{shown}" if settings.public_url else None
        qr_svg = segno.make(link, error="m").svg_inline(scale=5, dark="#111", light="#fff") if link else None
        return web.json_response({"invite": invite_json(invite), "code": shown, "link": link, "qr_svg": qr_svg})

    def friend_invite_answer(invite: FriendInvite, code: str) -> web.Response:
        shown = format_code(code)
        return web.json_response({"invite": friend_invite_json(invite), "code": shown,
                                  "link": f"{settings.public_url}/friend/{shown}"})

    def friend_json(f: Friend, self_links: dict[str, str]) -> dict:
        return {
            "id": f.id,
            "label": f.label,
            "role": f.role,
            "remote_url": f.remote_url,
            "connected": friends.connected(f.id) if friends else False,
            "last_seen": f.last_seen,
            "their_version": f.their_version,
            "shared": list(f.shared),
            "share_gamertags": f.share_gamertags,
            "accepted": list(f.accepted),
            "libraries": f.libraries,
            "offered": list(f.offered),
            # Offered players the owner hasn't seen yet.
            "new": [p for p in f.offered if p not in f.known and p not in f.accepted],
            "their_accepted": list(f.their_accepted),
            "their_libraries": f.their_libraries,
            "paused": f.paused,
            "ended": f.ended,
            # The other end's id when this is a link to this same Server.
            "self_link": self_links.get(f.id),
        }

    def friends_json() -> list[dict]:
        self_links = store.self_links()
        return [friend_json(f, self_links) for f in store.friends()]

    def friend_invite_json(i: FriendInvite) -> dict:
        return {"id": i.id, "label": i.label, "created_at": i.created_at, "expires_at": i.expires_at,
                "has_code": store.open_code(i.id, clock()) is not None}

    def status() -> dict:
        devices = store.devices()
        return {
            "server": {
                "version": __version__,
                "mode": settings.mode,
                "public_url": settings.public_url,
            },
            "public_page": page.status_json() if page else {"enabled": False},
            # Gaming Status's players for the invite form; None until Gaming
            # Status has reported them (older versions don't).
            "players": link.players if link else None,
            "devices": [device_json(d) for d in devices],
            # Agents reporting to the broker directly; None without the
            # Home Assistant link.
            "mqtt_agents": mqtt_agents_json(devices) if agents else None,
            "broker_connected": link.connected if link else None,
            "invites": [invite_json(i) for i in store.active_invites(clock())],
            "friends": friends_json() if friends else None,
            "friend_invites": [friend_invite_json(i) for i in store.active_friend_invites(clock())] if friends else [],
        }

    async def read_json(request: web.Request) -> dict:
        try:
            body = await request.json(loads=load_json)
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid JSON") from None
        return body if isinstance(body, dict) else {}

    async def index(request: web.Request) -> web.Response:
        return web.Response(
            body=(_STATIC / "index.html").read_bytes(),
            content_type="text/html",
            charset="utf-8",
            headers={"Content-Security-Policy": _CSP},
        )

    async def get_status(request: web.Request) -> web.Response:
        if page is not None:
            await page.probe()
        return web.json_response(status())

    async def create_invite(request: web.Request) -> web.Response:
        body = await read_json(request)
        hours = _invite_hours(body)
        if hours is None:
            return web.json_response({"error": _BAD_HOURS}, status=400)
        invite, code = store.create_invite(str(body.get("label") or ""), hours, clock(),
                                           str(body.get("device_name") or ""),
                                           str(body.get("player") or ""), body.get("new_player") is True,
                                           needs_approval=body.get("needs_approval") is True)
        return invite_answer(invite, code)

    async def show_code(request: web.Request) -> web.Response:
        """Shows an open invite's code again, or gives the invite a new one."""
        invite_id = request.match_info["id"]
        new = request.match_info["action"] == "new-code"
        friend = request.path.startswith("/api/friends/")
        if friend and not settings.public_url:
            return web.json_response({"error": _NO_PUBLIC_URL}, status=400)
        now = clock()
        code = store.replace_code(invite_id, now, friend=friend) if new else store.open_code(invite_id, now)
        if friend:
            friend_invite = next((i for i in store.active_friend_invites(now) if i.id == invite_id), None)
            if friend_invite and code:
                return friend_invite_answer(friend_invite, code)
            still_open = friend_invite is not None
        else:
            invite = next((i for i in store.active_invites(now) if i.id == invite_id), None)
            if invite and code:
                return invite_answer(invite, code)
            still_open = invite is not None
        return web.json_response(
            {"error": "The Server restarted since this invite was created, so it no longer has the code. "
                      "Select New Code to replace it." if still_open
             else "This invite has already been used or has expired."}, status=409)

    async def set_invite_approval(request: web.Request) -> web.Response:
        needs_approval = (await read_json(request)).get("needs_approval")
        if not isinstance(needs_approval, bool):
            return web.json_response({"error": "Choose whether the invite requires approval."}, status=400)
        if not store.set_invite_approval(request.match_info["id"], needs_approval, clock()):
            return web.json_response(
                {"error": "This invite has already been used or has expired, so it can't be changed."}, status=409)
        return web.json_response(status())

    async def delete_invite(request: web.Request) -> web.Response:
        store.delete_invite(request.match_info["id"])
        return web.json_response(status())

    async def device_action(request: web.Request) -> web.Response:
        device_id = request.match_info["id"]
        action = request.match_info["action"]
        if store.get_device(device_id) is None:
            raise web.HTTPNotFound()
        if action == "revoke":
            body = await read_json(request) if request.can_read_body else {}
            # Removing its sensor needs the Home Assistant link to do it.
            store.revoke(device_id, clock(), remove_sensor=bool(link) and body.get("remove_sensor") is True)
            await relay.revoke(device_id)
        elif action == "approve":
            store.approve(device_id)
        elif action == "pause":
            if not store.pause(device_id, clock()):
                return web.json_response({"error": "Only an approved Agent can be paused."}, status=400)
            await relay.pause(device_id)
        elif action == "resume":
            store.resume(device_id)
        elif action == "rename":
            body = await read_json(request)
            if not store.rename(device_id, str(body.get("label") or "")):
                return web.json_response({"error": "Enter a name."}, status=400)
        elif action == "delete":
            if not store.delete_device(device_id):
                return web.json_response({"error": "Revoke the Agent before removing it."}, status=400)
        else:
            raise web.HTTPNotFound()
        if link:
            link.changed()
        return web.json_response(status())

    async def create_friend_invite(request: web.Request) -> web.Response:
        body = await read_json(request)
        if not settings.public_url:
            return web.json_response({"error": _NO_PUBLIC_URL}, status=400)
        hours = _invite_hours(body)
        if hours is None:
            return web.json_response({"error": _BAD_HOURS}, status=400)
        invite, code = store.create_friend_invite(str(body.get("label") or ""), hours, clock())
        return friend_invite_answer(invite, code)

    async def delete_friend_invite(request: web.Request) -> web.Response:
        store.delete_friend_invite(request.match_info["id"])
        return web.json_response(status())

    async def connect_friend(request: web.Request) -> web.Response:
        from .friends import FriendError

        body = await read_json(request)
        try:
            await friends.connect(body.get("link"), body.get("label"))
        except FriendError as err:
            return web.json_response({"error": str(err)}, status=400)
        return web.json_response(status())

    async def friend_action(request: web.Request) -> web.Response:
        friend_id = request.match_info["id"]
        action = request.match_info["action"]
        before = store.get_friend(friend_id)
        if before is None:
            raise web.HTTPNotFound()
        if action == "update":
            body = await read_json(request)
            changes = {k: body[k] for k in ("label", "shared", "share_gamertags", "accepted", "libraries") if k in body}
            if "accepted" in changes:
                # Saving the list means the owner has seen everything offered.
                changes["known"] = list(before.offered)
            try:
                if not store.update_friend(friend_id, **changes):
                    return web.json_response({"error": "Enter a name."}, status=400)
            except ValueError:
                return web.json_response({"error": "Unknown setting."}, status=400)
            friends.settings_changed(before)
        elif action == "pause":
            store.pause_friend(friend_id, clock())
            await friends.pause(friend_id)
        elif action == "resume":
            store.resume_friend(friend_id)
            friends.resume(friend_id)
        elif action == "remove":
            await friends.remove(friend_id)
        else:
            raise web.HTTPNotFound()
        return web.json_response(status())

    def agent_online(profile: str) -> tuple[bool, bool]:
        """(paired, online) for a profile: connected to the Server, or
        running on MQTT, as its Agent Status says."""
        record = agents.get(profile) if agents else None
        on_mqtt = record is not None and record.status() == "online"
        for device in store.devices():
            if device.profile == profile and not device.revoked:
                return True, relay.online(device.id) or on_mqtt
        return False, on_mqtt

    def refuse(message: str, status: int = 400) -> web.Response:
        return web.json_response({"error": message}, status=status)

    async def agent_action(request: web.Request) -> web.Response:
        from .ha_link import LinkError

        profile = request.match_info["profile"]
        action = request.match_info["action"]
        if not _PROFILE.fullmatch(profile) or agents is None or link is None:
            raise web.HTTPNotFound()
        record = agents.get(profile)
        paired, online = agent_online(profile)
        try:
            if action == "install":
                if record is None or not record.can_install:
                    return refuse("This Agent can't install updates itself.")
                if not record.update_available():
                    return refuse("There's no newer version to install.")
                if not online:
                    return refuse("The Agent isn't online.")
                await link.install(profile)
            elif action == "remove":
                if paired:
                    return refuse("This Agent is paired with the Server. Revoke it instead.")
                if record is None:
                    raise web.HTTPNotFound()
                if online:
                    return refuse("This Agent is online, so its sensor would come right back. "
                                  "Quit Gaming Status Agent on that computer first.")
                await link.remove_agent(profile)
            elif action == "diagnostics":
                if not online:
                    return refuse("The Agent isn't online.")
                try:
                    result = await link.request_diagnostics(profile)
                except asyncio.TimeoutError:
                    return refuse(_NO_ANSWER, 504)
                if "error" in result:
                    return refuse(_DIAGNOSTICS_ERRORS.get(result["error"], "The Agent couldn't send a report."), 409)
                return web.json_response({"report": result["report"]})
            else:
                raise web.HTTPNotFound()
        except LinkError as err:
            return refuse(str(err), 503)
        return web.json_response(status())

    app.router.add_get("/", index)
    app.router.add_get("/api/status", get_status)
    if friends is not None:
        app.router.add_post("/api/friends/invites", create_friend_invite)
        app.router.add_post("/api/friends/invites/{id}/delete", delete_friend_invite)
        app.router.add_post("/api/friends/invites/{id}/{action:code|new-code}", show_code)
        app.router.add_post("/api/friends/connect", connect_friend)
        app.router.add_post("/api/friends/{id}/{action}", friend_action)
    app.router.add_post("/api/invites", create_invite)
    app.router.add_post("/api/invites/{id}/approval", set_invite_approval)
    app.router.add_post("/api/invites/{id}/delete", delete_invite)
    app.router.add_post("/api/invites/{id}/{action:code|new-code}", show_code)
    app.router.add_post("/api/devices/{id}/{action}", device_action)
    app.router.add_post("/api/agents/{profile}/{action}", agent_action)
    return app
