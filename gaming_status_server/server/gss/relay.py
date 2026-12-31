"""The Agent WebSocket: MQTT publish and subscribe, relayed for one device.

See PROTOCOL.md for the messages. In short: the device says hello with its
token and last will, then publishes and subscribes within its own topics
(see topics.py). When the connection drops, the will is published, so Home
Assistant shows the device Offline just as with a direct MQTT connection.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import secrets
import time
from typing import Callable

from aiohttp import WSCloseCode, WSMsgType, web

from . import PROTOCOL_VERSION, __version__
from .broker import Broker, BrokerSession, Will
from .jsonutil import load_json
from .store import Device, Store
from .ratelimit import PendingLimiter, busy_response
from .throttle import BYTE_BURST, BYTES_PER_SECOND, MESSAGE_BURST, MESSAGES_PER_SECOND, Throttle
from .topics import check_publish, topic_allowed

_LOG = logging.getLogger(__name__)

# Seconds between WebSocket pings. Cloudflare closes connections idle for
# about 100 s; a device that misses a ping is treated as gone.
HEARTBEAT = 30
HELLO_TIMEOUT = 10
# How long shutdown waits for devices' connections to close.
SHUTDOWN_TIMEOUT = 3
MAX_MESSAGE = 1024 * 1024
# The hello: a token, the protocol, and a will of at most a state message
# (64 KiB, sent as base64 or text). Larger is refused before it's parsed, so
# a connection that isn't a device can't make the Server parse a megabyte.
MAX_HELLO = 160 * 1024
MAX_SUBSCRIPTIONS = 16
SEEN_INTERVAL = 60

# WebSocket close codes in the application range (4000-4999).
CLOSE_UNAUTHORIZED = 4001
CLOSE_PENDING_APPROVAL = 4003
CLOSE_REPLACED = 4004
CLOSE_REVOKED = 4005
CLOSE_PROTOCOL = 4006
CLOSE_PAUSED = 4007
CLOSE_BROKER_UNAVAILABLE = 4010


class ProtocolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _decode_payload(msg: dict) -> bytes:
    payload = msg.get("payload", "")
    if not isinstance(payload, str):
        raise ProtocolError("bad_request", "payload must be a string.")
    encoding = msg.get("encoding", "utf-8")
    if encoding == "utf-8":
        return payload.encode("utf-8")
    if encoding == "base64":
        try:
            return base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            raise ProtocolError("bad_request", "payload isn't valid base64.") from None
    raise ProtocolError("bad_request", 'encoding must be "utf-8" or "base64".')


def _encode_payload(payload: bytes) -> dict:
    try:
        return {"payload": payload.decode("utf-8"), "encoding": "utf-8"}
    except UnicodeDecodeError:
        return {"payload": base64.b64encode(payload).decode("ascii"), "encoding": "base64"}


class Session:
    def __init__(self, device: Device, ws: web.WebSocketResponse):
        self.device = device
        self.ws = ws
        self.end_reason: str | None = None  # "bye", "replaced", "revoked", "shutdown"


class Relay:
    def __init__(self, store: Store, broker: Broker, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic, sleep=asyncio.sleep,
                 pending: PendingLimiter | None = None):
        self._store = store
        self._broker = broker
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._sessions: dict[str, Session] = {}
        # Kept across reconnects, so reconnecting doesn't reset a device's limit.
        self._throttles: dict[str, Throttle] = {}
        self.pending = pending or PendingLimiter()

    def online(self, device_id: str) -> bool:
        return device_id in self._sessions

    async def sensor_exists(self, profile: str) -> bool:
        """Whether Home Assistant already has a sensor for this profile."""
        return await self._broker.sensor_exists(profile)

    async def handle(self, request: web.Request, address: str = "") -> web.StreamResponse:
        # Connections that haven't said hello yet are limited per address and
        # overall, so idle unauthenticated connections can't pile up.
        if not self.pending.acquire(address):
            return busy_response()
        try:
            ws, device, hello, will = await self._admit(request)
        finally:
            self.pending.release(address)
        if device is None:
            return ws
        return await self._run(ws, device, hello, will)

    async def _admit(self, request: web.Request):
        """Read and check the hello. The device is None if it was refused."""
        ws = web.WebSocketResponse(heartbeat=HEARTBEAT, max_msg_size=MAX_MESSAGE)
        await ws.prepare(request)
        try:
            hello = await self._read_hello(ws)
        except ProtocolError as err:
            await self._fail(ws, err.code, str(err), CLOSE_PROTOCOL)
            return ws, None, None, None
        except asyncio.TimeoutError:
            await ws.close(code=CLOSE_PROTOCOL, message=b"no hello")
            return ws, None, None, None
        if hello is None:
            return ws, None, None, None

        token = hello.get("token")
        auth = request.headers.get("Authorization", "")
        if not token and auth.startswith("Bearer "):
            token = auth[len("Bearer "):].strip()
        device = self._store.authenticate(token)
        if device is None:
            await self._fail(ws, "unauthorized", "This device isn't paired with the Server, or was revoked. Pair it again with a new invite.", CLOSE_UNAUTHORIZED)
            return ws, None, None, None
        if not device.approved:
            await self._fail(ws, "pending_approval", "Waiting for the Server's owner to approve this device.", CLOSE_PENDING_APPROVAL)
            return ws, None, None, None
        if device.paused:
            # Not a final refusal: the device keeps retrying and reconnects
            # on its own once the owner resumes it.
            await self._fail(ws, "paused", "The Server's owner paused this device. It reconnects by itself when they resume it.", CLOSE_PAUSED)
            return ws, None, None, None

        try:
            will = self._parse_will(device, hello.get("will"))
        except ProtocolError as err:
            await self._fail(ws, err.code, str(err), CLOSE_PROTOCOL)
            return ws, None, None, None

        return ws, device, hello, will

    async def _run(self, ws: web.WebSocketResponse, device: Device, hello: dict, will: Will | None) -> web.WebSocketResponse:
        session = Session(device, ws)
        # Registered before the old connection is closed (which can take a
        # while): a revoke or pause meanwhile finds this one.
        old = self._sessions.get(device.id)
        self._sessions[device.id] = session
        if old is not None:
            old.end_reason = "replaced"
            await old.ws.close(code=CLOSE_REPLACED, message=b"replaced by a newer connection")
        current = self._store.get_device(device.id)
        if current is None or current.revoked or current.paused or self._sessions.get(device.id) is not session:
            # Revoked, paused, or replaced again while the old one closed.
            if self._sessions.get(device.id) is session:
                del self._sessions[device.id]
            await ws.close(code=CLOSE_PAUSED if current is not None and current.paused and not current.revoked
                           else CLOSE_REVOKED if current is None or current.revoked else CLOSE_REPLACED,
                           message=b"ended")
            return ws
        broker: BrokerSession | None = None
        reader: asyncio.Task | None = None
        try:
            # A fresh client ID per connection: reusing one would make the
            # broker drop a replaced connection uncleanly and publish its will.
            broker = self._broker.session(f"gss-{device.id[:8]}-{secrets.token_hex(4)}", will, device.label)
            try:
                await broker.start()
            except Exception as err:  # noqa: BLE001 - any broker failure means "try again later"
                _LOG.warning("Can't reach the MQTT broker for %s: %s", device.label, err)
                broker = None
                await self._fail(ws, "broker_unavailable", "The Server can't reach the MQTT broker. It will retry.", CLOSE_BROKER_UNAVAILABLE)
                return ws

            self._store.seen(device.id, self._clock(), hello.get("agent"), hello.get("version"))
            self._store.set_over_mqtt(device.id, False)
            last_seen = self._clock()
            _LOG.info("%s connected (%s)", device.label, device.profile)
            await ws.send_json({
                "type": "welcome",
                "protocol": PROTOCOL_VERSION,
                "server": {"version": __version__},
                "device": {"id": device.id, "label": device.label, "profile": device.profile},
                "heartbeat": HEARTBEAT,
                "max_message": MAX_MESSAGE,
                # The pace a device can send at without being slowed down, so
                # it can keep a backlog from building up ahead of urgent messages.
                "limits": {
                    "messages_per_second": MESSAGES_PER_SECOND,
                    "message_burst": MESSAGE_BURST,
                    "bytes_per_second": BYTES_PER_SECOND,
                    "byte_burst": BYTE_BURST,
                },
            })
            reader = asyncio.create_task(self._forward_messages(broker, ws))
            subscriptions: set[str] = set()
            throttle = self._throttles.setdefault(device.id, Throttle(self._monotonic()))

            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    if raw.type == WSMsgType.BINARY:
                        await self._fail(ws, "bad_request", "Send JSON text messages.", CLOSE_PROTOCOL)
                    break
                now = self._clock()
                if now - last_seen >= SEEN_INTERVAL:
                    self._store.seen(device.id, now)
                    last_seen = now
                wait = throttle.delay(len(raw.data), self._monotonic())
                if wait > 0:
                    await self._sleep(wait)
                try:
                    msg = load_json(raw.data)
                    if not isinstance(msg, dict):
                        raise ProtocolError("bad_request", "Each message must be a JSON object.")
                    if msg.get("type") == "bye":
                        session.end_reason = session.end_reason or "bye"
                        await ws.close()
                        break
                    reply = await self._dispatch(device, broker, subscriptions, msg)
                except ProtocolError as err:
                    reply = {"type": "error", "code": err.code, "message": str(err)}
                    if isinstance(msg, dict) and "id" in msg:
                        reply["id"] = msg["id"]
                except ValueError:
                    reply = {"type": "error", "code": "bad_request", "message": "That message isn't valid JSON."}
                except Exception as err:  # noqa: BLE001
                    _LOG.warning("MQTT error for %s: %s", device.label, err)
                    await self._fail(ws, "broker_unavailable", "Lost the connection to the MQTT broker. Reconnect.", CLOSE_BROKER_UNAVAILABLE)
                    break
                if reply is not None:
                    await ws.send_json(reply)
        finally:
            if reader:
                reader.cancel()
            if self._sessions.get(device.id) is session:
                del self._sessions[device.id]
            if broker is not None:
                # No Offline for a device whose sensor is being removed: it
                # would arrive after the removal and be left behind.
                publish_will = session.end_reason not in ("bye", "replaced") and not (
                    session.end_reason == "revoked" and self._store.clearing(device.id)
                )
                try:
                    await broker.close(publish_will)
                except Exception as err:  # noqa: BLE001
                    _LOG.debug("Closing the broker connection for %s: %s", device.label, err)
                _LOG.info("%s disconnected (%s)", device.label, session.end_reason or "connection lost")
            self._store.seen(device.id, self._clock())
        return ws

    async def _read_hello(self, ws: web.WebSocketResponse) -> dict | None:
        raw = await asyncio.wait_for(ws.receive(), HELLO_TIMEOUT)
        if raw.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
            return None
        if raw.type != WSMsgType.TEXT:
            raise ProtocolError("bad_request", "Send JSON text messages.")
        if len(raw.data) > MAX_HELLO:
            raise ProtocolError("bad_request", "The hello is too large.")
        try:
            msg = load_json(raw.data)
        except ValueError:
            raise ProtocolError("bad_request", "That message isn't valid JSON.") from None
        if not isinstance(msg, dict) or msg.get("type") != "hello":
            raise ProtocolError("bad_request", "The first message must be hello.")
        if msg.get("protocol") != PROTOCOL_VERSION:
            raise ProtocolError(
                "unsupported_protocol",
                f"This Server speaks protocol {PROTOCOL_VERSION}. Update the Agent or the Server.",
            )
        return msg

    def _parse_will(self, device: Device, will: object) -> Will | None:
        if will is None:
            return None
        if not isinstance(will, dict):
            raise ProtocolError("bad_request", "will must be an object.")
        topic = will.get("topic")
        if topic != f"homeassistant/sensor/gsa_{device.profile}/state":
            # The Agent's will marks its sensor Offline. Any other topic would
            # be stored on the broker without counting toward the device's
            # storage limit or being cleared when it's revoked.
            raise ProtocolError("forbidden", "The will may only set this device's sensor state.")
        payload = _decode_payload(will)
        problem = check_publish(device.profile, topic, payload)
        if problem:
            raise ProtocolError("forbidden", problem)
        return Will(topic, payload, qos=1 if will.get("qos", 1) else 0, retain=bool(will.get("retain", True)))

    async def _dispatch(self, device: Device, broker: BrokerSession, subscriptions: set[str], msg: dict) -> dict | None:
        kind = msg.get("type")
        if kind == "ping":
            return {"type": "pong"}
        if kind == "publish":
            topic = msg.get("topic")
            payload = _decode_payload(msg)
            problem = check_publish(device.profile, topic, payload)
            if problem:
                raise ProtocolError("forbidden", problem)
            retain = bool(msg.get("retain", False))
            if retain:
                # Stored messages stay on Home Assistant's disk, so each device
                # gets a quota (see store.py).
                problem = self._store.record_retained(device.id, topic, len(payload))
                if problem:
                    raise ProtocolError("quota", problem)
            qos = 1 if msg.get("qos", 1) else 0
            await broker.publish(topic, payload, qos, retain)
            return {"type": "ack", "id": msg["id"]} if "id" in msg else None
        if kind in ("subscribe", "unsubscribe"):
            topic = msg.get("topic")
            if not topic_allowed(device.profile, topic):
                raise ProtocolError("forbidden", "That topic belongs to another device or isn't a Gaming Status Agent topic.")
            if kind == "subscribe":
                if topic not in subscriptions:
                    if len(subscriptions) >= MAX_SUBSCRIPTIONS:
                        raise ProtocolError("too_many_subscriptions", f"At most {MAX_SUBSCRIPTIONS} subscriptions per device.")
                    await broker.subscribe(topic)
                    subscriptions.add(topic)
            elif topic in subscriptions:
                await broker.unsubscribe(topic)
                subscriptions.discard(topic)
            return {"type": "ack", "id": msg["id"]} if "id" in msg else None
        raise ProtocolError("bad_request", f"Unknown message type {kind!r}.")

    async def _forward_messages(self, broker: BrokerSession, ws: web.WebSocketResponse) -> None:
        try:
            async for topic, payload, retain in broker.messages():
                if ws.closed:
                    return
                # retain tells a stored leftover (such as an old install
                # command) apart from something sent just now.
                await ws.send_json({"type": "message", "topic": topic, **_encode_payload(payload), "retain": retain})
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            # The broker connection broke; closing makes the Agent reconnect
            # (and republish its state) once the broker is back.
            _LOG.warning("MQTT connection lost: %s", err)
            await ws.close(code=CLOSE_BROKER_UNAVAILABLE, message=b"broker unavailable")

    async def disconnect(self, device_id: str, reason: str, code: int) -> None:
        session = self._sessions.get(device_id)
        if session is not None:
            session.end_reason = reason
            await session.ws.close(code=code, message=reason.encode())

    async def revoke(self, device_id: str) -> None:
        await self.disconnect(device_id, "revoked", CLOSE_REVOKED)

    async def pause(self, device_id: str) -> None:
        await self.disconnect(device_id, "paused", CLOSE_PAUSED)

    async def shutdown(self) -> None:
        """Close every device's connection at once, waiting at most
        SHUTDOWN_TIMEOUT seconds: Home Assistant stops the app by force soon
        after, and one device that doesn't answer mustn't use that up."""
        closing = [
            asyncio.ensure_future(self.disconnect(device_id, "shutdown", WSCloseCode.GOING_AWAY))
            for device_id in list(self._sessions)
        ]
        if closing:
            await asyncio.wait(closing, timeout=SHUTDOWN_TIMEOUT)

    @staticmethod
    async def _fail(ws: web.WebSocketResponse, code: str, message: str, close_code: int) -> None:
        if not ws.closed:
            await ws.send_json({"type": "error", "code": code, "message": message})
            await ws.close(code=close_code, message=code.encode())
